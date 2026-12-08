-- sst: post-step
-- Silverstack post-step: imports and appends the offloaded card.
-- Set the working path to the destination path of the card.

function onFinish(assets, resources, workingPath, success)
  if success == false then return end
  local script = os.getenv("HOME") ..
    "/Library/Services/resolve_import_append/resolve_import_append.py"
  local card = workingPath:gsub('"', '\\"')
  os.execute('/usr/bin/python3 "' .. script .. '" "' .. card .. '"')
end
