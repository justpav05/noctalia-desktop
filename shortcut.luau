--!nonstrict
-- Control-center tile: shows or hides the desktop icons. The service watches
-- the same state key and forwards it to the companion.

local function render()
  local on = noctalia.state.get("desktop.visible") ~= false
  shortcut.setLabel(noctalia.tr("shortcut.label"))
  shortcut.setIcon("device-desktop", "device-desktop-off")
  shortcut.setActive(on)
end

noctalia.state.watch("desktop.visible", function()
  render()
end)

function onClick()
  noctalia.state.set("desktop.visible", noctalia.state.get("desktop.visible") == false)
  render()
end

render()
