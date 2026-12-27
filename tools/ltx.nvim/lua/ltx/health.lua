local config = require("ltx.config")
local display = require("ltx.display")
local process = require("ltx.client.process")

local M = {}

---@param health table
---@param label string
---@param cmd string[]?
---@param check_font_info boolean
local function check_worker_tool(health, label, cmd, check_font_info)
  local bin = cmd and cmd[1]
  if not bin or vim.fn.executable(bin) ~= 1 then
    health.error(("%s executable not found: %s"):format(label, tostring(bin)))
    return
  end
  local resolved = vim.fn.resolve(vim.fn.exepath(bin))
  health.ok(("Found %s executable: %s"):format(label, resolved))
  local out = vim.fn.system({ bin, "--help" })
  if vim.v.shell_error == 0 and out:find("--worker", 1, true) then
    health.ok(("%s supports --worker"):format(label))
  else
    health.error(("%s does not appear to support --worker (run ./install.sh or update your config)"):format(label))
  end
  if check_font_info then
    local finfo = vim.fn.system({ bin, "--font-info" })
    if vim.v.shell_error == 0 and finfo:find("terminal_font=", 1, true) then
      health.info("Optical font profile:\n" .. vim.trim(finfo))
    end
  end
end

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
  if type(cfg.cmd) == "table" and #cfg.cmd > 0 then
    check_worker_tool(health, "ltx (legacy cmd)", process.resolve_cmd("shared"), true)
  else
    check_worker_tool(health, "ltx-render", process.resolve_cmd("latex"), true)
    check_worker_tool(health, "tikz", process.resolve_cmd("tikz"), false)
    check_worker_tool(health, "typst (via ltx)", process.resolve_cmd("typst"), false)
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
