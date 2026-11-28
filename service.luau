--!nonstrict
-- Desktop service - owns the companion process and feeds it configuration.
--
-- The companion (companion/main.py) is a GTK4 layer-shell surface that draws
-- the desktop. It reads <data>/config.json and watches it for changes, so this
-- service never talks to it over stdin: it rewrites the file whenever a
-- setting, the theme palette, or visibility changes. The companion reports on
-- stdout, one JSON object per line.
--
--   noctalia msg plugin whyoolw/desktop:service all <event>
--   events: show, hide, toggle, refresh, arrange [name|type|size|modified], restart

local RESTART_WINDOW_MS = 60000
local MAX_RESTARTS = 5

local SETTING_KEYS = {
  "desktop_dir", "extra_paths", "monitor", "icon_size", "cell_width", "cell_height", "margin",
  "label_lines", "label_style", "open_with", "show_hidden", "thumbnails", "layer", "renderer",
}

-- Palette roles forwarded to the companion (noctalia.getColor, plugin API 31).
local COLOR_ROLES = {
  "primary", "on_primary", "secondary", "on_secondary", "surface", "on_surface",
  "surface_variant", "on_surface_variant", "outline", "error", "on_error", "hover", "on_hover",
}

-- Companion UI strings ("companion.<key>" in translations/). The service translates
-- them, so noctalia.tr stays the only place that picks the language.
local STRING_KEYS = {
  "open", "open_with", "other_app", "launch", "cut", "copy", "paste", "rename", "trash",
  "copy_path", "properties", "open_terminal", "open_file_manager", "new_folder", "new_document",
  "empty_file", "new_folder_name", "new_file_name", "select_all", "sort_by", "sort_name",
  "sort_type", "sort_size", "sort_modified", "refresh", "wallpaper", "settings", "items_selected",
  "prop_name", "prop_type", "prop_size", "prop_contents", "prop_location", "prop_modified",
  "prop_target", "prop_items", "prop_counting", "close", "rename_failed", "op_failed",
  "launch_failed", "chooser_title", "pin", "pin_cell", "pin_order", "unpin",
}

local dataDir = noctalia.pluginDataDir()
local pluginDir = noctalia.pluginDir()
local configPath = dataDir .. "/config.json"
local commandPath = dataDir .. "/command.json"

local running = false
local gaveUp = false
local restarts = {}
local lastConfig = nil
local commandSeq = 0
local runningRenderer = nil
local strings = nil
local stringsLang = nil

local function shellQuote(value)
  return "'" .. (string.gsub(value, "'", "'\\''")) .. "'"
end

local function visible()
  return noctalia.state.get("desktop.visible") ~= false
end

local function collectColors()
  local colors = {}
  for _, role in ipairs(COLOR_ROLES) do
    local hex = noctalia.getColor(role)
    if hex ~= nil then
      colors[role] = hex
    end
  end
  return colors
end

local function shellSetting(path)
  local ok, value = pcall(noctalia.getSetting, path)
  if ok then
    return value
  end
  return nil
end

local function companionStrings()
  local lang = noctalia.tr("lang_code")
  if lang ~= stringsLang then
    strings = {}
    for _, key in ipairs(STRING_KEYS) do
      strings[key] = noctalia.tr("companion." .. key)
    end
    stringsLang = lang
  end
  return strings
end

local function writeConfig()
  local settings = {}
  for _, key in ipairs(SETTING_KEYS) do
    settings[key] = noctalia.getConfig(key)
  end
  local encoded = noctalia.json.encode({
    settings = settings,
    colors = collectColors(),
    radius_scale = shellSetting("shell.corner_radius_scale") or 1,
    dark = noctalia.isDarkMode(),
    visible = visible(),
    strings = companionStrings(),
  }, true)
  if encoded == nil or encoded == lastConfig then
    return
  end
  local ok, err = noctalia.writeFile(configPath, encoded)
  if ok then
    lastConfig = encoded
  else
    noctalia.log("cannot write config: " .. tostring(err))
  end
end

local function sendCommand(name, arg)
  commandSeq += 1
  noctalia.writeFile(commandPath, noctalia.json.encode({ seq = commandSeq, at = noctalia.nowMs(), cmd = name, arg = arg }))
end

local function allowRestart()
  local now = noctalia.nowMs()
  local recent = {}
  for _, at in ipairs(restarts) do
    if now - at < RESTART_WINDOW_MS then
      table.insert(recent, at)
    end
  end
  restarts = recent
  if #restarts >= MAX_RESTARTS then
    return false
  end
  table.insert(restarts, now)
  return true
end

local function onLine(line)
  local message = noctalia.json.decode(line)
  if type(message) ~= "table" then
    if line ~= "" then
      noctalia.log("companion: " .. line)
    end
    return
  end
  if message.event == "exited" then
    running = false
  elseif message.event == "fatal" then
    gaveUp = true
    noctalia.notifyError(noctalia.tr("notify.fatal_title"), noctalia.tr("notify.fatal." .. tostring(message.code), {
      detail = tostring(message.detail or ""),
    }))
  elseif message.event == "notify" then
    if message.error then
      noctalia.notifyError(tostring(message.title or ""), tostring(message.body or ""))
    else
      noctalia.notify(tostring(message.title or ""), tostring(message.body or ""))
    end
  elseif message.event == "terminal" then
    local dir = tostring(message.dir or "")
    if not noctalia.runInTerminal("cd -- " .. shellQuote(dir) .. ' && exec "${SHELL:-/bin/sh}"') then
      noctalia.notifyError(noctalia.tr("notify.no_terminal"))
    end
  elseif message.event == "wallpaper" then
    noctalia.togglePanel("wallpaper")
  elseif message.event == "open-settings" then
    noctalia.openSettings()
  elseif message.event == "log" then
    noctalia.log("companion: " .. tostring(message.message))
  end
end

local function start()
  if running or gaveUp then
    return
  end
  if not noctalia.commandExists("python3") then
    gaveUp = true
    noctalia.notifyError(noctalia.tr("notify.fatal_title"), noctalia.tr("notify.fatal.missing-python"))
    return
  end
  if not allowRestart() then
    gaveUp = true
    noctalia.notifyError(noctalia.tr("notify.fatal_title"), noctalia.tr("notify.crash_loop"))
    return
  end
  writeConfig()
  runningRenderer = noctalia.getConfig("renderer")
  -- runStream has no exit callback; the trailing marker tells us the child is gone.
  local command = "python3 -B " .. shellQuote(pluginDir .. "/companion/main.py")
    .. " --data-dir " .. shellQuote(dataDir)
    .. [[; printf '\n{"event":"exited"}\n']]
  running = noctalia.runStream(command, onLine)
  if not running then
    noctalia.log("cannot start companion")
  end
end

noctalia.state.watch("desktop.visible", function()
  writeConfig()
end)

function onConfigChanged()
  writeConfig()
  -- GTK picks its renderer at startup: restart the companion; update() starts it again.
  if running and noctalia.getConfig("renderer") ~= runningRenderer then
    sendCommand("quit")
  end
end

function onIpc(event, payload)
  if event == "show" then
    noctalia.state.set("desktop.visible", true)
  elseif event == "hide" then
    noctalia.state.set("desktop.visible", false)
  elseif event == "toggle" then
    noctalia.state.set("desktop.visible", not visible())
  elseif event == "refresh" then
    sendCommand("refresh")
  elseif event == "arrange" then
    sendCommand("arrange", (payload ~= nil and payload ~= "") and payload or "name")
  elseif event == "restart" then
    gaveUp = false
    restarts = {}
    sendCommand("quit")
  end
end

function update()
  noctalia.setUpdateInterval(2000)
  -- Polling catches palette and dark-mode switches; writeConfig skips unchanged output.
  writeConfig()
  start()
end

start()
