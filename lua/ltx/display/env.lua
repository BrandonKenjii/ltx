local M = {}

---@class LtxTermEnv
---@field name string
---@field supported boolean
---@field placeholders boolean
---@field tmux boolean
---@field remote boolean

local cached_env = nil ---@type LtxTermEnv?
local tmux_configured = false

---@return boolean
function M.has_ui()
  return #vim.api.nvim_list_uis() > 0 and vim.api.nvim_ui_send ~= nil
end

---@return LtxTermEnv
function M.get()
  if cached_env then
    return cached_env
  end

  local override = (vim.env.LTX_GRAPHICS or vim.env.AGY_CLI_GRAPHICS or ""):lower()
  local term = (vim.env.TERM or ""):lower()
  local term_program = (vim.env.TERM_PROGRAM or ""):lower()
  local in_tmux = (vim.env.TMUX ~= nil and vim.env.TMUX ~= "")
  local in_zellij = (vim.env.ZELLIJ ~= nil and vim.env.ZELLIJ ~= "") or term:find("zellij", 1, true) ~= nil
  local remote = (vim.env.SSH_CLIENT ~= nil and vim.env.SSH_CLIENT ~= "")
    or (vim.env.SSH_CONNECTION ~= nil and vim.env.SSH_CONNECTION ~= "")

  local name = term_program ~= "" and term_program or (term ~= "" and term or "unknown")
  local supported = false
  local placeholders = false

  if override == "off" or override == "none" or override == "false" or override == "0" then
    supported = false
    placeholders = false
  elseif override == "kitty" or override == "ghostty" then
    name = override
    supported = true
    placeholders = true
  elseif override == "wezterm" then
    name = "wezterm"
    supported = true
    placeholders = false
  elseif not in_zellij then
    if (vim.env.KITTY_WINDOW_ID and vim.env.KITTY_WINDOW_ID ~= "") or term:find("kitty", 1, true) then
      name, supported, placeholders = "kitty", true, true
    elseif (vim.env.GHOSTTY_RESOURCES_DIR and vim.env.GHOSTTY_RESOURCES_DIR ~= "") or term:find("ghostty", 1, true) or term_program == "ghostty" then
      name, supported, placeholders = "ghostty", true, true
    elseif (vim.env.WEZTERM_EXECUTABLE and vim.env.WEZTERM_EXECUTABLE ~= "") or term_program == "wezterm" then
      name, supported, placeholders = "wezterm", true, false
    elseif vim.env.KONSOLE_VERSION and vim.env.KONSOLE_VERSION ~= "" then
      name, supported, placeholders = "konsole", true, false
    end
  end

  if in_tmux and supported and not tmux_configured then
    tmux_configured = true
    pcall(vim.fn.system, { "tmux", "set", "-p", "allow-passthrough", "all" })
  end

  cached_env = {
    name = in_tmux and (name .. " (tmux)") or name,
    supported = supported and vim.o.termguicolors,
    placeholders = placeholders and vim.o.termguicolors,
    tmux = in_tmux,
    remote = remote,
  }
  return cached_env
end

function M.reset()
  cached_env = nil
end

return M
