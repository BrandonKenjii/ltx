local M = {}

---@param t? uv.uv_timer_t
function M.close_timer(t)
  if t and not t:is_closing() then
    pcall(function()
      t:stop()
      t:close()
    end)
  end
end

---@param buf? integer
---@return integer
function M.resolve_buf(buf)
  if not buf or buf == 0 then
    return vim.api.nvim_get_current_buf()
  end
  return buf
end

return M
