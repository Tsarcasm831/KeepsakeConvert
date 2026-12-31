-- Drop anything active that a document tries to carry into the converted file.
local active = { "<%s*/?%s*script", "<%s*/?%s*iframe", "<%s*/?%s*object", "<%s*/?%s*embed", "<%s*/?%s*form", "[%s\"'/]on%a+%s*=", "script%s*:" }
local function unsafe(text)
  text = text:lower()
  for _, pattern in ipairs(active) do
    if text:find(pattern) then return true end
  end
  return false
end
function RawBlock(raw) if unsafe(raw.text) then return {} end end
function RawInline(raw) if unsafe(raw.text) then return {} end end
function Link(link)
  local target = link.target:lower():gsub("[%s%c]", "")
  if target:find("^%a+script:") or target:find("^data:") then return link.content end
end
