local client = require("ltx.client")
local config = require("ltx.config")
local display = require("ltx.display")
local scan = require("ltx.scan")

local uv = vim.uv or vim.loop

local M = {}

---@class LtxInlineItem
---@field key string
---@field span LtxSpan
---@field placement? LtxPlacement
---@field pending boolean

---@class LtxInlineState
---@field buf integer
---@field group integer
---@field timer? uv.uv_timer_t
---@field items table<string, LtxInlineItem>

local states = {} ---@type table<integer, LtxInlineState>
local snacks_warned = false

local function close_timer(t)
  if t and not t:is_closing() then
    pcall(function()
      t:stop()
      t:close()
    end)
  end
end

---@param span LtxSpan
---@param sz LtxTermSize
---@return string
local function span_key(span, sz)
  return ("%d:%d:%d:%d:%s:%s:%.1fx%.1f:%s"):format(
    span.start_row,
    span.start_col,
    span.end_row,
    span.end_col,
    span.kind,
    span.display and "d" or "i",
    sz.cell_width,
    sz.cell_height,
    span.text
  )
end

---@param buf integer
---@return integer from_row, integer to_row
local function visible_bounds(buf)
  local wins = vim.fn.win_findbuf(buf)
  if #wins == 0 then
    return 1, 0
  end
  local total = vim.api.nvim_buf_line_count(buf)
  local min_r = total
  local max_r = 1
  for _, win in ipairs(wins) do
    local info = vim.fn.getwininfo(win)[1]
    if info then
      min_r = math.min(min_r, math.max(1, info.topline - 5))
      max_r = math.max(max_r, math.min(total, info.botline + 5))
    end
  end
  return min_r, max_r
end

---@param buf integer
local function update_conceal(buf)
  local st = states[buf]
  if not st or not vim.api.nvim_buf_is_valid(buf) then
    return
  end
  local cfg = config.get()
  local is_current = (vim.api.nvim_get_current_buf() == buf)
  local cur_from, cur_to = -1, -1
  if is_current and cfg.inline.conceal then
    local mode = vim.fn.mode()
    if mode:find("^[vV\22]") then
      local a, b = vim.fn.line("v"), vim.fn.line(".")
      cur_from, cur_to = math.min(a, b), math.max(a, b)
    else
      local r = vim.fn.line(".")
      cur_from, cur_to = r, r
    end
  end

  for _, item in pairs(st.items) do
    if item.placement and not item.placement.closed then
      local overlaps = is_current
        and cfg.inline.conceal
        and cur_from <= item.span.end_row
        and cur_to >= item.span.start_row
      if overlaps then
        item.placement:hide()
      else
        item.placement:show()
      end
    end
  end
end

---@param buf integer
function M.refresh(buf)
  local st = states[buf]
  if not st or not vim.api.nvim_buf_is_valid(buf) then
    return
  end
  local from_r, to_r = visible_bounds(buf)
  if to_r < from_r then
    return
  end

  local cfg = config.get()
  local total = vim.api.nvim_buf_line_count(buf)
  local scan_start = 1
  local scan_end = math.min(total, to_r + 100)
  if total > 5000 then
    scan_start = math.max(1, from_r - 200)
  end
  local lines = vim.api.nvim_buf_get_lines(buf, scan_start - 1, scan_end, false)
  local spans = scan.find_spans(lines, {
    line_offset = scan_start - 1,
    filetype = vim.bo[buf].filetype,
    from_row = from_r,
    to_row = to_r,
  })

  local sz = display.term_size()
  local wanted = {} ---@type table<string, LtxSpan>
  for _, span in ipairs(spans) do
    if span.kind == "latex" or span.kind == "tikz" then
      wanted[span_key(span, sz)] = span
    end
  end

  -- Drop placements no longer visible or whose text/position changed
  for key, item in pairs(st.items) do
    if not wanted[key] then
      if item.placement then
        item.placement:close()
      end
      st.items[key] = nil
    end
  end

  local max_cols = cfg.inline.max_width or 80
  local max_rows = cfg.inline.max_height or 24
  local tick = vim.api.nvim_buf_get_changedtick(buf)

  for key, span in pairs(wanted) do
    if not st.items[key] then
      local item = { key = key, span = span, placement = nil, pending = true }
      st.items[key] = item

      local function on_done(err, res)
        local cur = states[buf]
        if not cur or cur.items[key] ~= item or not vim.api.nvim_buf_is_valid(buf) then
          return
        end
        item.pending = false
        if err or not res or not res.path then
          cur.items[key] = nil
          return
        end
        if vim.api.nvim_buf_get_changedtick(buf) ~= tick then
          return
        end
        local first_line = vim.api.nvim_buf_get_lines(buf, span.start_row - 1, span.start_row, false)[1] or ""
        local indent = #(first_line:match("^(%s*)") or "")
        local p = display.place(buf, res.path, {
          mode = "inline",
          start_row = span.start_row,
          start_col = span.start_col,
          end_row = span.end_row,
          end_col = span.end_col,
          max_cols = max_cols,
          max_rows = max_rows,
          indent = indent,
          conceal = cfg.inline.conceal,
          inline_single = false,
          pixel_scale = 1.0,
        })
        item.placement = p
        update_conceal(buf)
      end

      if span.kind == "tikz" then
        local dpi = cfg.tikz_dpi or display.auto_dpi("tikz", true)
        client.render_tikz(span.text, { card = cfg.inline.card, dpi = dpi, title = span.title or "TikZ" }, on_done)
      else
        local dpi = cfg.dpi or display.auto_dpi("latex", span.display)
        client.render_latex(
          span.text,
          { display = span.display, card = cfg.inline.card, dpi = dpi, title = span.title or "LaTeX" },
          on_done
        )
      end
    end
  end

  update_conceal(buf)
end

---@param buf integer
local function schedule_refresh(buf)
  local st = states[buf]
  if not st then
    return
  end
  close_timer(st.timer)
  local t = uv.new_timer()
  st.timer = t
  local delay = config.get().inline.debounce_ms or 200
  if t then
    t:start(delay, 0, function()
      close_timer(t)
      if st.timer == t then
        st.timer = nil
      end
      vim.schedule(function()
        M.refresh(buf)
      end)
    end)
  end
end

---@param buf? integer
---@return boolean
function M.enable(buf)
  buf = (not buf or buf == 0) and vim.api.nvim_get_current_buf() or buf
  if not vim.api.nvim_buf_is_valid(buf) then
    return false
  end
  if states[buf] then
    M.refresh(buf)
    return true
  end

  local e = display.env()
  if not e.placeholders then
    vim.notify(
      ("ltx.nvim: inline mode requires Kitty Unicode placeholders (detected: %s)"):format(e.name),
      vim.log.levels.WARN
    )
    return false
  end

  if
    not snacks_warned
    and vim.b[buf].snacks_image_attached
    and _G.Snacks
    and _G.Snacks.image
    and _G.Snacks.image.config
    and _G.Snacks.image.config.math
    and _G.Snacks.image.config.math.enabled
  then
    snacks_warned = true
    vim.notify(
      "ltx.nvim: snacks.image math is also active here; set `image.math.enabled = false` in snacks.nvim to avoid duplicates",
      vim.log.levels.INFO
    )
  end

  local group = vim.api.nvim_create_augroup("ltx.inline." .. buf, { clear = true })
  states[buf] = {
    buf = buf,
    group = group,
    timer = nil,
    items = {},
  }

  vim.api.nvim_create_autocmd({ "TextChanged", "TextChangedI", "BufWritePost", "WinScrolled", "BufWinEnter", "VimResized" }, {
    group = group,
    buffer = buf,
    callback = function()
      schedule_refresh(buf)
    end,
  })
  vim.api.nvim_create_autocmd({ "CursorMoved", "CursorMovedI", "ModeChanged", "BufEnter" }, {
    group = group,
    buffer = buf,
    callback = function()
      update_conceal(buf)
    end,
  })
  vim.api.nvim_create_autocmd({ "BufWipeout", "BufDelete" }, {
    group = group,
    buffer = buf,
    once = true,
    callback = function()
      M.disable(buf)
    end,
  })

  M.refresh(buf)
  return true
end

---@param buf? integer
function M.disable(buf)
  buf = (not buf or buf == 0) and vim.api.nvim_get_current_buf() or buf
  local st = states[buf]
  if not st then
    display.clear_buffer(buf)
    return
  end
  close_timer(st.timer)
  pcall(vim.api.nvim_del_augroup_by_id, st.group)
  for _, item in pairs(st.items) do
    if item.placement then
      item.placement:close()
    end
  end
  states[buf] = nil
  display.clear_buffer(buf)
end

---@param buf? integer
---@return boolean enabled
function M.toggle(buf)
  buf = (not buf or buf == 0) and vim.api.nvim_get_current_buf() or buf
  if states[buf] then
    M.disable(buf)
    return false
  end
  return M.enable(buf)
end

function M.clear_all()
  for _, buf in ipairs(vim.tbl_keys(states)) do
    M.disable(buf)
  end
  display.clear_all()
end

---@param buf? integer
---@return boolean
function M.is_enabled(buf)
  buf = (not buf or buf == 0) and vim.api.nvim_get_current_buf() or buf
  return states[buf] ~= nil
end

return M
