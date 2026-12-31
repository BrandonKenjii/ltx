local M = {}

---@class LtxInlineItem
---@field key string
---@field content_key string
---@field span LtxSpan
---@field max_cols integer
---@field tick integer
---@field placement? LtxPlacement
---@field failed? boolean

---@class LtxInlineState
---@field buf integer
---@field source_buf? integer Source buffer when rendering a mirrored side-by-side split
---@field always_conceal? boolean Keep images concealed/rendered regardless of cursor position
---@field card? boolean Optional card override for mirrored split buffers
---@field max_width? integer Optional max image width override
---@field max_height? integer Optional max image height override
---@field debounce_ms? integer Optional debounce override
---@field group? integer
---@field timer? uv.uv_timer_t
---@field items table<string, LtxInlineItem>
---@field diagnostics? table<string, vim.Diagnostic>
---@field saved_conceal table<integer, integer>
---@field saved_concealcursor table<integer, string>
---@field full_scan boolean
---@field last_win_text_w integer
---@field last_tick integer

---@class LtxWantedSpan
---@field key string
---@field content_key string
---@field span LtxSpan
---@field src string
---@field layout { indent: integer, standalone: boolean, inline_single: boolean }
---@field max_cols integer
---@field visible boolean

-- Render the entire buffer eagerly up to this size so off-screen images (and
-- images pulled into view when earlier blocks collapse via conceal_lines) are
-- ready immediately on launch; larger files fall back to viewport scanning.
M.EAGER_MAX_LINES = 5000

M.states = {} ---@type table<integer, LtxInlineState>

---@param buf integer
---@param group? integer
---@param opts? { source_buf?: integer, always_conceal?: boolean, card?: boolean, max_width?: integer, max_height?: integer, debounce_ms?: integer }
---@return LtxInlineState
function M.new_state(buf, group, opts)
  opts = opts or {}
  return {
    buf = buf,
    source_buf = opts.source_buf,
    always_conceal = opts.always_conceal == true,
    card = opts.card,
    max_width = opts.max_width,
    max_height = opts.max_height,
    debounce_ms = opts.debounce_ms,
    group = group,
    timer = nil,
    items = {},
    saved_conceal = {},
    saved_concealcursor = {},
    full_scan = false,
    last_win_text_w = -1,
    last_tick = -1,
  }
end

---@param span LtxSpan
---@param src string
---@param sz LtxTermSize
---@param cfg LtxConfig
---@param card_override? boolean
---@return string
function M.content_key(span, src, sz, cfg, card_override)
  local use_card = card_override ~= nil and card_override or cfg.inline.card
  local dpi_cfg = span.kind == "tikz" and cfg.tikz_dpi or (span.kind == "typst" and cfg.typst_dpi or cfg.dpi)
  return ("%s:%s:%.1fx%.1f:%s:%s:%s:%.2f:%s:%s:%s:%s:%s:%s:%s"):format(
    span.kind,
    span.snippet and "s" or (span.display and "d" or "i"),
    sz.cell_width,
    sz.cell_height,
    tostring(cfg.font or "auto"),
    tostring(cfg.weight or "auto"),
    cfg.optical == false and "0" or "1",
    cfg.scale or 1.0,
    use_card and "1" or "0",
    cfg.light and "1" or "0",
    tostring(cfg.fg or ""),
    tostring(cfg.bg or ""),
    (span.kind == "tikz" and cfg.raw_colors) and "1" or "0",
    tostring(dpi_cfg or ""),
    src
  )
end

---@param span LtxSpan
---@param ckey string
---@return string
function M.span_key(span, ckey)
  return ("%d:%d:%d:%d:%s"):format(span.start_row, span.start_col, span.end_row, span.end_col, ckey)
end

---@param buf integer
---@return integer from_row, integer to_row, integer min_text_width
function M.visible_bounds(buf)
  local wins = vim.fn.win_findbuf(buf)
  if #wins == 0 then
    return 1, 0, vim.o.columns
  end
  local total = vim.api.nvim_buf_line_count(buf)
  local min_r, max_r, min_w = total, 1, math.huge
  for _, win in ipairs(wins) do
    local info = vim.fn.getwininfo(win)[1]
    if info then
      min_r = math.min(min_r, math.max(1, info.topline - 5))
      max_r = math.max(max_r, math.min(total, info.botline + 5))
      local tw = (info.width or vim.o.columns) - (info.textoff or 0)
      if tw > 0 and tw < min_w then
        min_w = tw
      end
    end
  end
  if min_w == math.huge then
    min_w = vim.o.columns
  end
  return min_r, max_r, math.max(12, min_w)
end

---@param buf integer
---@param span LtxSpan
---@return { indent: integer, standalone: boolean, inline_single: boolean }
function M.span_layout(buf, span)
  local first_line = vim.api.nvim_buf_get_lines(buf, span.start_row - 1, span.start_row, false)[1] or ""
  local last_line = span.end_row == span.start_row and first_line
    or (vim.api.nvim_buf_get_lines(buf, span.end_row - 1, span.end_row, false)[1] or "")
  local standalone = first_line:sub(1, span.start_col):find("%S") == nil
    and last_line:sub(span.end_col + 1):find("%S") == nil
  local indent_str = standalone and first_line:sub(1, span.start_col) or (first_line:match("^(%s*)") or "")
  return {
    indent = vim.fn.strdisplaywidth(indent_str),
    standalone = standalone,
    inline_single = (not span.display) and (span.start_row == span.end_row),
  }
end

return M
