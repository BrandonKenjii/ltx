---@class LtxPreviewConfig
---@field max_width number Fraction of editor columns (<= 1) or absolute columns (> 1)
---@field max_height number Fraction of editor lines (<= 1) or absolute lines (> 1)
---@field pin boolean Keep preview float open when moving the cursor
---@field close_events string[] Autocmd events that dismiss an unpinned preview float

---@class LtxWatchConfig
---@field layout "split"|"float"
---@field position "right"|"below" Split placement when layout == "split"
---@field width number Fraction of editor columns (<= 1) or absolute columns (> 1)
---@field height number Fraction of editor lines (<= 1) or absolute lines (> 1)
---@field float_anchor "NE"|"SE"|"NW"|"SW"
---@field ignore_self boolean Ignore renders produced by this Neovim instance's MCP client
---@field auto_open boolean Watch in the background and open when a new render arrives
---@field debounce_ms number Debounce interval for fs_event notifications

---@class LtxInlineConfig
---@field auto boolean Automatically enable inline rendering on configured filetypes
---@field filetypes string[] Filetypes for automatic inline rendering
---@field card boolean Render inline spans on rounded cards (false = transparent)
---@field conceal boolean Hide an inline image while the cursor is on its source lines
---@field max_width number Maximum width in terminal cells
---@field max_height number Maximum height in terminal cells
---@field debounce_ms number Debounce interval for buffer edits and scrolling

---@class LtxSplitConfig
---@field position "right"|"below" Split placement for side-by-side rendered view
---@field width number Fraction of editor columns (<= 1) or absolute columns (> 1)
---@field height number Fraction of editor lines (<= 1) or absolute lines (> 1)
---@field sync_scroll boolean Keep source and rendered pane aligned on scroll/cursor movement
---@field card boolean Render spans on rounded cards (false = transparent)
---@field max_width number Maximum image width in terminal cells (clamped to split width)
---@field max_height number Maximum image height in terminal cells
---@field debounce_ms number Debounce interval for source buffer edits

---@class LtxConfig
---@field cmd string[] Command to launch the ltx MCP stdio server
---@field render_dir string Directory where ltx --mcp writes rendered PNGs and metadata
---@field timeout_ms number Per-request timeout in milliseconds
---@field scale number Display scale multiplier (also scales auto DPI)
---@field dpi number? Explicit DPI for render_latex (nil = optical/auto from cell height)
---@field tikz_dpi number? Explicit DPI for render_tikz (nil = auto from cell height)
---@field font string Math font preset ("auto", "cm", "mlmodern", "stix2", "newpx", "mathpazo", "newtx", "mathptmx", "euler", "sfmath", "sansmath")
---@field weight number? Explicit optical stroke-weight compensation (0.7–2.0; nil = auto from terminal font)
---@field optical boolean Enable optical font/size/weight matching and measured sub-cell baseline alignment
---@field card boolean Render preview floats on rounded theme-colored cards
---@field light boolean Use light foreground/background palette
---@field raw_colors boolean Preserve explicit black/white in TikZ on dark themes
---@field fg string? Optional foreground hex override (e.g. "#e3dcc8")
---@field bg string? Optional background hex override (e.g. "#1a1e1c")
---@field border string|table Floating window border style
---@field cell_size { width: number, height: number }? Fallback cell size in pixels
---@field preview LtxPreviewConfig
---@field watch LtxWatchConfig
---@field inline LtxInlineConfig
---@field split LtxSplitConfig

local M = {}

---@type LtxConfig
M.defaults = {
  cmd = { "ltx", "--mcp" },
  render_dir = vim.fn.expand("~/.cache/ltx/renders"),
  timeout_ms = 30000,
  scale = 1.0,
  dpi = nil,
  tikz_dpi = nil,
  font = "auto",
  weight = nil,
  optical = true,
  card = true,
  light = false,
  raw_colors = false,
  fg = nil,
  bg = nil,
  border = "rounded",
  cell_size = nil,
  preview = {
    max_width = 0.8,
    max_height = 0.65,
    pin = false,
    close_events = { "CursorMoved", "CursorMovedI", "BufLeave", "InsertEnter" },
  },
  watch = {
    layout = "split",
    position = "right",
    width = 0.4,
    height = 0.35,
    float_anchor = "NE",
    ignore_self = true,
    auto_open = false,
    debounce_ms = 60,
  },
  inline = {
    auto = false,
    filetypes = { "markdown", "tex", "plaintex", "latex", "tikz" },
    card = false,
    conceal = true,
    max_width = 80,
    max_height = 24,
    debounce_ms = 200,
  },
  split = {
    position = "right",
    width = 0.5,
    height = 0.4,
    sync_scroll = true,
    card = false,
    max_width = 80,
    max_height = 24,
    debounce_ms = 150,
  },
}

---@type LtxConfig
local current = vim.deepcopy(M.defaults)

---@param opts? table
---@return LtxConfig
function M.setup(opts)
  current = vim.tbl_deep_extend("force", vim.deepcopy(M.defaults), opts or {})
  if opts and opts.cmd then
    current.cmd = vim.deepcopy(opts.cmd)
  end
  if opts and opts.inline and opts.inline.filetypes then
    current.inline.filetypes = vim.deepcopy(opts.inline.filetypes)
  end
  if opts and opts.preview and opts.preview.close_events then
    current.preview.close_events = vim.deepcopy(opts.preview.close_events)
  end
  current.render_dir = vim.fs.normalize(vim.fn.expand(current.render_dir))
  return current
end

---@return LtxConfig
function M.get()
  return current
end

---@param val number
---@param total number
---@param min_val? number
---@return integer
function M.resolve_dim(val, total, min_val)
  local n = val <= 1 and math.floor(total * val + 0.5) or math.floor(val + 0.5)
  return math.max(min_val or 1, math.min(total, n))
end

return M
