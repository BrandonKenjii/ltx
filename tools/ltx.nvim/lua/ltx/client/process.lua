local config = require("ltx.config")
local util = require("ltx.util")

local uv = vim.uv or vim.loop

local M = {}

---@class LtxPending
---@field id integer
---@field timer? uv.uv_timer_t
---@field cb fun(err: string?, result: table?)

---@class LtxWorker
---@field name string
---@field kind "latex"|"tikz"|"typst"|"shared"
---@field proc? vim.SystemObj
---@field state "stopped"|"ready"
---@field next_id integer
---@field stdout_buf string
---@field stderr_lines string[]
---@field pending table<integer, LtxPending>

local MAX_STDERR_LINES = 20

local on_stop_cb = nil ---@type fun()?
local ensure_autocmds_cb = nil ---@type fun()?

local REPO_FALLBACKS = {
  ["ltx-render"] = "tools/ltx-render/bin/ltx-render",
  ["tikz"] = "tools/tikz/bin/tikz",
  ["ltx"] = "tools/ltx/bin/ltx",
}

---@return string?
local function find_repo_root()
  local src = debug.getinfo(1, "S").source
  if type(src) ~= "string" or src:sub(1, 1) ~= "@" then
    return nil
  end
  local path = uv.fs_realpath(src:sub(2)) or src:sub(2)
  -- <repo>/tools/ltx.nvim/lua/ltx/client/process.lua -> walk up looking for tools/ltx-render
  local dir = vim.fs.dirname(path)
  for _ = 1, 8 do
    if not dir or dir == "" then
      break
    end
    local cand = dir .. "/tools/ltx-render/bin/ltx-render"
    if vim.fn.executable(cand) == 1 then
      return dir
    end
    local parent = vim.fs.dirname(dir)
    if parent == dir then
      break
    end
    dir = parent
  end
  return nil
end

local cached_repo_root = nil ---@type string|false|nil

---@param kind "latex"|"tikz"|"typst"|"shared"
---@return string[]?
function M.resolve_cmd(kind)
  local cfg = config.get()
  local raw = nil ---@type string[]?
  if kind == "shared" then
    raw = cfg.cmd
  elseif kind == "tikz" then
    raw = cfg.tikz_cmd
  elseif kind == "typst" then
    raw = cfg.typst_cmd
  else
    raw = cfg.render_cmd
  end
  if type(raw) ~= "table" or #raw == 0 or type(raw[1]) ~= "string" then
    return nil
  end
  local cmd = vim.deepcopy(raw)
  local rel = REPO_FALLBACKS[cmd[1]]
  if rel then
    if cached_repo_root == nil then
      cached_repo_root = find_repo_root() or false
    end
    if type(cached_repo_root) == "string" then
      local local_bin = cached_repo_root .. "/" .. rel
      if vim.fn.executable(local_bin) == 1 then
        cmd[1] = local_bin
        return cmd
      end
    end
  end
  return cmd
end

---@param name string
---@param kind "latex"|"tikz"|"shared"
---@return LtxWorker
local function new_worker(name, kind)
  return {
    name = name,
    kind = kind,
    proc = nil,
    state = "stopped",
    next_id = 0,
    stdout_buf = "",
    stderr_lines = {},
    pending = {},
  }
end

local workers = {
  latex = new_worker("ltx-render", "latex"),
  tikz = new_worker("tikz", "tikz"),
  typst = new_worker("typst", "typst"),
  shared = new_worker("ltx", "shared"),
}

---@param hooks { on_stop?: fun(), ensure_autocmds?: fun() }
function M.configure(hooks)
  on_stop_cb = hooks.on_stop
  ensure_autocmds_cb = hooks.ensure_autocmds
end

---@param w LtxWorker
---@return string?
local function stderr_summary(w)
  if #w.stderr_lines == 0 then
    return nil
  end
  return vim.trim(table.concat(w.stderr_lines, "\n"))
end

---@param w LtxWorker
---@param reason string
local function fail_all(w, reason)
  local p = w.pending
  w.pending = {}
  for _, item in pairs(p) do
    util.close_timer(item.timer)
    vim.schedule(function()
      item.cb(reason, nil)
    end)
  end
end

---@param w LtxWorker
---@param payload table
---@return boolean
local function write_msg(w, payload)
  if not w.proc or w.proc:is_closing() then
    return false
  end
  local ok, encoded = pcall(vim.json.encode, payload)
  if not ok then
    return false
  end
  return pcall(function()
    w.proc:write(encoded .. "\n")
  end)
end

---@param w LtxWorker
---@param op string
---@param args table
---@param cb fun(err: string?, result: table?)
local function send_request(w, op, args, cb)
  w.next_id = w.next_id + 1
  local id = w.next_id
  local timeout = config.get().timeout_ms or 30000
  local timer = uv.new_timer()
  w.pending[id] = { id = id, timer = timer, cb = cb }

  if timer then
    timer:start(timeout, 0, function()
      local item = w.pending[id]
      if not item then
        return
      end
      w.pending[id] = nil
      util.close_timer(timer)
      vim.schedule(function()
        item.cb(("%s worker request timed out after %dms"):format(w.name, timeout), nil)
      end)
    end)
  end

  local ok = write_msg(w, { id = id, op = op, args = args })
  if not ok then
    local item = w.pending[id]
    w.pending[id] = nil
    util.close_timer(timer)
    if item then
      vim.schedule(function()
        item.cb(("failed to write request to %s worker"):format(w.name), nil)
      end)
    end
  end
end

---@param w LtxWorker
---@param line string
local function handle_line(w, line)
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
  local item = w.pending[id]
  if not item then
    return
  end
  w.pending[id] = nil
  util.close_timer(item.timer)

  if msg.ok == false then
    local emsg = tostring(msg.error or (w.name .. " worker error"))
    vim.schedule(function()
      item.cb(emsg, nil)
    end)
    return
  end

  vim.schedule(function()
    item.cb(nil, msg.result)
  end)
end

---@param w LtxWorker
---@return boolean ok, string? err
local function start_worker(w)
  if w.state == "ready" and w.proc and not w.proc:is_closing() then
    return true, nil
  end
  if ensure_autocmds_cb then
    ensure_autocmds_cb()
  end

  local cmd = M.resolve_cmd(w.kind)
  if not cmd then
    local err = ("ltx.nvim: invalid worker command configuration for %s"):format(w.name)
    fail_all(w, err)
    return false, err
  end
  if vim.fn.executable(cmd[1]) ~= 1 then
    local err = ("ltx.nvim: executable not found: %s"):format(cmd[1])
    fail_all(w, err)
    return false, err
  end

  w.stdout_buf = ""
  w.stderr_lines = {}

  local started_proc = nil ---@type vim.SystemObj?
  local ok, obj_or_err = pcall(vim.system, cmd, {
    stdin = true,
    text = false,
    stdout = function(err, data)
      if err or not data then
        return
      end
      w.stdout_buf = w.stdout_buf .. data
      while true do
        local nl = w.stdout_buf:find("\n", 1, true)
        if not nl then
          break
        end
        local line = w.stdout_buf:sub(1, nl - 1)
        w.stdout_buf = w.stdout_buf:sub(nl + 1)
        handle_line(w, line)
      end
    end,
    stderr = function(_, data)
      if not data then
        return
      end
      for _, line in ipairs(vim.split(data, "\n", { plain = true })) do
        if line ~= "" then
          w.stderr_lines[#w.stderr_lines + 1] = line
          if #w.stderr_lines > MAX_STDERR_LINES then
            table.remove(w.stderr_lines, 1)
          end
        end
      end
    end,
  }, function(res)
    vim.schedule(function()
      if w.proc ~= started_proc then
        return
      end
      local detail = stderr_summary(w)
      w.proc = nil
      w.state = "stopped"
      w.stdout_buf = ""
      local msg = ("%s worker exited (code %s)"):format(w.name, tostring(res and res.code or "?"))
      if detail and detail ~= "" then
        msg = msg .. ": " .. detail
      end
      fail_all(w, msg)
    end)
  end)

  if not ok then
    w.state = "stopped"
    local err = ("ltx.nvim: failed to start %s: %s"):format(cmd[1], tostring(obj_or_err))
    fail_all(w, err)
    return false, err
  end

  started_proc = obj_or_err
  w.proc = obj_or_err
  w.state = "ready"
  return true, nil
end

---@param w LtxWorker
local function stop_worker(w)
  local old = w.proc
  w.proc = nil
  w.state = "stopped"
  w.stdout_buf = ""
  if old and not old:is_closing() then
    pcall(function()
      old:kill("sigterm")
    end)
  end
  fail_all(w, w.name .. " worker stopped")
end

---@param op string
---@return LtxWorker
local function select_worker(op)
  local cfg = config.get()
  if type(cfg.cmd) == "table" and #cfg.cmd > 0 then
    return workers.shared
  end
  if op == "tikz" then
    return workers.tikz
  end
  if op == "typst" then
    return workers.typst
  end
  return workers.latex
end

---@param op string
---@param args table
---@param cb fun(err: string?, result: table?)
function M.request(op, args, cb)
  local w = select_worker(op)
  if w.state ~= "ready" or not w.proc or w.proc:is_closing() then
    local ok, err = start_worker(w)
    if not ok then
      vim.schedule(function()
        cb(err or (w.name .. " worker failed to start"), nil)
      end)
      return
    end
  end
  send_request(w, op, args, cb)
end

---@return integer?
function M.pid()
  for _, w in ipairs({ workers.latex, workers.tikz, workers.typst, workers.shared }) do
    if w.proc and not w.proc:is_closing() then
      return w.proc.pid
    end
  end
  return nil
end

function M.stop()
  if on_stop_cb then
    on_stop_cb()
  end
  stop_worker(workers.latex)
  stop_worker(workers.tikz)
  stop_worker(workers.typst)
  stop_worker(workers.shared)
end

function M.restart()
  M.stop()
  local cfg = config.get()
  if type(cfg.cmd) == "table" and #cfg.cmd > 0 then
    start_worker(workers.shared)
  else
    start_worker(workers.latex)
  end
end

---@param w LtxWorker
---@return table
local function worker_status(w)
  local pid = (w.proc and not w.proc:is_closing()) and w.proc.pid or nil
  return {
    state = w.state,
    pid = pid,
    cmd = M.resolve_cmd(w.kind),
    pending = vim.tbl_count(w.pending),
  }
end

---@return table
function M.status()
  local cfg = config.get()
  if type(cfg.cmd) == "table" and #cfg.cmd > 0 then
    return worker_status(workers.shared)
  end
  local l = worker_status(workers.latex)
  local t = worker_status(workers.tikz)
  local y = worker_status(workers.typst)
  return {
    state = (l.state == "ready" or t.state == "ready" or y.state == "ready") and "ready" or "stopped",
    pid = l.pid or t.pid or y.pid,
    pending = l.pending + t.pending + y.pending,
    latex = l,
    tikz = t,
    typst = y,
  }
end

return M
