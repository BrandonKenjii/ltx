local config = require("ltx.config")

local uv = vim.uv or vim.loop

local M = {}

local session_meta = {} ---@type table<string, LtxRenderEntry>

---@param path string
---@return table?
function M.read_json(path)
  local fd = io.open(path, "r")
  if not fd then
    return nil
  end
  local raw = fd:read("*a")
  fd:close()
  if not raw or raw == "" then
    return nil
  end
  local ok, data = pcall(vim.json.decode, raw)
  return (ok and type(data) == "table") and data or nil
end

---@param entry LtxRenderEntry
function M.record_session(entry)
  if entry and entry.path then
    session_meta[entry.path] = entry
  end
end

---@param item table
---@param st uv.fs_stat.result
---@return LtxRenderEntry
local function entry_from_json(item, st)
  return {
    path = item.path,
    title = type(item.title) == "string" and item.title or vim.fs.basename(item.path),
    kind = item.kind == "tikz" and "tikz" or "latex",
    width = tonumber(item.width),
    height = tonumber(item.height),
    dpi = tonumber(item.dpi),
    source = type(item.source) == "string" and item.source or nil,
    timestamp = tonumber(item.timestamp) or (st.mtime and st.mtime.sec) or 0,
    pid = tonumber(item.pid),
  }
end

---@param dir string
---@param seen table<string, boolean>
---@return LtxRenderEntry[]
local function scan_render_dir(dir, seen)
  local extra = {} ---@type LtxRenderEntry[]
  local handle = uv.fs_scandir(dir)
  if not handle then
    return extra
  end
  while true do
    local name, ftype = uv.fs_scandir_next(handle)
    if not name then
      break
    end
    if (ftype == "file" or ftype == "link") and not name:find("^%.") and name:lower():match("%.png$") then
      local full = vim.fs.normalize(dir .. "/" .. name)
      if not seen[full] then
        local st = uv.fs_stat(full)
        if st and st.type == "file" then
          local meta = session_meta[full]
          local ts = (st.mtime and (st.mtime.sec + (st.mtime.nsec or 0) / 1e9)) or 0
          extra[#extra + 1] = {
            path = full,
            title = (meta and meta.title) or name,
            kind = (meta and meta.kind) or "latex",
            width = meta and meta.width or nil,
            height = meta and meta.height or nil,
            dpi = meta and meta.dpi or nil,
            source = meta and meta.source or nil,
            timestamp = (meta and meta.timestamp) or ts,
            pid = meta and meta.pid or nil,
          }
        end
      end
    end
  end
  return extra
end

---@param entries LtxRenderEntry[]
---@param dir string
local function merge_latest_entry(entries, dir)
  local latest = M.read_json(dir .. "/latest.json")
  if type(latest) ~= "table" or type(latest.path) ~= "string" then
    return
  end
  local st = uv.fs_stat(latest.path)
  if not st or st.type ~= "file" then
    return
  end
  local lts = tonumber(latest.timestamp) or (st.mtime and st.mtime.sec) or 0
  for _, cur in ipairs(entries) do
    if cur.path == latest.path then
      if lts >= (cur.timestamp or 0) then
        cur.timestamp = lts
        if type(latest.title) == "string" and latest.title ~= "" then
          cur.title = latest.title
        end
        if latest.kind == "tikz" or latest.kind == "latex" then
          cur.kind = latest.kind
        end
        cur.width = tonumber(latest.width) or cur.width
        cur.height = tonumber(latest.height) or cur.height
        cur.dpi = tonumber(latest.dpi) or cur.dpi
        if type(latest.source) == "string" then
          cur.source = latest.source
        end
        cur.pid = tonumber(latest.pid) or cur.pid
      end
      return
    end
  end
  entries[#entries + 1] = entry_from_json(latest, st)
end

---@param render_dir? string
---@return LtxRenderEntry[]
function M.list_history(render_dir)
  local dir = render_dir or config.get().render_dir
  local entries = {} ---@type LtxRenderEntry[]
  local seen = {} ---@type table<string, boolean>

  local hist = M.read_json(dir .. "/history.json")
  if type(hist) == "table" then
    for _, item in ipairs(hist) do
      if type(item) == "table" and type(item.path) == "string" and not seen[item.path] then
        local st = uv.fs_stat(item.path)
        if st and st.type == "file" then
          seen[item.path] = true
          entries[#entries + 1] = entry_from_json(item, st)
        end
      end
    end
  end

  vim.list_extend(entries, scan_render_dir(dir, seen))
  merge_latest_entry(entries, dir)

  table.sort(entries, function(a, b)
    return (a.timestamp or 0) > (b.timestamp or 0)
  end)
  return entries
end

return M
