local client = require("ltx.client")
local config = require("ltx.config")
local display = require("ltx.display")
local common = require("ltx.ui.common")
local history = require("ltx.ui.history")
local preview = require("ltx.ui.preview")
local util = require("ltx.util")

local uv = vim.uv or vim.loop

local M = {}

local watch = {
  active = false,
  background = false,
  fs = nil, ---@type uv.uv_fs_event_t?
  timer = nil, ---@type uv.uv_timer_t?
  buf = nil, ---@type integer?
  win = nil, ---@type integer?
  placement = nil, ---@type LtxPlacement?
  layout = "split", ---@type "split"|"float"
  entries = {}, ---@type LtxRenderEntry[]
  index = 1,
  last_seen_sig = nil, ---@type string?
  augroup = nil, ---@type integer?
  closing = false,
}

local function float_config(win_w, win_h)
  local cfg = config.get()
  local anchor = cfg.watch.float_anchor or "NE"
  local top = anchor:sub(1, 1) == "N"
  local left = anchor:sub(2, 2) == "W"
  return {
    relative = "editor",
    row = top and 1 or math.max(1, vim.o.lines - vim.o.cmdheight - win_h - 3),
    col = left and 1 or math.max(1, vim.o.columns - win_w - 3),
    width = win_w,
    height = win_h,
    style = "minimal",
    border = cfg.border,
    zindex = 45,
  }
end

local function update_chrome()
  if not watch.win or not vim.api.nvim_win_is_valid(watch.win) then
    return
  end
  local entry = watch.entries[watch.index]
  local title
  if entry then
    local label = entry.title or vim.fs.basename(entry.path)
    local dims = (entry.width and entry.height) and (" %dx%d"):format(entry.width, entry.height) or ""
    title = ("ltx watch [%d/%d] %s%s"):format(watch.index, #watch.entries, label, dims)
  else
    title = "ltx watch (waiting for renders…)"
  end
  if watch.layout == "float" then
    pcall(vim.api.nvim_win_set_config, watch.win, {
      title = " " .. title .. " ",
      title_pos = "center",
      footer = " [[]/[]] nav  [s] split  [y] yank  [q] quit ",
      footer_pos = "center",
    })
  else
    pcall(function()
      vim.wo[watch.win].winbar = " %#Title#" .. title:gsub("%%", "%%%%") .. "%*  %#Comment#[ / ] nav · s float · q quit%*"
    end)
  end
end

local function redraw()
  if not watch.buf or not vim.api.nvim_buf_is_valid(watch.buf) then
    return
  end
  if not watch.win or not vim.api.nvim_win_is_valid(watch.win) then
    return
  end
  local cfg = config.get()
  local entry = watch.entries[watch.index]
  if not entry then
    if watch.placement then
      watch.placement:close()
      watch.placement = nil
    end
    display.clear_buffer(watch.buf)
    common.set_buf_lines(watch.buf, {
      "",
      "  Waiting for ltx MCP renders in:",
      "  " .. cfg.render_dir,
      "",
      "  Trigger render_latex or render_tikz from your MCP client",
      "  (e.g. Antigravity CLI) or run :Ltx in another buffer.",
    })
    update_chrome()
    return
  end

  common.ensure_entry_dims(entry)
  if watch.layout == "float" then
    local max_cols = config.resolve_dim(cfg.watch.width, math.max(20, vim.o.columns - 6), 24)
    local max_rows = config.resolve_dim(cfg.watch.height, math.max(6, vim.o.lines - vim.o.cmdheight - 6), 5)
    local cols, rows = common.render_entry_in_buf(watch.buf, watch, entry, max_cols, max_rows, {
      pixel_scale = cfg.scale,
    })
    pcall(vim.api.nvim_win_set_config, watch.win, float_config(math.max(28, cols), math.max(3, rows)))
  else
    local win_w = math.max(10, vim.api.nvim_win_get_width(watch.win))
    local win_h = math.max(3, vim.api.nvim_win_get_height(watch.win) - 1)
    common.render_entry_in_buf(watch.buf, watch, entry, win_w, win_h, {
      center_in_win = true,
      win_cols = win_w,
      win_rows = win_h,
      pixel_scale = cfg.scale,
    })
  end
  update_chrome()
end

local open_window ---@type fun(focus: boolean)

local function toggle_layout()
  local next_layout = watch.layout == "split" and "float" or "split"
  watch.closing = true
  if watch.placement then
    watch.placement:close()
    watch.placement = nil
  end
  if watch.win and vim.api.nvim_win_is_valid(watch.win) then
    local closed = pcall(vim.api.nvim_win_close, watch.win, true)
    if not closed and vim.api.nvim_win_is_valid(watch.win) then
      watch.closing = false
      vim.notify("ltx.nvim: cannot close the only window to toggle layout", vim.log.levels.WARN)
      return
    end
  end
  watch.win = nil
  watch.buf = nil
  watch.closing = false
  watch.layout = next_layout
  open_window(true)
  redraw()
end

local function create_watch_buf()
  local buf = common.create_scratch_buf("ltx_watch", true)
  pcall(vim.api.nvim_buf_set_name, buf, "ltx://watch")
  local function nav(delta)
    if #watch.entries == 0 then
      return
    end
    watch.index = math.max(1, math.min(#watch.entries, watch.index + delta))
    redraw()
  end
  vim.keymap.set("n", "q", M.watch_stop, { buffer = buf, silent = true, desc = "Close ltx watch" })
  vim.keymap.set("n", "[", function() nav(1) end, { buffer = buf, silent = true, desc = "Older render" })
  vim.keymap.set("n", "k", function() nav(1) end, { buffer = buf, silent = true, desc = "Older render" })
  vim.keymap.set("n", "]", function() nav(-1) end, { buffer = buf, silent = true, desc = "Newer render" })
  vim.keymap.set("n", "j", function() nav(-1) end, { buffer = buf, silent = true, desc = "Newer render" })
  vim.keymap.set("n", "g", function()
    watch.entries = history.list_history()
    watch.index = 1
    redraw()
  end, { buffer = buf, silent = true, desc = "Jump to latest render" })
  vim.keymap.set("n", "r", function()
    watch.entries = history.list_history()
    watch.index = math.min(watch.index, math.max(1, #watch.entries))
    redraw()
  end, { buffer = buf, silent = true, desc = "Refresh ltx watch" })
  vim.keymap.set("n", "y", function()
    local entry = watch.entries[watch.index]
    if entry then
      common.yank_path(entry.path)
    end
  end, { buffer = buf, silent = true, desc = "Yank rendered PNG path" })
  vim.keymap.set("n", "<CR>", function()
    local entry = watch.entries[watch.index]
    if entry then
      preview.show_preview(vim.deepcopy(entry), { center = true, pin = true, enter = true, pixel_scale = config.get().scale })
    end
  end, { buffer = buf, silent = true, desc = "Open centered preview" })
  vim.keymap.set("n", "s", toggle_layout, { buffer = buf, silent = true, desc = "Toggle split/float layout" })
  return buf
end

open_window = function(focus)
  if watch.win and vim.api.nvim_win_is_valid(watch.win) then
    if focus then
      vim.api.nvim_set_current_win(watch.win)
    end
    return
  end
  local cfg = config.get()
  local prev_win = vim.api.nvim_get_current_win()
  if not watch.buf or not vim.api.nvim_buf_is_valid(watch.buf) then
    watch.buf = create_watch_buf()
  end

  local win ---@type integer
  if watch.layout == "float" then
    local w = config.resolve_dim(cfg.watch.width, math.max(20, vim.o.columns - 6), 30)
    local h = config.resolve_dim(cfg.watch.height, math.max(6, vim.o.lines - vim.o.cmdheight - 6), 6)
    win = vim.api.nvim_open_win(watch.buf, focus == true, float_config(w, h))
    common.configure_viewer_win(win, true)
  else
    local split_cmd
    if cfg.watch.position == "below" then
      split_cmd = ("botright %dsplit"):format(config.resolve_dim(cfg.watch.height, math.max(6, vim.o.lines - 4), 6))
    else
      split_cmd = ("botright vertical %dsplit"):format(config.resolve_dim(cfg.watch.width, math.max(20, vim.o.columns - 4), 28))
    end
    vim.cmd(split_cmd)
    win = vim.api.nvim_get_current_win()
    vim.api.nvim_win_set_buf(win, watch.buf)
    common.configure_viewer_win(win, false)
    if not focus and vim.api.nvim_win_is_valid(prev_win) then
      vim.api.nvim_set_current_win(prev_win)
    end
  end
  watch.win = win

  if watch.augroup then
    pcall(vim.api.nvim_del_augroup_by_id, watch.augroup)
  end
  watch.augroup = vim.api.nvim_create_augroup("ltx.watch", { clear = true })
  vim.api.nvim_create_autocmd({ "WinResized", "VimResized" }, {
    group = watch.augroup,
    callback = function()
      vim.schedule(redraw)
    end,
  })
  vim.api.nvim_create_autocmd("User", {
    group = watch.augroup,
    pattern = "LtxTermSizeReady",
    callback = function()
      vim.schedule(redraw)
    end,
  })
  vim.api.nvim_create_autocmd("WinClosed", {
    group = watch.augroup,
    pattern = tostring(win),
    once = true,
    callback = function()
      if watch.closing then
        return
      end
      watch.win = nil
      if not watch.background then
        M.watch_stop()
      end
    end,
  })
end

---@return string?
local function compute_latest_sig()
  local cfg = config.get()
  local dir = cfg.render_dir
  local latest_path = dir .. "/latest.json"
  local lst = uv.fs_stat(latest_path)
  if lst then
    local data = history.read_json(latest_path)
    if type(data) == "table" and type(data.path) == "string" then
      if cfg.watch.ignore_self and data.pid and data.pid == client.pid() then
        return watch.last_seen_sig
      end
      return ("latest:%s:%s"):format(data.path, tostring(data.timestamp or (lst.mtime and lst.mtime.sec) or 0))
    end
  end
  local entries = history.list_history(dir)
  if #entries > 0 then
    local top = entries[1]
    if cfg.watch.ignore_self and top.pid and top.pid == client.pid() then
      return watch.last_seen_sig
    end
    return ("png:%s:%s"):format(top.path, tostring(top.timestamp or 0))
  end
  return nil
end

local function on_watch_event()
  if not watch.active then
    return
  end
  local sig = compute_latest_sig()
  if sig == watch.last_seen_sig then
    return
  end
  watch.last_seen_sig = sig
  watch.entries = history.list_history()
  watch.index = 1
  if not watch.win or not vim.api.nvim_win_is_valid(watch.win) then
    if watch.background then
      open_window(false)
    else
      return
    end
  end
  redraw()
end

local function start_fs_watcher(dir, debounce_ms)
  local fs = uv.new_fs_event()
  if not fs then
    vim.notify("ltx.nvim: failed to initialize filesystem watcher", vim.log.levels.ERROR)
    return false
  end
  local ok, err = fs:start(dir, {}, function(ferr, fname)
    if ferr then
      return
    end
    if type(fname) == "string" and (fname:find("^%.") or (fname ~= "latest.json" and not fname:lower():match("%.png$"))) then
      return
    end
    util.close_timer(watch.timer)
    local t = uv.new_timer()
    watch.timer = t
    if t then
      t:start(debounce_ms, 0, function()
        util.close_timer(t)
        if watch.timer == t then
          watch.timer = nil
        end
        vim.schedule(on_watch_event)
      end)
    end
  end)
  if not ok then
    pcall(function()
      fs:close()
    end)
    vim.notify("ltx.nvim: cannot watch " .. dir .. ": " .. tostring(err), vim.log.levels.ERROR)
    return false
  end
  watch.fs = fs
  watch.active = true
  vim.api.nvim_create_autocmd("VimLeavePre", {
    group = vim.api.nvim_create_augroup("ltx.watch.leave", { clear = true }),
    once = true,
    callback = M.watch_stop,
  })
  return true
end

---@param opts? { layout?: "split"|"float", background?: boolean, focus?: boolean }
function M.watch_start(opts)
  opts = opts or {}
  local cfg = config.get()
  local dir = cfg.render_dir
  vim.fn.mkdir(dir, "p")

  watch.layout = opts.layout or cfg.watch.layout or "split"
  watch.background = opts.background == true
  if not watch.active and not start_fs_watcher(dir, cfg.watch.debounce_ms or 60) then
    return
  end

  watch.entries = history.list_history(dir)
  watch.index = 1
  watch.last_seen_sig = compute_latest_sig()
  if not watch.background then
    open_window(opts.focus == true)
    redraw()
  end
end

function M.watch_stop()
  watch.active = false
  watch.background = false
  util.close_timer(watch.timer)
  watch.timer = nil
  if watch.fs and not watch.fs:is_closing() then
    pcall(function()
      watch.fs:stop()
      watch.fs:close()
    end)
  end
  watch.fs = nil
  if watch.augroup then
    pcall(vim.api.nvim_del_augroup_by_id, watch.augroup)
    watch.augroup = nil
  end
  if watch.placement then
    watch.placement:close()
    watch.placement = nil
  end
  watch.closing = true
  if watch.win and vim.api.nvim_win_is_valid(watch.win) then
    pcall(vim.api.nvim_win_close, watch.win, true)
  end
  if watch.buf and vim.api.nvim_buf_is_valid(watch.buf) then
    pcall(vim.api.nvim_buf_delete, watch.buf, { force = true })
  end
  watch.closing = false
  watch.win = nil
  watch.buf = nil
end

---@param opts? { layout?: "split"|"float" }
function M.watch_toggle(opts)
  if watch.active and watch.win and vim.api.nvim_win_is_valid(watch.win) then
    M.watch_stop()
  else
    M.watch_start(opts)
  end
end

---@param opts? { pin?: boolean, center?: boolean }
function M.show_latest(opts)
  opts = opts or {}
  local entries = history.list_history()
  if #entries == 0 then
    vim.notify("ltx.nvim: no renders found in " .. config.get().render_dir, vim.log.levels.INFO)
    return
  end
  preview.show_preview(entries[1], {
    pin = opts.pin,
    center = opts.center ~= false,
    pixel_scale = config.get().scale,
  })
end

function M.pick()
  local entries = history.list_history()
  if #entries == 0 then
    vim.notify("ltx.nvim: no renders found in " .. config.get().render_dir, vim.log.levels.INFO)
    return
  end
  vim.ui.select(entries, {
    prompt = "ltx renders:",
    ---@param item LtxRenderEntry
    format_item = function(item)
      local tag = item.kind == "tikz" and "[tikz]" or "[latex]"
      local title = item.title or vim.fs.basename(item.path)
      local when = item.timestamp and os.date("%H:%M:%S", math.floor(item.timestamp)) or ""
      local src = item.source and (" — " .. item.source:gsub("%s+", " "):sub(1, 50)) or ""
      return ("%s %s %s%s"):format(when, tag, title, src)
    end,
  }, function(choice)
    if not choice then
      return
    end
    if watch.active and watch.win and vim.api.nvim_win_is_valid(watch.win) then
      watch.entries = entries
      for i, e in ipairs(entries) do
        if e.path == choice.path then
          watch.index = i
          break
        end
      end
      redraw()
    else
      preview.show_preview(choice, { center = true, pin = true, enter = true, pixel_scale = config.get().scale })
    end
  end)
end

---@return boolean
function M.is_watching()
  return watch.active
end

return M
