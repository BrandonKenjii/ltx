local config = require("ltx.config")
local common = require("ltx.ui.common")
local history = require("ltx.ui.history")
local util = require("ltx.util")

local uv = vim.uv or vim.loop

local M = {}

local preview = {
  buf = nil, ---@type integer?
  win = nil, ---@type integer?
  placement = nil, ---@type LtxPlacement?
  pinned = false,
  augroup = nil, ---@type integer?
  info = nil, ---@type LtxRenderEntry?
  load_timer = nil, ---@type uv.uv_timer_t?
  seq = 0,
}

local function cancel_load_timer()
  util.close_timer(preview.load_timer)
  preview.load_timer = nil
end

function M.close_preview()
  cancel_load_timer()
  if preview.augroup then
    pcall(vim.api.nvim_del_augroup_by_id, preview.augroup)
    preview.augroup = nil
  end
  if preview.placement then
    preview.placement:close()
    preview.placement = nil
  end
  if preview.win and vim.api.nvim_win_is_valid(preview.win) then
    pcall(vim.api.nvim_win_close, preview.win, true)
  end
  if preview.buf and vim.api.nvim_buf_is_valid(preview.buf) then
    pcall(vim.api.nvim_buf_delete, preview.buf, { force = true })
  end
  preview.buf = nil
  preview.win = nil
  preview.info = nil
  preview.pinned = false
end

local function update_chrome()
  if not preview.win or not vim.api.nvim_win_is_valid(preview.win) or not preview.info then
    return
  end
  local label = preview.info.title or vim.fs.basename(preview.info.path)
  local dims = (preview.info.width and preview.info.height)
      and (" (%dx%d)"):format(preview.info.width, preview.info.height)
    or ""
  local pin_tag = preview.pinned and " [pinned]" or ""
  local pin_hint = preview.pinned and "[p] unpin" or "[p] pin"
  local w = vim.api.nvim_win_get_width(preview.win)
  local footer = w >= 30 and (" [q] close  %s  [y] yank "):format(pin_hint) or " [q] [p] [y] "
  pcall(vim.api.nvim_win_set_config, preview.win, {
    title = (" ltx · %s%s%s "):format(label, dims, pin_tag),
    title_pos = "center",
    footer = footer,
    footer_pos = "center",
  })
end

local function install_autocmds()
  if preview.augroup then
    pcall(vim.api.nvim_del_augroup_by_id, preview.augroup)
    preview.augroup = nil
  end
  preview.augroup = vim.api.nvim_create_augroup("ltx.preview", { clear = true })
  if preview.pinned then
    return
  end
  local events = config.get().preview.close_events
  if not events or #events == 0 then
    return
  end
  vim.api.nvim_create_autocmd(events, {
    group = preview.augroup,
    callback = function(ev)
      if not preview.win or not vim.api.nvim_win_is_valid(preview.win) then
        return true
      end
      if ev.event == "BufLeave" then
        vim.schedule(function()
          if preview.win and vim.api.nvim_win_is_valid(preview.win) and vim.api.nvim_get_current_win() ~= preview.win then
            M.close_preview()
          end
        end)
        return
      end
      if vim.api.nvim_get_current_win() ~= preview.win then
        M.close_preview()
      end
    end,
  })
end

local function compute_win_config(win_w, win_h, usable_cols, usable_lines, border, center)
  local use_center = center or (win_w > usable_cols * 0.65 and win_h > usable_lines * 0.5)
  local row, col
  if use_center then
    row = math.max(1, math.floor((vim.o.lines - vim.o.cmdheight - win_h - 2) / 2))
    col = math.max(1, math.floor((vim.o.columns - win_w - 2) / 2))
  else
    local cur_row, cur_col = vim.fn.screenrow(), vim.fn.screencol()
    local below = vim.o.lines - vim.o.cmdheight - cur_row - 1
    local above = cur_row - 2
    if below >= win_h + 2 then
      row = cur_row
    elseif above >= win_h + 2 then
      row = cur_row - win_h - 3
    else
      row = math.max(1, math.floor((vim.o.lines - vim.o.cmdheight - win_h - 2) / 2))
    end
    col = cur_col - 1
    if col + win_w + 2 > vim.o.columns then
      col = math.max(0, vim.o.columns - win_w - 2)
    end
  end
  return {
    relative = "editor",
    row = math.max(0, row),
    col = math.max(0, col),
    width = win_w,
    height = win_h,
    style = "minimal",
    border = border,
    zindex = 60,
  }
end

---@param title? string
---@return integer seq
function M.begin_loading(title)
  preview.seq = preview.seq + 1
  local seq = preview.seq
  cancel_load_timer()
  local timer = uv.new_timer()
  preview.load_timer = timer
  if timer then
    timer:start(180, 0, function()
      util.close_timer(timer)
      if preview.load_timer == timer then
        preview.load_timer = nil
      end
      vim.schedule(function()
        if preview.seq ~= seq then
          return
        end
        if preview.win and vim.api.nvim_win_is_valid(preview.win) and preview.info then
          return
        end
        local msg = (" Rendering %s… "):format(title or "LaTeX")
        local buf = common.create_scratch_buf()
        common.set_buf_lines(buf, { msg })
        local win = vim.api.nvim_open_win(buf, false, {
          relative = "cursor",
          row = 1,
          col = 0,
          width = math.max(20, #msg + 2),
          height = 1,
          style = "minimal",
          border = config.get().border,
          focusable = false,
          zindex = 60,
        })
        common.configure_viewer_win(win, true)
        preview.buf = buf
        preview.win = win
      end)
    end)
  end
  return seq
end

---@param seq integer
---@return boolean
function M.is_current_seq(seq)
  return preview.seq == seq
end

---@param seq integer
function M.cancel_loading(seq)
  if preview.seq ~= seq then
    return
  end
  cancel_load_timer()
  if preview.win and vim.api.nvim_win_is_valid(preview.win) and not preview.info then
    M.close_preview()
  end
end

---@param entry LtxRenderEntry
---@param opts? { pin?: boolean, center?: boolean, enter?: boolean, pixel_scale?: number, seq?: integer }
function M.show_preview(entry, opts)
  opts = opts or {}
  if opts.seq and opts.seq ~= preview.seq then
    return
  end
  M.close_preview()
  history.record_session(entry)

  local cfg = config.get()
  local usable_cols = math.max(20, vim.o.columns - 4)
  local usable_lines = math.max(6, vim.o.lines - vim.o.cmdheight - 4)
  local max_cols = config.resolve_dim(cfg.preview.max_width, usable_cols, 12)
  local max_rows = config.resolve_dim(cfg.preview.max_height, usable_lines, 3)

  local buf = common.create_scratch_buf("ltx_preview")
  common.ensure_entry_dims(entry)
  local cols, rows = common.render_entry_in_buf(buf, preview, entry, max_cols, max_rows, {
    pixel_scale = opts.pixel_scale,
  })
  local win_cfg = compute_win_config(math.max(18, cols), math.max(1, rows), usable_cols, usable_lines, cfg.border, opts.center)
  local win = vim.api.nvim_open_win(buf, opts.enter == true, win_cfg)
  common.configure_viewer_win(win, true)

  preview.buf = buf
  preview.win = win
  preview.info = entry
  if opts.pin ~= nil then
    preview.pinned = opts.pin
  else
    preview.pinned = cfg.preview.pin
  end

  vim.keymap.set("n", "q", M.close_preview, { buffer = buf, silent = true, desc = "Close ltx preview" })
  vim.keymap.set("n", "<Esc>", M.close_preview, { buffer = buf, silent = true, desc = "Close ltx preview" })
  vim.keymap.set("n", "y", function()
    if preview.info then
      common.yank_path(preview.info.path)
    end
  end, { buffer = buf, silent = true, desc = "Yank rendered PNG path" })
  vim.keymap.set("n", "p", function()
    preview.pinned = not preview.pinned
    install_autocmds()
    update_chrome()
  end, { buffer = buf, silent = true, desc = "Toggle pin on ltx preview" })

  update_chrome()
  install_autocmds()
end

return M
