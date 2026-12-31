local uv = vim.uv or vim.loop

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

---@param holder { timer?: uv.uv_timer_t }
---@param delay_ms integer
---@param fn fun()
function M.debounce(holder, delay_ms, fn)
  M.close_timer(holder.timer)
  local t = uv.new_timer()
  holder.timer = t
  if t then
    t:start(delay_ms, 0, function()
      M.close_timer(t)
      if holder.timer == t then
        holder.timer = nil
      end
      vim.schedule(fn)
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

---@return boolean
function M.snacks_math_enabled()
  local img = _G.Snacks and _G.Snacks.image
  local cfg = img and img.config
  return cfg ~= nil and cfg.enabled ~= false and cfg.math ~= nil and cfg.math.enabled == true
end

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

return M
