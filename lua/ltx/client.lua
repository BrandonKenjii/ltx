local cache = require("ltx.client.cache")
local process = require("ltx.client.process")
local tools = require("ltx.client.tools")

local M = {}

local augroup_created = false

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
    callback = function()
      cache.clear()
    end,
  })
end

process.configure({
  on_stop = cache.clear,
  ensure_autocmds = ensure_cleanup_autocmd,
})

M.clear_cache = cache.clear
M.pid = process.pid
M.stop = process.stop
M.restart = process.restart
M.status = process.status

function M.call_tool(tool, arguments, meta, cb)
  ensure_cleanup_autocmd()
  return tools.call_tool(tool, arguments, meta, cb)
end

function M.render_latex(latex, opts, cb)
  ensure_cleanup_autocmd()
  return tools.render_latex(latex, opts, cb)
end

function M.render_tikz(code, opts, cb)
  ensure_cleanup_autocmd()
  return tools.render_tikz(code, opts, cb)
end

return M
