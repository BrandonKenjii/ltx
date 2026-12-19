local config = require("ltx.config")

local uv = vim.uv or vim.loop

local M = {}

---@class LtxRenderResult
---@field path string
---@field paths string[]
---@field vector_path? string
---@field width? integer
---@field height? integer
---@field dpi? integer
---@field kind "latex"|"tikz"
---@field title string
---@field text string

---@class LtxPending
---@field id integer
---@field timer? uv.uv_timer_t
---@field cb fun(err: string?, result: table?)

local PROTOCOL_VERSION = "2025-06-18"
local CLIENT_VERSION = "0.1.0"
local MAX_STDERR_LINES = 20
local MAX_RESULT_CACHE = 256

local proc = nil ---@type vim.SystemObj?
local state = "stopped" ---@type "stopped"|"starting"|"ready"
local next_id = 0
local stdout_buf = ""
local stderr_lines = {} ---@type string[]
local pending = {} ---@type table<integer, LtxPending>
local queue = {} ---@type { method: string, params: table, cb: fun(err: string?, result: table?) }[]
local inflight = {} ---@type table<string, (fun(err: string?, result: LtxRenderResult?))[]>
local result_cache = {} ---@type table<string, { res: LtxRenderResult, used: integer }>
local result_seq = 0
local augroup_created = false

---@param val any
---@return string
local function canonical_key(val)
  local t = type(val)
  if t ~= "table" then
    return t .. ":" .. tostring(val)
  end
  local keys = {} ---@type string[]
  local map = {} ---@type table<string, any>
  for k, v in pairs(val) do
    local ks = type(k) .. ":" .. tostring(k)
    keys[#keys + 1] = ks
    map[ks] = v
  end
  table.sort(keys)
  local parts = {} ---@type string[]
  for i = 1, #keys do
    local ks = keys[i]
    parts[i] = ks .. "=" .. canonical_key(map[ks])
  end
  return "{" .. table.concat(parts, ",") .. "}"
end

local function evict_result_cache()
  local count = vim.tbl_count(result_cache)
  if count < MAX_RESULT_CACHE then
    return
  end
  local entries = {} ---@type { key: string, used: integer }[]
  for k, v in pairs(result_cache) do
    entries[#entries + 1] = { key = k, used = v.used }
  end
  table.sort(entries, function(a, b)
    return a.used < b.used
  end)
  for _, e in ipairs(entries) do
    result_cache[e.key] = nil
    count = count - 1
    if count < math.floor(MAX_RESULT_CACHE * 0.75) then
      break
    end
  end
end

function M.clear_cache()
  result_cache = {}
end

local function close_timer(t)
  if t and not t:is_closing() then
    pcall(function()
      t:stop()
      t:close()
    end)
  end
end

local function stderr_summary()
  if #stderr_lines == 0 then
    return nil
  end
  return vim.trim(table.concat(stderr_lines, "\n"))
end

local function fail_all(reason)
  local p = pending
  pending = {}
  for _, item in pairs(p) do
    close_timer(item.timer)
    vim.schedule(function()
      item.cb(reason, nil)
    end)
  end

  local q = queue
  queue = {}
  for _, item in ipairs(q) do
    vim.schedule(function()
      item.cb(reason, nil)
    end)
  end
end

---@param payload table
---@return boolean
local function write_msg(payload)
  if not proc or proc:is_closing() then
    return false
  end
  local ok, encoded = pcall(vim.json.encode, payload)
  if not ok then
    return false
  end
  local wok = pcall(function()
    proc:write(encoded .. "\n")
  end)
  return wok
end

---@param method string
---@param params table
---@param cb fun(err: string?, result: table?)
local function send_request(method, params, cb)
  next_id = next_id + 1
  local id = next_id
  local timeout = config.get().timeout_ms or 30000
  local timer = uv.new_timer()
  pending[id] = { id = id, timer = timer, cb = cb }

  if timer then
    timer:start(timeout, 0, function()
      local item = pending[id]
      if not item then
        return
      end
      pending[id] = nil
      close_timer(timer)
      vim.schedule(function()
        item.cb(("ltx MCP request timed out after %dms"):format(timeout), nil)
      end)
    end)
  end

  local ok = write_msg({
    jsonrpc = "2.0",
    id = id,
    method = method,
    params = params,
  })
  if not ok then
    local item = pending[id]
    pending[id] = nil
    close_timer(timer)
    if item then
      vim.schedule(function()
        item.cb("failed to write request to ltx MCP server", nil)
      end)
    end
  end
end

---@param line string
local function handle_line(line)
  local trimmed = vim.trim(line)
  if trimmed == "" then
    return
  end
  local ok, msg = pcall(vim.json.decode, trimmed)
  if not ok or type(msg) ~= "table" then
    return
  end
  local id = msg.id
  if id == nil or id == vim.NIL then
    return
  end
  local item = pending[id]
  if not item then
    return
  end
  pending[id] = nil
  close_timer(item.timer)

  if type(msg.error) == "table" then
    local emsg = tostring(msg.error.message or "MCP error")
    vim.schedule(function()
      item.cb(emsg, nil)
    end)
    return
  end

  vim.schedule(function()
    item.cb(nil, msg.result)
  end)
end

local function flush_queue()
  local q = queue
  queue = {}
  for _, item in ipairs(q) do
    send_request(item.method, item.params, item.cb)
  end
end

local function ensure_cleanup_autocmd()
  if augroup_created then
    return
  end
  augroup_created = true
  local group = vim.api.nvim_create_augroup("ltx.client", { clear = true })
  vim.api.nvim_create_autocmd("VimLeavePre", {
    group = group,
    callback = function()
      M.stop()
    end,
  })
  vim.api.nvim_create_autocmd("ColorScheme", {
    group = group,
    callback = function()
      M.clear_cache()
    end,
  })
end

local function start_server()
  if state == "starting" or state == "ready" then
    return
  end

  ensure_cleanup_autocmd()
  local cfg = config.get()
  local cmd = cfg.cmd
  if type(cmd) ~= "table" or #cmd == 0 or type(cmd[1]) ~= "string" then
    fail_all("ltx.nvim: invalid `cmd` configuration")
    return
  end
  if vim.fn.executable(cmd[1]) ~= 1 then
    fail_all(("ltx.nvim: executable not found: %s"):format(cmd[1]))
    return
  end

  state = "starting"
  stdout_buf = ""
  stderr_lines = {}

  local env = {
    -- ltx.nvim displays saved PNG paths directly and discards inline base64 blocks
    LTX_MCP_NO_INLINE_IMAGE = "1",
  }
  if cfg.watch.ignore_self then
    env.LTX_MCP_NO_RECORD = "1"
  end

  local started_proc = nil ---@type vim.SystemObj?
  local ok, obj_or_err = pcall(vim.system, cmd, {
    stdin = true,
    text = false,
    env = env,
    stdout = function(err, data)
      if err or not data then
        return
      end
      stdout_buf = stdout_buf .. data
      while true do
        local nl = stdout_buf:find("\n", 1, true)
        if not nl then
          break
        end
        local line = stdout_buf:sub(1, nl - 1)
        stdout_buf = stdout_buf:sub(nl + 1)
        handle_line(line)
      end
    end,
    stderr = function(_, data)
      if not data then
        return
      end
      for _, line in ipairs(vim.split(data, "\n", { plain = true })) do
        if line ~= "" then
          stderr_lines[#stderr_lines + 1] = line
          if #stderr_lines > MAX_STDERR_LINES then
            table.remove(stderr_lines, 1)
          end
        end
      end
    end,
  }, function(res)
    vim.schedule(function()
      if proc ~= started_proc then
        return
      end
      local detail = stderr_summary()
      proc = nil
      state = "stopped"
      stdout_buf = ""
      local msg = ("ltx MCP server exited (code %s)"):format(tostring(res and res.code or "?"))
      if detail and detail ~= "" then
        msg = msg .. ": " .. detail
      end
      fail_all(msg)
    end)
  end)

  if not ok then
    state = "stopped"
    fail_all(("ltx.nvim: failed to start %s: %s"):format(cmd[1], tostring(obj_or_err)))
    return
  end

  local current_proc = obj_or_err
  started_proc = current_proc
  proc = current_proc

  send_request("initialize", {
    protocolVersion = PROTOCOL_VERSION,
    capabilities = vim.empty_dict(),
    clientInfo = { name = "ltx.nvim", version = CLIENT_VERSION },
  }, function(err)
    if proc ~= current_proc then
      return
    end
    if err then
      M.stop()
      fail_all("ltx MCP initialize failed: " .. err)
      return
    end
    write_msg({ jsonrpc = "2.0", method = "notifications/initialized" })
    state = "ready"
    flush_queue()
  end)
end

---@param method string
---@param params table
---@param cb fun(err: string?, result: table?)
local function request(method, params, cb)
  if state == "ready" and proc and not proc:is_closing() then
    send_request(method, params, cb)
    return
  end
  queue[#queue + 1] = { method = method, params = params, cb = cb }
  if state == "stopped" then
    start_server()
  end
end

---@param text string
---@return string[], integer?, integer?, string?
local function parse_render_text(text)
  local paths = {} ---@type string[]
  local first_w, first_h, vector_path = nil, nil, nil
  for _, line in ipairs(vim.split(text, "\n", { plain = true })) do
    local w, h, p = line:match("^Saved PNG preview %((%d+)x(%d+)%):%s+(.+)$")
    if not p then
      w, h, p = line:match("^Saved PNG %((%d+)x(%d+)%):%s+(.+)$")
    end
    if p then
      p = vim.trim(p)
      paths[#paths + 1] = p
      if not first_w then
        first_w = tonumber(w)
        first_h = tonumber(h)
      end
    else
      local vp = line:match("^Saved SVG:%s+(.+)$") or line:match("^Saved PDF:%s+(.+)$")
      if vp and not vector_path then
        vector_path = vim.trim(vp)
      end
    end
  end
  return paths, first_w, first_h, vector_path
end

---@param tool "render_latex"|"render_tikz"
---@param arguments table
---@param meta { kind: "latex"|"tikz", title: string, dpi?: integer }
---@param cb fun(err: string?, result: LtxRenderResult?)
function M.call_tool(tool, arguments, meta, cb)
  ensure_cleanup_autocmd()
  local key = tool .. "|" .. canonical_key(arguments)
  local can_cache = arguments.format == nil or arguments.format == "png"
  if can_cache then
    local cached = result_cache[key]
    if cached and cached.res and cached.res.path then
      local st = uv.fs_stat(cached.res.path)
      if st and st.type == "file" then
        result_seq = result_seq + 1
        cached.used = result_seq
        local res = cached.res
        vim.schedule(function()
          cb(nil, res)
        end)
        return
      end
      result_cache[key] = nil
    end
  end
  if inflight[key] then
    inflight[key][#inflight[key] + 1] = cb
    return
  end
  inflight[key] = { cb }

  local function finish(err, res)
    local cbs = inflight[key] or { cb }
    inflight[key] = nil
    if not err and res and can_cache then
      evict_result_cache()
      result_seq = result_seq + 1
      result_cache[key] = { res = res, used = result_seq }
    end
    for _, fn in ipairs(cbs) do
      fn(err, res)
    end
  end

  request("tools/call", { name = tool, arguments = arguments }, function(err, result)
    if err then
      finish(err, nil)
      return
    end
    if type(result) ~= "table" then
      finish("ltx MCP returned unexpected response", nil)
      return
    end

    local texts = {} ---@type string[]
    for _, block in ipairs(result.content or {}) do
      if type(block) == "table" and block.type == "text" and type(block.text) == "string" then
        texts[#texts + 1] = block.text
      end
    end
    local combined = table.concat(texts, "\n")

    if result.isError then
      finish(combined ~= "" and combined or "ltx render failed", nil)
      return
    end

    local paths, w, h, vec = parse_render_text(combined)
    if #paths == 0 then
      finish("ltx MCP response did not include a saved PNG path", nil)
      return
    end

    finish(nil, {
      path = paths[1],
      paths = paths,
      vector_path = vec,
      width = w,
      height = h,
      dpi = meta.dpi,
      kind = meta.kind,
      title = meta.title,
      text = combined,
    })
  end)
end

---@param latex string
---@param opts? table
---@param cb fun(err: string?, result: LtxRenderResult?)
function M.render_latex(latex, opts, cb)
  opts = opts or {}
  local cfg = config.get()
  local title = opts.title or "LaTeX"
  local args = { latex = latex, title = title }
  if opts.display ~= nil then
    args.display = opts.display
  end
  if opts.card ~= nil then
    args.card = opts.card
  else
    args.card = cfg.card
  end
  if opts.light ~= nil then
    args.light = opts.light
  elseif cfg.light then
    args.light = true
  end
  local dpi = opts.dpi or cfg.dpi
  if dpi then
    args.dpi = math.max(72, math.min(600, math.floor(dpi + 0.5)))
  end
  local fg = opts.fg or cfg.fg
  if fg then
    args.fg = fg
  end
  local bg = opts.bg or cfg.bg
  if bg then
    args.bg = bg
  end
  local font = opts.font ~= nil and opts.font or cfg.font
  if font and font ~= "" and font ~= "auto" then
    args.font = font
  end
  local weight = opts.weight ~= nil and opts.weight or cfg.weight
  if weight ~= nil then
    args.weight = weight
  end
  if opts.optical ~= nil then
    args.optical = opts.optical
  elseif cfg.optical == false then
    args.optical = false
  end
  local scale = opts.scale ~= nil and opts.scale or cfg.scale
  if scale ~= nil and scale ~= 1.0 then
    args.scale = scale
  end
  if opts.cell_width ~= nil then
    args.cell_width = opts.cell_width
  end
  if opts.cell_height ~= nil then
    args.cell_height = opts.cell_height
  end
  M.call_tool("render_latex", args, { kind = "latex", title = title, dpi = args.dpi }, cb)
end

---@param code string
---@param opts? table
---@param cb fun(err: string?, result: LtxRenderResult?)
function M.render_tikz(code, opts, cb)
  opts = opts or {}
  local cfg = config.get()
  local title = opts.title or "TikZ"
  local args = { code = code, title = title }
  if opts.card ~= nil then
    args.card = opts.card
  else
    args.card = cfg.card
  end
  if opts.light ~= nil then
    args.light = opts.light
  elseif cfg.light then
    args.light = true
  end
  if opts.raw_colors ~= nil then
    args.raw_colors = opts.raw_colors
  elseif cfg.raw_colors then
    args.raw_colors = true
  end
  local dpi = opts.dpi or cfg.tikz_dpi
  if dpi then
    args.dpi = math.max(72, math.min(600, math.floor(dpi + 0.5)))
  end
  if opts.border ~= nil then
    args.border = opts.border
  end
  if opts.libraries then
    args.libraries = opts.libraries
  end
  if opts.format then
    args.format = opts.format
  end
  local fg = opts.fg or cfg.fg
  if fg then
    args.fg = fg
  end
  local bg = opts.bg or cfg.bg
  if bg then
    args.bg = bg
  end
  local font = opts.font ~= nil and opts.font or cfg.font
  if font and font ~= "" and font ~= "auto" then
    args.font = font
  end
  local weight = opts.weight ~= nil and opts.weight or cfg.weight
  if weight ~= nil then
    args.weight = weight
  end
  if opts.optical ~= nil then
    args.optical = opts.optical
  elseif cfg.optical == false then
    args.optical = false
  end
  M.call_tool("render_tikz", args, { kind = "tikz", title = title, dpi = args.dpi or 220 }, cb)
end

---@return integer?
function M.pid()
  if proc and not proc:is_closing() then
    return proc.pid
  end
  return nil
end

function M.stop()
  local old = proc
  proc = nil
  state = "stopped"
  stdout_buf = ""
  result_cache = {}
  if old and not old:is_closing() then
    pcall(function()
      old:kill("sigterm")
    end)
  end
  fail_all("ltx MCP server stopped")
end

function M.restart()
  M.stop()
  start_server()
end

---@return table
function M.status()
  return {
    state = state,
    pid = M.pid(),
    cmd = config.get().cmd,
    pending = vim.tbl_count(pending),
    queued = #queue,
  }
end

return M
