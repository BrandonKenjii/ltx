local env = require("ltx.display.env")
local metrics = require("ltx.display.metrics")
local protocol = require("ltx.display.protocol")

local uv = vim.uv or vim.loop

local M = {}

local ns = vim.api.nvim_create_namespace("ltx.image")
M.ns = ns

local HAS_CONCEAL_LINES = vim.fn.has("nvim-0.11.4") == 1
local INLINE_PRIORITY = 1000

---@class LtxPlacement
---@field id integer
---@field img_id integer
---@field img_key string
---@field buf integer
---@field cols integer
---@field rows integer
---@field hl string
---@field mode "buffer"|"inline"
---@field eids integer[]
---@field hidden boolean
---@field closed boolean
---@field opts table
---@field grid string[]
---@field _placeholders boolean
---@field _concealed boolean
---@field close fun(self: LtxPlacement)
---@field hide fun(self: LtxPlacement)
---@field show fun(self: LtxPlacement)
---@field reposition fun(self: LtxPlacement, new_opts: table)
---@field sync_conceal fun(self: LtxPlacement)

local next_pid = 0
local buf_placements = {} ---@type table<integer, table<integer, LtxPlacement>>

---@param buf integer
---@return boolean
local function buf_can_conceal(buf)
  local wins = vim.fn.win_findbuf(buf)
  if #wins == 0 then
    return false
  end
  for _, win in ipairs(wins) do
    if vim.api.nvim_win_is_valid(win) and (vim.wo[win].conceallevel or 0) < 2 then
      return false
    end
  end
  return true
end

---@param p LtxPlacement
local function clear_extmarks(p)
  if not vim.api.nvim_buf_is_valid(p.buf) then
    p.eids = {}
    return
  end
  for _, eid in ipairs(p.eids) do
    pcall(vim.api.nvim_buf_del_extmark, p.buf, ns, eid)
  end
  p.eids = {}
end

---@param grid string[]
---@param from_idx integer
---@param indent string
---@param hl string
---@return table[]
local function make_virt_rows(grid, from_idx, indent, hl)
  local rows = {} ---@type table[]
  for r = from_idx, #grid do
    if indent ~= "" then
      rows[#rows + 1] = { { indent }, { grid[r], hl } }
    else
      rows[#rows + 1] = { { grid[r], hl } }
    end
  end
  return rows
end

---@param p LtxPlacement
local function render_buffer_extmarks(p)
  local lines = {} ---@type string[]
  for _ = 1, #p.grid do
    lines[#lines + 1] = ""
  end
  local was_mod = vim.bo[p.buf].modifiable
  vim.bo[p.buf].modifiable = true
  vim.api.nvim_buf_set_lines(p.buf, 0, -1, false, lines)
  vim.bo[p.buf].modifiable = was_mod
  for r, row_text in ipairs(p.grid) do
    p.eids[#p.eids + 1] = vim.api.nvim_buf_set_extmark(p.buf, ns, r - 1, 0, {
      virt_text = { { row_text, p.hl } },
      virt_text_pos = "overlay",
      undo_restore = false,
      strict = false,
    })
  end
end

---@param p LtxPlacement
---@param start_row integer
---@param start_col integer
---@param end_row integer
---@param end_col integer
local function render_inline_single(p, start_row, start_col, end_row, end_col)
  p.eids[#p.eids + 1] = vim.api.nvim_buf_set_extmark(p.buf, ns, start_row - 1, start_col, {
    end_row = end_row - 1,
    end_col = end_col,
    conceal = "",
    virt_text = { { p.grid[1], p.hl } },
    virt_text_pos = "inline",
    virt_text_hide = false,
    hl_mode = "replace",
    priority = INLINE_PRIORITY,
    undo_restore = false,
    strict = false,
  })
end

---@param p LtxPlacement
---@param start_row integer
---@param start_col integer
---@param end_row integer
---@param end_col integer
---@param indent string
local function render_standalone_conceal(p, start_row, start_col, end_row, end_col, indent)
  local first_line = vim.api.nvim_buf_get_lines(p.buf, start_row - 1, start_row, false)[1] or ""
  local first_end = (start_row == end_row) and math.min(#first_line, end_col) or #first_line
  local tail_virt = #p.grid > 1 and make_virt_rows(p.grid, 2, indent, p.hl) or nil
  p.eids[#p.eids + 1] = vim.api.nvim_buf_set_extmark(p.buf, ns, start_row - 1, start_col, {
    end_row = start_row - 1,
    end_col = first_end,
    conceal = "",
    virt_text = { { p.grid[1], p.hl } },
    virt_text_pos = "inline",
    virt_text_hide = false,
    hl_mode = "replace",
    virt_lines = tail_virt,
    priority = INLINE_PRIORITY,
    undo_restore = false,
    strict = false,
  })
  if end_row > start_row then
    p.eids[#p.eids + 1] = vim.api.nvim_buf_set_extmark(p.buf, ns, start_row, 0, {
      end_row = end_row - 1,
      conceal_lines = "",
      priority = INLINE_PRIORITY,
      undo_restore = false,
      strict = false,
    })
  end
end

---@param p LtxPlacement
local function render_extmarks(p)
  if p.closed or not vim.api.nvim_buf_is_valid(p.buf) then
    return
  end
  clear_extmarks(p)
  if p.hidden then
    return
  end
  if p.mode == "buffer" then
    render_buffer_extmarks(p)
    return
  end

  local line_count = vim.api.nvim_buf_line_count(p.buf)
  local end_row = math.max(1, math.min(line_count, p.opts.end_row or 1))
  local start_row = math.max(1, math.min(end_row, p.opts.start_row or end_row))
  local start_col = math.max(0, p.opts.start_col or 0)
  local end_col = math.max(0, p.opts.end_col or 0)
  local can_conceal = (p.opts.conceal == true) and buf_can_conceal(p.buf)
  local indent = (p.opts.indent and p.opts.indent > 0) and string.rep(" ", p.opts.indent) or ""
  p._concealed = false

  if p.rows == 1 and start_row == end_row and p.opts.inline_single and can_conceal then
    p._concealed = true
    render_inline_single(p, start_row, start_col, end_row, end_col)
    return
  end
  if p.opts.standalone and can_conceal and (start_row == end_row or HAS_CONCEAL_LINES) then
    p._concealed = true
    render_standalone_conceal(p, start_row, start_col, end_row, end_col, indent)
    return
  end

  -- Non-concealed fallback: render below in virtual lines so source text is never chopped
  p.eids[#p.eids + 1] = vim.api.nvim_buf_set_extmark(p.buf, ns, end_row - 1, 0, {
    virt_lines = make_virt_rows(p.grid, 1, indent, p.hl),
    virt_text_hide = false,
    priority = INLINE_PRIORITY,
    undo_restore = false,
    strict = false,
  })
end

---@param p LtxPlacement
local function render_direct(p)
  if p.closed or not env.has_ui() or not vim.api.nvim_buf_is_valid(p.buf) then
    return
  end
  for _, win in ipairs(vim.fn.win_findbuf(p.buf)) do
    if vim.api.nvim_win_is_valid(win) then
      local pos = vim.api.nvim_win_get_position(win)
      local wcfg = vim.api.nvim_win_get_config(win)
      local border = (wcfg.border and wcfg.border ~= "none") and 1 or 0
      local row = pos[1] + 1 + border
      local col = pos[2] + 1 + border
      protocol.write_raw(("\27[s\27[%d;%dH"):format(row, col))
      protocol.kitty_cmd({ a = "p", i = p.img_id, p = p.id, C = 1, c = p.cols, r = p.rows, q = 2 })
      protocol.write_raw("\27[u")
    end
  end
end

local Placement = {}
Placement.__index = Placement

function Placement:close()
  if self.closed then
    return
  end
  self.closed = true
  clear_extmarks(self)
  protocol.release_placement(self.img_key, self.img_id, self.id, self._placeholders)
  local map = buf_placements[self.buf]
  if map then
    map[self.id] = nil
    if not next(map) then
      buf_placements[self.buf] = nil
    end
  end
end

function Placement:hide()
  if self.closed or self.hidden then
    return
  end
  self.hidden = true
  clear_extmarks(self)
end

function Placement:show()
  if self.closed or not self.hidden then
    return
  end
  self.hidden = false
  if env.get().placeholders then
    render_extmarks(self)
  end
end

function Placement:reposition(new_opts)
  if self.closed then
    return
  end
  self.opts = vim.tbl_extend("force", self.opts, new_opts or {})
  if not self.hidden and env.get().placeholders then
    render_extmarks(self)
  end
end

function Placement:sync_conceal()
  if self.closed or self.hidden or self.mode ~= "inline" or not env.get().placeholders then
    return
  end
  local can_conceal = (self.opts.conceal == true) and buf_can_conceal(self.buf)
  local want_conceal = can_conceal
    and (
      (self.rows == 1 and self.opts.start_row == self.opts.end_row and self.opts.inline_single == true)
      or (self.opts.standalone == true and (self.opts.start_row == self.opts.end_row or HAS_CONCEAL_LINES))
    )
  if want_conceal ~= self._concealed then
    render_extmarks(self)
  end
end

---@param buf integer
---@param path string
---@param opts? table
---@return LtxPlacement?, string?
function M.place(buf, path, opts)
  opts = opts or {}
  local e = env.get()
  if not e.supported then
    return nil, "terminal does not support Kitty graphics protocol"
  end
  local mode = opts.mode or "buffer"
  if mode == "inline" and not e.placeholders then
    return nil, "terminal does not support Kitty Unicode placeholders"
  end
  if not vim.api.nvim_buf_is_valid(buf) then
    return nil, "invalid buffer"
  end

  local st = uv.fs_stat(path)
  if not st or st.type ~= "file" then
    return nil, "file not found: " .. path
  end
  local px_w, px_h = opts.px_w, opts.px_h
  if not px_w or not px_h then
    local derr
    px_w, px_h, derr = metrics.png_dim(path)
    if not px_w or not px_h then
      return nil, derr
    end
  end

  local cols, rows
  if opts.cols and opts.rows then
    cols = math.max(1, math.min(protocol.MAX_GRID, opts.cols))
    rows = math.max(1, math.min(protocol.MAX_GRID, opts.rows))
  else
    local max_cols = opts.max_cols or math.max(10, vim.o.columns - 4)
    local max_rows = opts.max_rows or math.max(4, vim.o.lines - 4)
    cols, rows = metrics.fit_cells(px_w, px_h, max_cols, max_rows, opts.pixel_scale or 1.0, opts.fit_inline_row == true)
  end

  local img, err = protocol.transmit(path, st, px_w, px_h, e.placeholders and cols or nil, e.placeholders and rows or nil)
  if not img then
    return nil, err
  end

  next_pid = (next_pid % 65535) + 1
  local pid = next_pid
  local hl = "LtxImage" .. img.id
  local grid = {} ---@type string[]
  if e.placeholders then
    if not next(img.placements) then
      protocol.set_image_hl(img.id)
    end
    grid = protocol.build_grid(cols, rows)
  end
  img.placements[pid] = true

  local p = setmetatable({
    id = pid,
    img_id = img.id,
    img_key = img.key,
    buf = buf,
    cols = cols,
    rows = rows,
    hl = hl,
    mode = mode,
    eids = {},
    hidden = opts.hidden == true,
    closed = false,
    opts = opts,
    grid = grid,
    _placeholders = e.placeholders,
    _concealed = false,
  }, Placement)

  buf_placements[buf] = buf_placements[buf] or {}
  buf_placements[buf][pid] = p

  if e.placeholders then
    render_extmarks(p)
  else
    vim.schedule(function()
      render_direct(p)
    end)
  end
  return p, nil
end

---@param buf integer
function M.clear_buffer(buf)
  local map = buf_placements[buf]
  if not map then
    return
  end
  for _, p in ipairs(vim.tbl_values(map)) do
    p:close()
  end
  buf_placements[buf] = nil
end

function M.clear_all()
  for _, buf in ipairs(vim.tbl_keys(buf_placements)) do
    M.clear_buffer(buf)
  end
  protocol.clear_all_images()
end

return M
