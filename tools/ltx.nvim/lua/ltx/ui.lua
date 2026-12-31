local config = require("ltx.config")
local display = require("ltx.display")
local util = require("ltx.util")

local uv = vim.uv or vim.loop

local M = {}

---@class LtxRenderEntry
---@field path string
---@field title? string
---@field kind? "latex"|"tikz"|"typst"|"image"
---@field width? integer
---@field height? integer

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

---@param path string
local function yank_path(path)
  if not path or path == "" then
    return
  end
  pcall(vim.fn.setreg, '"', path)
  pcall(vim.fn.setreg, "+", path)
  vim.notify("Copied path: " .. path, vim.log.levels.INFO)
end

---@param entry LtxRenderEntry
local function ensure_entry_dims(entry)
  if not entry.width or not entry.height then
    local w, h = display.png_dim(entry.path)
    entry.width = entry.width or w
    entry.height = entry.height or h
  end
end

---@param buf integer
---@param entry LtxRenderEntry
---@param max_cols integer
---@param max_rows integer
---@param opts? { pixel_scale?: number }
---@return integer cols, integer rows
local function render_entry_in_buf(buf, entry, max_cols, max_rows, opts)
  opts = opts or {}
  if preview.placement then
    preview.placement:close()
    preview.placement = nil
  end
  display.clear_buffer(buf)

  local e = display.env()
  local px_w, px_h = entry.width, entry.height
  if not px_w or not px_h then
    px_w, px_h = display.png_dim(entry.path)
  end

  if not e.supported or not px_w or not px_h then
    local reason = not e.supported
        and ("Kitty graphics unavailable (%s)"):format(not vim.o.termguicolors and "enable termguicolors" or e.name)
      or "Unable to read PNG dimensions"
    local lines = {
      " " .. (entry.title or vim.fs.basename(entry.path)),
      " " .. reason,
      " File: " .. entry.path,
      " View: kitten icat " .. vim.fn.shellescape(entry.path),
    }
    util.set_buf_lines(buf, lines)
    local w = 24
    for _, l in ipairs(lines) do
      w = math.max(w, vim.fn.strdisplaywidth(l) + 1)
    end
    return math.min(max_cols, w), math.min(max_rows, #lines)
  end

  local cols, rows = display.fit_cells(px_w, px_h, max_cols, max_rows, opts.pixel_scale or 1.0)
  local p, err = display.place(buf, entry.path, {
    mode = "buffer",
    cols = cols,
    rows = rows,
    px_w = px_w,
    px_h = px_h,
  })
  if not p then
    local lines = { " Failed to display image: " .. tostring(err), " File: " .. entry.path }
    util.set_buf_lines(buf, lines)
    return math.min(max_cols, 60), #lines
  end
  preview.placement = p
  return cols, rows
end

---@param bump_seq? boolean
local function close_preview_internal(bump_seq)
  if bump_seq then
    preview.seq = preview.seq + 1
  end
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

function M.close_preview()
  close_preview_internal(true)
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
  if preview.win and vim.api.nvim_win_is_valid(preview.win) then
    local win_id = preview.win
    vim.api.nvim_create_autocmd("WinClosed", {
      group = preview.augroup,
      pattern = tostring(win_id),
      once = true,
      callback = function()
        if preview.win == win_id then
          close_preview_internal(false)
        end
      end,
    })
  end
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
        close_preview_internal(false)
        local msg = (" Rendering %s… "):format(title or "LaTeX")
        local buf = util.create_scratch_buf()
        util.set_buf_lines(buf, { msg })
        local ok, win = pcall(vim.api.nvim_open_win, buf, false, {
          relative = "cursor",
          row = 1,
          col = 0,
          width = math.max(20, vim.fn.strdisplaywidth(msg) + 2),
          height = 1,
          style = "minimal",
          border = config.get().border,
          focusable = false,
          zindex = 60,
        })
        if not ok then
          pcall(vim.api.nvim_buf_delete, buf, { force = true })
          return
        end
        util.configure_viewer_win(win, true)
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
    close_preview_internal(false)
  end
end

---@param entry LtxRenderEntry
---@param opts? { pin?: boolean, center?: boolean, enter?: boolean, pixel_scale?: number, seq?: integer }
function M.show_preview(entry, opts)
  opts = opts or {}
  if opts.seq and opts.seq ~= preview.seq then
    return
  end
  close_preview_internal(not opts.seq)

  local cfg = config.get()
  local usable_cols = math.max(20, vim.o.columns - 4)
  local usable_lines = math.max(6, vim.o.lines - vim.o.cmdheight - 4)
  local max_cols = config.resolve_dim(cfg.preview.max_width, usable_cols, 12)
  local max_rows = config.resolve_dim(cfg.preview.max_height, usable_lines, 3)

  local buf = util.create_scratch_buf("ltx_preview")
  ensure_entry_dims(entry)
  local cols, rows = render_entry_in_buf(buf, entry, max_cols, max_rows, {
    pixel_scale = opts.pixel_scale,
  })
  local win_cfg = compute_win_config(math.max(18, cols), math.max(1, rows), usable_cols, usable_lines, cfg.border, opts.center)
  local ok, win = pcall(vim.api.nvim_open_win, buf, opts.enter == true, win_cfg)
  if not ok then
    if preview.placement then
      preview.placement:close()
      preview.placement = nil
    end
    pcall(vim.api.nvim_buf_delete, buf, { force = true })
    vim.notify("ltx.nvim: failed to open preview window: " .. tostring(win), vim.log.levels.ERROR)
    return
  end
  util.configure_viewer_win(win, true)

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
      yank_path(preview.info.path)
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
