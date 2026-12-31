local cache = require("ltx.client.cache")
local process = require("ltx.client.process")
local tools = require("ltx.client.tools")

local M = {}

local augroup_created = false

local function clear_all_cache()
  cache.clear()
  tools.invalidate_inflight()
end

local function ensure_cleanup_autocmd()
  if augroup_created then
    return
  end
  augroup_created = true
  local group = vim.api.nvim_create_augroup("ltx.client", { clear = true })
  vim.api.nvim_create_autocmd("VimLeavePre", {
    group = group,
    callback = function()
      process.stop()
    end,
  })
  vim.api.nvim_create_autocmd("ColorScheme", {
    group = group,
    callback = clear_all_cache,
  })
end

process.configure({
  on_stop = clear_all_cache,
  ensure_autocmds = ensure_cleanup_autocmd,
})

M.clear_cache = clear_all_cache
M.stop = process.stop
M.restart = process.restart
M.status = process.status
M.render_latex = tools.render_latex
M.render_tikz = tools.render_tikz
M.render_typst = tools.render_typst

return M
