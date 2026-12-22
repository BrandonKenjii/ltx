local env = require("ltx.display.env")
local metrics = require("ltx.display.metrics")
local protocol = require("ltx.display.protocol")
local render = require("ltx.display.render")

local M = {}

M.ns = render.ns

local autocmds_setup = false

local function ensure_autocmds()
  if autocmds_setup then
    return
  end
  autocmds_setup = true
  local group = vim.api.nvim_create_augroup("ltx.display", { clear = true })
  vim.api.nvim_create_autocmd("VimResized", {
    group = group,
    callback = function()
      metrics.reset()
    end,
  })
  vim.api.nvim_create_autocmd("OptionSet", {
    group = group,
    pattern = "termguicolors",
    callback = function()
      env.reset()
    end,
  })
  vim.api.nvim_create_autocmd("ColorScheme", {
    group = group,
    callback = function()
      protocol.refresh_highlights()
    end,
  })
  vim.api.nvim_create_autocmd({ "BufWipeout", "BufDelete" }, {
    group = group,
    callback = function(ev)
      render.clear_buffer(ev.buf)
    end,
  })
  vim.api.nvim_create_autocmd("VimLeavePre", {
    group = group,
    callback = function()
      render.clear_all()
    end,
  })
end

function M.env()
  ensure_autocmds()
  return env.get()
end

function M.reset_env()
  env.reset()
  metrics.reset()
end

function M.term_size()
  ensure_autocmds()
  return metrics.term_size()
end

function M.place(buf, path, opts)
  ensure_autocmds()
  return render.place(buf, path, opts)
end

M.auto_dpi = metrics.auto_dpi
M.png_dim = metrics.png_dim
M.fit_cells = metrics.fit_cells
M.build_grid = protocol.build_grid
M.clear_buffer = render.clear_buffer
M.clear_all = render.clear_all

return M
