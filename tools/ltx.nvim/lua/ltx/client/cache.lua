local uv = vim.uv or vim.loop

local M = {}

local MAX_RESULT_CACHE = 256

local entries = {} ---@type table<string, { res: LtxRenderResult, used: integer }>
local seq = 0

---@param val any
---@return string
function M.canonical_key(val)
  local t = type(val)
  if t == "string" then
    return "s:" .. string.format("%q", val)
  end
  if t ~= "table" then
    return t .. ":" .. tostring(val)
  end
  local keys = {} ---@type string[]
  local map = {} ---@type table<string, any>
  for k, v in pairs(val) do
    local ks = type(k) == "string" and ("s:" .. string.format("%q", k)) or (type(k) .. ":" .. tostring(k))
    keys[#keys + 1] = ks
    map[ks] = v
  end
  table.sort(keys)
  local parts = {} ---@type string[]
  for i = 1, #keys do
    local ks = keys[i]
    parts[i] = ks .. "=" .. M.canonical_key(map[ks])
  end
  return "{" .. table.concat(parts, ",") .. "}"
end

local function evict_if_needed()
  local count = vim.tbl_count(entries)
  if count < MAX_RESULT_CACHE then
    return
  end
  local list = {} ---@type { key: string, used: integer }[]
  for k, v in pairs(entries) do
    list[#list + 1] = { key = k, used = v.used }
  end
  table.sort(list, function(a, b)
    return a.used < b.used
  end)
  local target = math.floor(MAX_RESULT_CACHE * 0.75)
  for _, item in ipairs(list) do
    entries[item.key] = nil
    count = count - 1
    if count < target then
      break
    end
  end
end

---@param key string
---@return LtxRenderResult?
function M.get(key)
  local cached = entries[key]
  if not cached or not cached.res or not cached.res.path then
    return nil
  end
  local st = uv.fs_stat(cached.res.path)
  if st and st.type == "file" then
    seq = seq + 1
    cached.used = seq
    return cached.res
  end
  entries[key] = nil
  return nil
end

---@param key string
---@param res LtxRenderResult
function M.set(key, res)
  evict_if_needed()
  seq = seq + 1
  entries[key] = { res = res, used = seq }
end

function M.clear()
  entries = {}
end

return M
