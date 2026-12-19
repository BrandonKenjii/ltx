local display = require("ltx.display")

local M = {}

---@class LtxRenderEntry
---@field path string
---@field title? string
---@field kind? "latex"|"tikz"|"image"
---@field width? integer
---@field height? integer
---@field dpi? integer
---@field source? string
---@field timestamp? number
---@field pid? integer

---@param win integer
---@param is_float boolean
function M.configure_viewer_win(win, is_float)
  local wo = vim.wo[win]
  wo.number = false
  wo.relativenumber = false
  wo.cursorline = false
  wo.cursorcolumn = false
  wo.signcolumn = "no"
  wo.foldcolumn = "0"
  wo.colorcolumn = ""
  wo.wrap = false
  wo.spell = false
  wo.list = false
  wo.statuscolumn = ""
  if is_float then
    wo.winblend = 0
  end
  pcall(function()
    wo.winfixbuf = true
  end)
end

---@param filetype? string
---@param unlisted? boolean
---@return integer buf
function M.create_scratch_buf(filetype, unlisted)
  local buf = vim.api.nvim_create_buf(false, true)
  vim.bo[buf].bufhidden = "wipe"
  vim.bo[buf].buftype = "nofile"
  vim.bo[buf].swapfile = false
  if unlisted then
    vim.bo[buf].buflisted = false
  end
  if filetype then
    vim.bo[buf].filetype = filetype
  end
  return buf
end

---@param buf integer
---@param lines string[]
function M.set_buf_lines(buf, lines)
  if not vim.api.nvim_buf_is_valid(buf) then
    return
  end
  vim.bo[buf].modifiable = true
  vim.api.nvim_buf_set_lines(buf, 0, -1, false, lines)
  vim.bo[buf].modifiable = false
  vim.bo[buf].modified = false
end

---@param path string
function M.yank_path(path)
  if not path or path == "" then
    return
  end
  pcall(vim.fn.setreg, '"', path)
  pcall(vim.fn.setreg, "+", path)
  vim.notify("Copied path: " .. path, vim.log.levels.INFO)
end

---@param entry LtxRenderEntry
function M.ensure_entry_dims(entry)
  if not entry.width or not entry.height then
    local w, h = display.png_dim(entry.path)
    entry.width = entry.width or w
    entry.height = entry.height or h
  end
end

---@param buf integer
---@param placement_ref { placement: LtxPlacement? }
---@param entry LtxRenderEntry
---@param max_cols integer
---@param max_rows integer
---@param opts? { center_in_win?: boolean, win_cols?: integer, win_rows?: integer, pixel_scale?: number }
---@return integer cols, integer rows
function M.render_entry_in_buf(buf, placement_ref, entry, max_cols, max_rows, opts)
  opts = opts or {}
  if placement_ref.placement then
    placement_ref.placement:close()
    placement_ref.placement = nil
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
    M.set_buf_lines(buf, lines)
    local w = 24
    for _, l in ipairs(lines) do
      w = math.max(w, vim.fn.strdisplaywidth(l) + 1)
    end
    return math.min(max_cols, w), math.min(max_rows, #lines)
  end

  local cols, rows = display.fit_cells(px_w, px_h, max_cols, max_rows, opts.pixel_scale or 1.0)
  local pad_left, pad_top = 0, 0
  if opts.center_in_win then
    pad_left = math.max(0, math.floor(((opts.win_cols or max_cols) - cols) / 2))
    pad_top = math.max(0, math.floor(((opts.win_rows or max_rows) - rows) / 2))
  end

  local p, err = display.place(buf, entry.path, {
    mode = "buffer",
    cols = cols,
    rows = rows,
    pad_left = pad_left,
    pad_top = pad_top,
  })
  if not p then
    local lines = { " Failed to display image: " .. tostring(err), " File: " .. entry.path }
    M.set_buf_lines(buf, lines)
    return math.min(max_cols, 60), #lines
  end
  placement_ref.placement = p
  return cols, rows
end

return M
