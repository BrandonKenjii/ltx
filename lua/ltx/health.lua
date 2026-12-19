local config = require("ltx.config")
local display = require("ltx.display")
local ui = require("ltx.ui")

local M = {}

function M.check()
  local health = vim.health
  health.start("ltx.nvim")

  if vim.fn.has("nvim-0.10") == 1 then
    health.ok("Neovim >= 0.10")
  else
    health.error("Neovim >= 0.10 is required")
  end

  if vim.o.termguicolors then
    health.ok("termguicolors is enabled")
  else
    health.error("termguicolors must be enabled for Kitty Unicode placeholder image IDs")
  end

  if vim.api.nvim_ui_send then
    health.ok("vim.api.nvim_ui_send is available")
  else
    health.error("vim.api.nvim_ui_send is unavailable in this Neovim build")
  end

  local env = display.env()
  if env.supported then
    health.ok(("Terminal graphics detected: %s"):format(env.name))
    if env.placeholders then
      health.ok("Kitty Unicode placeholders supported (inline & floating rendering)")
    else
      health.warn("Kitty Unicode placeholders not supported; only direct preview rendering will be used")
    end
  else
    health.warn(("Terminal %q was not detected as Kitty-graphics-capable (set LTX_GRAPHICS=kitty to force)"):format(env.name))
  end

  local sz = display.term_size()
  if sz.detected then
    health.ok(("Cell size: %.1fx%.1f px (%dx%d grid)"):format(sz.cell_width, sz.cell_height, sz.cols, sz.rows))
  else
    health.info(("Cell size using fallback: %.1fx%.1f px (ioctl unavailable or headless)"):format(sz.cell_width, sz.cell_height))
  end

  local cfg = config.get()
  local bin = cfg.cmd and cfg.cmd[1]
  if not bin or vim.fn.executable(bin) ~= 1 then
    health.error(("ltx executable not found: %s"):format(tostring(bin)))
  else
    local resolved = vim.fn.resolve(vim.fn.exepath(bin))
    health.ok(("Found ltx executable: %s"):format(resolved))
    local out = vim.fn.system({ bin, "--help" })
    if vim.v.shell_error == 0 and out:find("--mcp", 1, true) then
      health.ok("ltx supports --mcp")
    else
      health.error("ltx does not appear to support --mcp (run ./install.sh or set `cmd` to the updated ltx binary)")
    end
    local finfo = vim.fn.system({ bin, "--font-info" })
    if vim.v.shell_error == 0 and finfo:find("terminal_font=", 1, true) then
      health.info("Optical font profile:\n" .. vim.trim(finfo))
    end
  end

  local dir = cfg.render_dir
  if vim.fn.isdirectory(dir) == 1 then
    local entries = ui.list_history(dir)
    health.ok(("Render directory exists: %s (%d PNG(s))"):format(dir, #entries))
    if vim.fn.filereadable(dir .. "/latest.json") == 1 then
      health.ok("latest.json metadata is present")
    else
      health.info("latest.json not yet written (restart any running ltx --mcp server after updating ltx)")
    end
  else
    health.info(("Render directory not created yet: %s (will be created on first render or :LtxWatch)"):format(dir))
  end

  if _G.Snacks and _G.Snacks.image and _G.Snacks.image.config and _G.Snacks.image.config.enabled then
    if _G.Snacks.image.config.math and _G.Snacks.image.config.math.enabled then
      health.info("snacks.image math is enabled; keep ltx inline.auto = false or disable snacks.image.math to avoid duplicates")
    else
      health.ok("snacks.image enabled with math disabled (clean coexistence with ltx inline mode)")
    end
  end
end

return M
