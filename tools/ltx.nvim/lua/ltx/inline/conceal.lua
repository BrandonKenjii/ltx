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
end

---@param buf integer
---@return integer cur_from, integer cur_to, boolean is_current
function M.cursor_range(buf)
  if vim.api.nvim_get_current_buf() ~= buf then
    return -1, -1, false
  end
  if vim.fn.mode():find("^[vV\22]") then
    local a, b = vim.fn.line("v"), vim.fn.line(".")
    return math.min(a, b), math.max(a, b), true
  end
  local r = vim.fn.line(".")
  return r, r, true
end

---@param buf integer
---@param span LtxSpan
---@param cfg LtxConfig
---@return boolean
function M.overlaps_cursor(buf, span, cfg)
  if not cfg.inline.conceal then
    return false
  end
  local cur_from, cur_to, is_current = M.cursor_range(buf)
  return is_current and cur_from <= span.end_row and cur_to >= span.start_row
end

---@param buf integer
function M.update(buf)
  local st = state.states[buf]
  if not st or not vim.api.nvim_buf_is_valid(buf) then
    return
  end
  local cur_from, cur_to, is_current = M.cursor_range(buf)
  local active = is_current and config.get().inline.conceal
  for _, item in pairs(st.items) do
    if item.placement and not item.placement.closed then
      if active and cur_from <= item.span.end_row and cur_to >= item.span.start_row then
        item.placement:hide()
      else
        item.placement:show()
      end
    end
  end
end

return M
