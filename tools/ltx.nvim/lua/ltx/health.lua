local config = require("ltx.config")
local display = require("ltx.display")
local process = require("ltx.client.process")
local util = require("ltx.util")

local M = {}

---@param cmd string[]
---@param extra_flag string
---@return string[]
local function build_probe_cmd(cmd, extra_flag)
  local probe = {} ---@type string[]
  for _, tok in ipairs(cmd) do
    if tok ~= "--worker" and tok ~= "--typst" then
      probe[#probe + 1] = tok
    end
  end
  probe[#probe + 1] = extra_flag
  return probe
end

---@param health table
---@param label string
---@param cmd string[]?
---@param opts? { check_font_info?: boolean, required_flags?: string[] }
local function check_worker_tool(health, label, cmd, opts)
  opts = opts or {}
  local bin = cmd and cmd[1]
  if not bin or vim.fn.executable(bin) ~= 1 then
    health.error(("%s executable not found: %s"):format(label, tostring(bin)))
    return
  end
  local resolved = vim.fn.resolve(vim.fn.exepath(bin))
  health.ok(("Found %s executable: %s"):format(label, resolved))
  local out = vim.fn.system(build_probe_cmd(cmd, "--help"))
  local flags = opts.required_flags or { "--worker" }
  local all_ok = vim.v.shell_error == 0
  for _, flag in ipairs(flags) do
    if not out:find(flag, 1, true) then
      all_ok = false
    end
  end
  if all_ok then
    health.ok(("%s supports %s"):format(label, table.concat(flags, " ")))
  else
    health.error(
      ("%s does not appear to support %s (run ./install.sh or update your config)"):format(
        label,
        table.concat(flags, " ")
      )
    )
  end
  if opts.check_font_info then
    local finfo = vim.fn.system(build_probe_cmd(cmd, "--font-info"))
    if vim.v.shell_error == 0 and finfo:find("terminal_font=", 1, true) then
      health.info("Optical font profile:\n" .. vim.trim(finfo))
    end
  end
end

---@param health table
---@param cfg LtxConfig
local function check_config_ranges(health, cfg)
  if type(cfg.scale) ~= "number" or cfg.scale < 0.2 or cfg.scale > 5.0 then
    health.warn(("config.scale (%s) should be between 0.2 and 5.0"):format(tostring(cfg.scale)))
  end
  if cfg.weight ~= nil and (type(cfg.weight) ~= "number" or cfg.weight < 0.7 or cfg.weight > 2.0) then
    health.warn(("config.weight (%s) should be between 0.7 and 2.0"):format(tostring(cfg.weight)))
  end
  for _, field in ipairs({ "dpi", "tikz_dpi", "typst_dpi" }) do
    local v = cfg[field]
    if v ~= nil and (type(v) ~= "number" or v < 72 or v > 600) then
      health.warn(("config.%s (%s) should be between 72 and 600"):format(field, tostring(v)))
    end
  end
  if type(cfg.timeout_ms) ~= "number" or cfg.timeout_ms < 1000 then
    health.warn(("config.timeout_ms (%s) is very low (< 1000ms)"):format(tostring(cfg.timeout_ms)))
  end
end

function M.check()
  local health = vim.health
  health.start("ltx.nvim")

  if vim.fn.has("nvim-0.11.4") == 1 then
    health.ok("Neovim >= 0.11.4 (conceal_lines supported for multi-line blocks)")
  elseif vim.fn.has("nvim-0.10") == 1 then
    health.ok("Neovim >= 0.10")
    health.info("Neovim < 0.11.4: multi-line display blocks render below source via virt_lines instead of conceal_lines")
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

  if env.tmux then
    local pt = vim.trim(vim.fn.system({ "tmux", "show", "-pv", "allow-passthrough" }))
    if vim.v.shell_error ~= 0 or pt == "" then
      pt = vim.trim(vim.fn.system({ "tmux", "show", "-gv", "allow-passthrough" }))
    end
    if pt == "on" or pt == "all" then
      health.ok(("tmux allow-passthrough is %s"):format(pt))
    else
      health.warn(("tmux allow-passthrough is %q (set `set -g allow-passthrough on` for Kitty graphics)"):format(pt))
    end
  end

  local sz = display.term_size()
  if sz.detected then
    health.ok(("Cell size: %.1fx%.1f px (%dx%d grid)"):format(sz.cell_width, sz.cell_height, sz.cols, sz.rows))
  else
    health.info(("Cell size using fallback: %.1fx%.1f px (ioctl unavailable or headless)"):format(sz.cell_width, sz.cell_height))
  end

  local cfg = config.get()
  check_config_ranges(health, cfg)

  if type(cfg.cmd) == "table" and #cfg.cmd > 0 then
    check_worker_tool(health, "ltx (legacy cmd)", process.resolve_cmd("shared"), { check_font_info = true })
  else
    check_worker_tool(health, "ltx-render", process.resolve_cmd("latex"), { check_font_info = true })
    check_worker_tool(health, "tikz", process.resolve_cmd("tikz"))
    check_worker_tool(health, "typst (via ltx)", process.resolve_cmd("typst"), { required_flags = { "--worker", "--typst" } })
  end

  if vim.fn.executable("typst") == 1 then
    health.ok(("Found typst executable: %s"):format(vim.fn.resolve(vim.fn.exepath("typst"))))
  else
    health.info("typst executable not found (optional; install typst for .typ and ```typst rendering)")
  end

  if _G.Snacks and _G.Snacks.image and _G.Snacks.image.config and _G.Snacks.image.config.enabled ~= false then
    if util.snacks_math_enabled() then
      health.info("snacks.image math is enabled; keep ltx inline.auto = false or disable snacks.image.math to avoid duplicates")
    else
      health.ok("snacks.image enabled with math disabled (clean coexistence with ltx inline mode)")
    end
  end
end

return M
