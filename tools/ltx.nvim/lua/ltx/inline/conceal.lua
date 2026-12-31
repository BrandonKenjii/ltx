local config = require("ltx.config")
local state = require("ltx.inline.state")

local M = {}

---@param st LtxInlineState
---@param buf integer
function M.apply_level(st, buf)
  if not config.get().inline.conceal or not vim.api.nvim_buf_is_valid(buf) then
    return
  end
  for _, win in ipairs(vim.fn.win_findbuf(buf)) do
    if vim.api.nvim_win_is_valid(win) then
      local cur = vim.wo[win].conceallevel or 0
      if cur < 2 then
        if st.saved_conceal[win] == nil then
          st.saved_conceal[win] = cur
        end
        pcall(function()
          vim.wo[win].conceallevel = 2
        end)
      end
      local cur_cc = vim.wo[win].concealcursor or ""
      if cur_cc == "" then
        if st.saved_concealcursor[win] == nil then
          st.saved_concealcursor[win] = cur_cc
        end
        pcall(function()
          vim.wo[win].concealcursor = "n"
        end)
      end
    end
  end
end

---@param st LtxInlineState
---@param only_detached_buf? integer
function M.restore_level(st, only_detached_buf)
  for win, prev in pairs(st.saved_conceal) do
    if not vim.api.nvim_win_is_valid(win) then
      st.saved_conceal[win] = nil
    elseif not only_detached_buf or vim.api.nvim_win_get_buf(win) ~= only_detached_buf then
      if vim.wo[win].conceallevel == 2 then
        pcall(function()
          vim.wo[win].conceallevel = prev
        end)
      end
      st.saved_conceal[win] = nil
    end
  end
  for win, prev in pairs(st.saved_concealcursor) do
    if not vim.api.nvim_win_is_valid(win) then
      st.saved_concealcursor[win] = nil
    elseif not only_detached_buf or vim.api.nvim_win_get_buf(win) ~= only_detached_buf then
      if vim.wo[win].concealcursor == "n" then
        pcall(function()
          vim.wo[win].concealcursor = prev
        end)
      end
      st.saved_concealcursor[win] = nil
    end
  end
end

---@param buf integer
---@return integer cur_from, integer cur_to, integer cur_col, boolean is_visual, boolean is_current
function M.cursor_range(buf)
  if vim.api.nvim_get_current_buf() ~= buf then
    return -1, -1, -1, false, false
  end
  local mode = vim.fn.mode()
  if mode:find("^[vV\22sS\19]") then
    local a, b = vim.fn.line("v"), vim.fn.line(".")
    return math.min(a, b), math.max(a, b), -1, true, true
  end
  local r = vim.fn.line(".")
  -- 0-indexed byte column (in insert mode cursor can sit right after span end)
  local c = vim.fn.col(".") - 1
  return r, r, c, false, true
end

---@param span LtxSpan
---@param cur_from integer
---@param cur_to integer
---@param cur_col integer
---@param is_visual boolean
---@return boolean
local function span_overlaps(span, cur_from, cur_to, cur_col, is_visual)
  if cur_from > span.end_row or cur_to < span.start_row then
    return false
  end
  if is_visual or cur_col < 0 then
    return true
  end
  -- Span-level conceal for single-line inline math: only reveal the span the cursor is inside
  -- (or immediately touching at the edges), keeping sibling equations on the same line rendered.
  if span.start_row == span.end_row and not span.display then
    return cur_col >= span.start_col and cur_col <= span.end_col
  end
  return true
end

---@param buf integer
---@param span LtxSpan
---@param cfg LtxConfig
---@return boolean
function M.overlaps_cursor(buf, span, cfg)
  if not cfg.inline.conceal then
    return false
  end
  local cur_from, cur_to, cur_col, is_visual, is_current = M.cursor_range(buf)
  return is_current and span_overlaps(span, cur_from, cur_to, cur_col, is_visual)
end

---@param buf integer
function M.update(buf)
  local st = state.states[buf]
  if not st or not vim.api.nvim_buf_is_valid(buf) then
    return
  end
  local cur_from, cur_to, cur_col, is_visual, is_current = M.cursor_range(buf)
  local active = is_current and config.get().inline.conceal
  for _, item in pairs(st.items) do
    if item.placement and not item.placement.closed then
      if active and span_overlaps(item.span, cur_from, cur_to, cur_col, is_visual) then
        item.placement:hide()
      else
        item.placement:show()
      end
    end
  end
end

return M
