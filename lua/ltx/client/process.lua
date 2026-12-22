local config = require("ltx.config")
local util = require("ltx.util")

local uv = vim.uv or vim.loop

local M = {}

---@class LtxPending
---@field id integer
---@field timer? uv.uv_timer_t
---@field cb fun(err: string?, result: table?)

local MAX_STDERR_LINES = 20

local proc = nil ---@type vim.SystemObj?
local state = "stopped" ---@type "stopped"|"ready"
local next_id = 0
local stdout_buf = ""
local stderr_lines = {} ---@type string[]
local pending = {} ---@type table<integer, LtxPending>
local on_stop_cb = nil ---@type fun()?
local ensure_autocmds_cb = nil ---@type fun()?

---@param hooks { on_stop?: fun(), ensure_autocmds?: fun() }
function M.configure(hooks)
  on_stop_cb = hooks.on_stop
  ensure_autocmds_cb = hooks.ensure_autocmds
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
    util.close_timer(item.timer)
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
  return pcall(function()
    proc:write(encoded .. "\n")
  end)
end

---@param op string
---@param args table
---@param cb fun(err: string?, result: table?)
local function send_request(op, args, cb)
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
      util.close_timer(timer)
      vim.schedule(function()
        item.cb(("ltx worker request timed out after %dms"):format(timeout), nil)
      end)
    end)
  end

  local ok = write_msg({ id = id, op = op, args = args })
  if not ok then
    local item = pending[id]
    pending[id] = nil
    util.close_timer(timer)
    if item then
      vim.schedule(function()
        item.cb("failed to write request to ltx worker", nil)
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
  util.close_timer(item.timer)

  if msg.ok == false then
    local emsg = tostring(msg.error or "ltx worker error")
    vim.schedule(function()
      item.cb(emsg, nil)
    end)
    return
  end

  vim.schedule(function()
    item.cb(nil, msg.result)
  end)
end

local function on_stdout(err, data)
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
end

local function on_stderr(_, data)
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
end

---@return boolean ok, string? err
function M.start()
  if state == "ready" and proc and not proc:is_closing() then
    return true, nil
  end
  if ensure_autocmds_cb then
    ensure_autocmds_cb()
  end

  local cfg = config.get()
  local cmd = cfg.cmd
  if type(cmd) ~= "table" or #cmd == 0 or type(cmd[1]) ~= "string" then
    local err = "ltx.nvim: invalid `cmd` configuration"
    fail_all(err)
    return false, err
  end
  if vim.fn.executable(cmd[1]) ~= 1 then
    local err = ("ltx.nvim: executable not found: %s"):format(cmd[1])
    fail_all(err)
    return false, err
  end

  stdout_buf = ""
  stderr_lines = {}

  local started_proc = nil ---@type vim.SystemObj?
  local ok, obj_or_err = pcall(vim.system, cmd, {
    stdin = true,
    text = false,
    stdout = on_stdout,
    stderr = on_stderr,
  }, function(res)
    vim.schedule(function()
      if proc ~= started_proc then
        return
      end
      local detail = stderr_summary()
      proc = nil
      state = "stopped"
      stdout_buf = ""
      local msg = ("ltx worker exited (code %s)"):format(tostring(res and res.code or "?"))
      if detail and detail ~= "" then
        msg = msg .. ": " .. detail
      end
      fail_all(msg)
    end)
  end)

  if not ok then
    state = "stopped"
    local err = ("ltx.nvim: failed to start %s: %s"):format(cmd[1], tostring(obj_or_err))
    fail_all(err)
    return false, err
  end

  started_proc = obj_or_err
  proc = obj_or_err
  state = "ready"
  return true, nil
end

---@param op string
---@param args table
---@param cb fun(err: string?, result: table?)
function M.request(op, args, cb)
  if state ~= "ready" or not proc or proc:is_closing() then
    local ok, err = M.start()
    if not ok then
      vim.schedule(function()
        cb(err or "ltx worker failed to start", nil)
      end)
      return
    end
  end
  send_request(op, args, cb)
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
  if on_stop_cb then
    on_stop_cb()
  end
  if old and not old:is_closing() then
    pcall(function()
      old:kill("sigterm")
    end)
  end
  fail_all("ltx worker stopped")
end

function M.restart()
  M.stop()
  M.start()
end

---@return table
function M.status()
  return {
    state = state,
    pid = M.pid(),
    cmd = config.get().cmd,
    pending = vim.tbl_count(pending),
  }
end

return M
