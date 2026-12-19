local client = require("ltx.client")
local config = require("ltx.config")
local display = require("ltx.display")
local scan = require("ltx.scan")

local uv = vim.uv or vim.loop

local M = {}

---@class LtxInlineItem
---@field key string
---@field content_key string
---@field span LtxSpan
---@field max_cols integer
---@field placement? LtxPlacement
---@field pending boolean

---@class LtxInlineState
---@field buf integer
---@field group integer
---@field timer? uv.uv_timer_t
---@field items table<string, LtxInlineItem>
---@field saved_conceal table<integer, integer>
---@field full_scan boolean
---@field last_win_text_w integer
---@field last_tick integer

-- Render the entire buffer eagerly up to this size so off-screen images (and
-- images pulled into view when earlier blocks collapse via conceal_lines) are
-- ready immediately on launch; larger files fall back to viewport scanning.
local EAGER_MAX_LINES = 5000

local states = {} ---@type table<integer, LtxInlineState>
local snacks_warned = false
local schedule_refresh ---@type fun(buf: integer, delay_ms?: integer)

local function close_timer(t)
  if t and not t:is_closing() then
    pcall(function()
      t:stop()
      t:close()
    end)
  end
end

---@param span LtxSpan
---@param src string
---@param sz LtxTermSize
---@param cfg LtxConfig
---@return string
local function content_key(span, src, sz, cfg)
  return ("%s:%s:%.1fx%.1f:%s:%s:%s:%.2f:%s"):format(
    span.kind,
    span.display and "d" or "i",
    sz.cell_width,
    sz.cell_height,
    tostring(cfg.font or "auto"),
    tostring(cfg.weight or "auto"),
    cfg.optical == false and "0" or "1",
    cfg.scale or 1.0,
    src
  )
end

---@param span LtxSpan
---@param ckey string
---@return string
local function span_key(span, ckey)
  return ("%d:%d:%d:%d:%s"):format(span.start_row, span.start_col, span.end_row, span.end_col, ckey)
end

---@param buf integer
---@return integer from_row, integer to_row, integer min_text_width
local function visible_bounds(buf)
  local wins = vim.fn.win_findbuf(buf)
  if #wins == 0 then
    return 1, 0, vim.o.columns
  end
  local total = vim.api.nvim_buf_line_count(buf)
  local min_r = total
  local max_r = 1
  local min_w = math.huge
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

---@param st LtxInlineState
---@param buf integer
local function apply_conceal_level(st, buf)
  if not config.get().inline.conceal or not vim.api.nvim_buf_is_valid(buf) then
    return
  end
  for _, win in ipairs(vim.fn.win_findbuf(buf)) do
    if vim.api.nvim_win_is_valid(win) then
      local cur = vim.wo[win].conceallevel or 0
      if cur < 2 then
        if st.saved_conceal[win] == nil then
          st.saved_conceal[win] = cur
        end
        pcall(function()
          vim.wo[win].conceallevel = 2
        end)
      end
    end
  end
end

---@param st LtxInlineState
---@param only_detached_buf? integer
local function restore_conceal_level(st, only_detached_buf)
  for win, prev in pairs(st.saved_conceal) do
    if not vim.api.nvim_win_is_valid(win) then
      st.saved_conceal[win] = nil
    elseif not only_detached_buf or vim.api.nvim_win_get_buf(win) ~= only_detached_buf then
      if vim.wo[win].conceallevel == 2 then
        pcall(function()
          vim.wo[win].conceallevel = prev
        end)
      end
      st.saved_conceal[win] = nil
    end
  end
end

---@param buf integer
---@return integer cur_from, integer cur_to, boolean is_current
local function cursor_range(buf)
  local is_current = (vim.api.nvim_get_current_buf() == buf)
  if not is_current then
    return -1, -1, false
  end
  local mode = vim.fn.mode()
  if mode:find("^[vV\22]") then
    local a, b = vim.fn.line("v"), vim.fn.line(".")
    return math.min(a, b), math.max(a, b), true
  end
  local r = vim.fn.line(".")
  return r, r, true
end

---@param buf integer
---@param span LtxSpan
---@param cfg LtxConfig
---@return boolean
local function overlaps_cursor(buf, span, cfg)
  if not cfg.inline.conceal then
    return false
  end
  local cur_from, cur_to, is_current = cursor_range(buf)
  return is_current and cur_from <= span.end_row and cur_to >= span.start_row
end

---@param buf integer
---@param span LtxSpan
---@return { indent: integer, standalone: boolean, inline_single: boolean }
local function span_layout(buf, span)
  local first_line = vim.api.nvim_buf_get_lines(buf, span.start_row - 1, span.start_row, false)[1] or ""
  local last_line = span.end_row == span.start_row and first_line
    or (vim.api.nvim_buf_get_lines(buf, span.end_row - 1, span.end_row, false)[1] or "")
  local has_before = first_line:sub(1, span.start_col):find("%S") ~= nil
  local has_after = last_line:sub(span.end_col + 1):find("%S") ~= nil
  local standalone = (not has_before) and (not has_after)
  local indent_str = standalone and first_line:sub(1, span.start_col) or (first_line:match("^(%s*)") or "")
  local indent = vim.fn.strdisplaywidth(indent_str)
  local inline_single = (not span.display) and (span.start_row == span.end_row)
  return { indent = indent, standalone = standalone, inline_single = inline_single }
end

---@param buf integer
local function update_conceal(buf)
  local st = states[buf]
  if not st or not vim.api.nvim_buf_is_valid(buf) then
    return
  end
  local cfg = config.get()
  local cur_from, cur_to, is_current = cursor_range(buf)
  local active = is_current and cfg.inline.conceal

  for _, item in pairs(st.items) do
    if item.placement and not item.placement.closed then
      local overlaps = active and cur_from <= item.span.end_row and cur_to >= item.span.start_row
      if overlaps then
        item.placement:hide()
      else
        item.placement:show()
      end
    end
  end
end

---@param buf integer
function M.refresh(buf)
  local st = states[buf]
  if not st or not vim.api.nvim_buf_is_valid(buf) then
    return
  end
  local vis_from, vis_to, win_text_w = visible_bounds(buf)
  if vis_to < vis_from then
    return
  end

  apply_conceal_level(st, buf)

  local cfg = config.get()
  local total = vim.api.nvim_buf_line_count(buf)
  local tick = vim.api.nvim_buf_get_changedtick(buf)
  local full_scan = total <= EAGER_MAX_LINES
  local from_r = full_scan and 1 or vis_from
  local to_r = full_scan and total or vis_to
  local scan_start = full_scan and 1 or math.max(1, vis_from - 200)
  local scan_end = full_scan and total or math.min(total, vis_to + 200)
  st.full_scan = full_scan
  st.last_win_text_w = win_text_w
  st.last_tick = tick

  local lines = vim.api.nvim_buf_get_lines(buf, scan_start - 1, scan_end, false)
  local spans = scan.find_spans(lines, {
    line_offset = scan_start - 1,
    filetype = vim.bo[buf].filetype,
    from_row = from_r,
    to_row = to_r,
  })

  local tex_preamble = scan.tex_preamble_for_buf(buf)
  local sz = display.term_size()
  local cfg_max_cols = cfg.inline.max_width or 80
  local max_rows = cfg.inline.max_height or 24

  ---@class LtxWantedSpan
  ---@field key string
  ---@field content_key string
  ---@field span LtxSpan
  ---@field src string
  ---@field layout { indent: integer, standalone: boolean, inline_single: boolean }
  ---@field max_cols integer
  ---@field visible boolean
  local wanted = {} ---@type table<string, LtxWantedSpan>
  local wanted_list = {} ---@type LtxWantedSpan[]
  for _, span in ipairs(spans) do
    if span.kind == "latex" or span.kind == "tikz" then
      local src = span.text
      if
        span.kind == "tikz"
        and tex_preamble ~= ""
        and not src:find("\\documentclass", 1, true)
        and not src:find("\\begin{document}", 1, true)
      then
        src = tex_preamble .. "\n" .. src
      end
      local layout = span_layout(buf, span)
      local span_max_cols = math.min(cfg_max_cols, math.max(8, win_text_w - layout.indent - 1))
      local ckey = content_key(span, src, sz, cfg)
      local key = span_key(span, ckey)
      if not wanted[key] then
        local entry = {
          key = key,
          content_key = ckey,
          span = span,
          src = src,
          layout = layout,
          max_cols = span_max_cols,
          visible = span.end_row >= vis_from and span.start_row <= vis_to,
        }
        wanted[key] = entry
        wanted_list[#wanted_list + 1] = entry
      end
    end
  end

  -- Collect stale items (and allow reusing placements for unchanged spans that only shifted lines)
  local reusable = {} ---@type table<string, LtxInlineItem[]>
  local to_drop = {} ---@type LtxInlineItem[]
  for key, item in pairs(st.items) do
    local w = wanted[key]
    local width_changed = w ~= nil
      and item.placement ~= nil
      and not item.placement.closed
      and item.max_cols ~= w.max_cols
      and (item.placement.cols > w.max_cols or item.placement.cols >= item.max_cols)
    if not w or width_changed then
      st.items[key] = nil
      if not width_changed and item.placement and not item.placement.closed then
        local bucket = reusable[item.content_key]
        if not bucket then
          bucket = {}
          reusable[item.content_key] = bucket
        end
        bucket[#bucket + 1] = item
      else
        to_drop[#to_drop + 1] = item
      end
    end
  end

  -- Group latex first so the MCP server's micro-batcher compiles all fast-path
  -- math in a single pass, then prioritize on-screen diagrams closest to cursor.
  local cur_row = vim.api.nvim_get_current_buf() == buf and vim.fn.line(".") or vis_from
  table.sort(wanted_list, function(a, b)
    if a.span.kind ~= b.span.kind then
      return a.span.kind == "latex"
    end
    if a.visible ~= b.visible then
      return a.visible
    end
    local da = math.abs(a.span.start_row - cur_row)
    local db = math.abs(b.span.start_row - cur_row)
    if da ~= db then
      return da < db
    end
    if a.span.start_row ~= b.span.start_row then
      return a.span.start_row < b.span.start_row
    end
    return a.span.start_col < b.span.start_col
  end)

  for _, w in ipairs(wanted_list) do
    if not st.items[w.key] then
      local reused = nil ---@type LtxInlineItem?
      local bucket = reusable[w.content_key]
      if bucket and #bucket > 0 then
        local best_i, best_d = nil, math.huge
        for bi, cand in ipairs(bucket) do
          local p = cand.placement
          if p and p.cols <= w.max_cols and (cand.max_cols == w.max_cols or p.cols < cand.max_cols) then
            local d = math.abs(cand.span.start_row - w.span.start_row)
            if d < best_d then
              best_d = d
              best_i = bi
            end
          end
        end
        if best_i then
          reused = table.remove(bucket, best_i)
        end
      end

      if reused and reused.placement then
        reused.key = w.key
        reused.span = w.span
        reused.max_cols = w.max_cols
        reused.placement:reposition({
          start_row = w.span.start_row,
          start_col = w.span.start_col,
          end_row = w.span.end_row,
          end_col = w.span.end_col,
          indent = w.layout.indent,
          standalone = w.layout.standalone,
          inline_single = w.layout.inline_single,
          conceal = cfg.inline.conceal,
        })
        st.items[w.key] = reused
      else
        local item = {
          key = w.key,
          content_key = w.content_key,
          span = w.span,
          max_cols = w.max_cols,
          placement = nil,
          pending = true,
        }
        st.items[w.key] = item

        local function on_done(err, res)
          local cur = states[buf]
          if not cur or cur.items[w.key] ~= item or not vim.api.nvim_buf_is_valid(buf) then
            return
          end
          item.pending = false
          if err or not res or not res.path then
            cur.items[w.key] = nil
            return
          end
          if vim.api.nvim_buf_get_changedtick(buf) ~= tick then
            cur.items[w.key] = nil
            local in_insert = vim.fn.mode():sub(1, 1) == "i"
            schedule_refresh(buf, in_insert and nil or 10)
            return
          end
          local latest_cfg = config.get()
          local p = display.place(buf, res.path, {
            mode = "inline",
            start_row = w.span.start_row,
            start_col = w.span.start_col,
            end_row = w.span.end_row,
            end_col = w.span.end_col,
            max_cols = w.max_cols,
            max_rows = max_rows,
            indent = w.layout.indent,
            standalone = w.layout.standalone,
            conceal = latest_cfg.inline.conceal,
            inline_single = w.layout.inline_single,
            fit_inline_row = w.layout.inline_single and latest_cfg.inline.card == true,
            hidden = overlaps_cursor(buf, w.span, latest_cfg),
            px_w = res.width,
            px_h = res.height,
            pixel_scale = 1.0,
          })
          if not p then
            cur.items[w.key] = nil
            return
          end
          item.placement = p
        end

        if w.span.kind == "tikz" then
          local dpi = cfg.tikz_dpi or display.auto_dpi("tikz", true)
          client.render_tikz(w.src, { card = cfg.inline.card, dpi = dpi, title = w.span.title or "TikZ" }, on_done)
        else
          local req_opts = {
            display = w.span.display,
            card = cfg.inline.card,
            title = w.span.title or "LaTeX",
            scale = cfg.scale,
            cell_width = sz.cell_width,
            cell_height = sz.cell_height,
          }
          if cfg.dpi then
            req_opts.dpi = cfg.dpi
          elseif cfg.optical == false then
            req_opts.dpi = display.auto_dpi("latex", w.span.display)
          end
          client.render_latex(w.src, req_opts, on_done)
        end
      end
    end
  end

  for _, bucket in pairs(reusable) do
    for _, item in ipairs(bucket) do
      to_drop[#to_drop + 1] = item
    end
  end
  for _, item in ipairs(to_drop) do
    if item.placement then
      item.placement:close()
    end
  end

  update_conceal(buf)
end

---@param buf integer
---@param delay_ms? integer
schedule_refresh = function(buf, delay_ms)
  local st = states[buf]
  if not st then
    return
  end
  close_timer(st.timer)
  local t = uv.new_timer()
  st.timer = t
  local delay = delay_ms ~= nil and delay_ms or (config.get().inline.debounce_ms or 200)
  if t then
    t:start(delay, 0, function()
      close_timer(t)
      if st.timer == t then
        st.timer = nil
      end
      vim.schedule(function()
        M.refresh(buf)
      end)
    end)
  end
end

---@param buf? integer
---@return boolean
function M.enable(buf)
  buf = (not buf or buf == 0) and vim.api.nvim_get_current_buf() or buf
  if not vim.api.nvim_buf_is_valid(buf) then
    return false
  end
  if states[buf] then
    M.refresh(buf)
    return true
  end

  local e = display.env()
  if not e.placeholders then
    vim.notify(
      ("ltx.nvim: inline mode requires Kitty Unicode placeholders (detected: %s)"):format(e.name),
      vim.log.levels.WARN
    )
    return false
  end

  if
    not snacks_warned
    and _G.Snacks
    and _G.Snacks.image
    and _G.Snacks.image.config
    and _G.Snacks.image.config.enabled ~= false
    and _G.Snacks.image.config.math
    and _G.Snacks.image.config.math.enabled
  then
    snacks_warned = true
    vim.notify(
      "ltx.nvim: snacks.image math is enabled (it renders every $...$ separately, including inside TikZ); set `image = { enabled = true, math = { enabled = false } }` in snacks.nvim",
      vim.log.levels.WARN
    )
  end

  local group = vim.api.nvim_create_augroup("ltx.inline." .. buf, { clear = true })
  local st = {
    buf = buf,
    group = group,
    timer = nil,
    items = {},
    saved_conceal = {},
    full_scan = false,
    last_win_text_w = -1,
    last_tick = -1,
  }
  states[buf] = st

  vim.api.nvim_create_autocmd({ "TextChanged", "TextChangedI", "BufWritePost", "VimResized" }, {
    group = group,
    buffer = buf,
    callback = function()
      schedule_refresh(buf)
    end,
  })
  vim.api.nvim_create_autocmd("BufReadPost", {
    group = group,
    buffer = buf,
    callback = function()
      schedule_refresh(buf, 10)
    end,
  })
  vim.api.nvim_create_autocmd("WinScrolled", {
    group = group,
    buffer = buf,
    callback = function()
      if st.full_scan and vim.api.nvim_buf_is_valid(buf) then
        local _, _, tw = visible_bounds(buf)
        if tw == st.last_win_text_w and vim.api.nvim_buf_get_changedtick(buf) == st.last_tick then
          return
        end
      end
      schedule_refresh(buf)
    end,
  })
  vim.api.nvim_create_autocmd("BufWinEnter", {
    group = group,
    buffer = buf,
    callback = function()
      apply_conceal_level(st, buf)
      schedule_refresh(buf, 10)
    end,
  })
  vim.api.nvim_create_autocmd("BufWinLeave", {
    group = group,
    buffer = buf,
    callback = function()
      vim.schedule(function()
        if states[buf] == st then
          restore_conceal_level(st, buf)
        end
      end)
    end,
  })
  vim.api.nvim_create_autocmd("User", {
    group = group,
    pattern = "LtxTermSizeReady",
    callback = function()
      if states[buf] == st then
        schedule_refresh(buf)
      end
    end,
  })
  vim.api.nvim_create_autocmd({ "CursorMoved", "CursorMovedI", "ModeChanged", "BufEnter" }, {
    group = group,
    buffer = buf,
    callback = function()
      update_conceal(buf)
    end,
  })
  vim.api.nvim_create_autocmd({ "BufWipeout", "BufDelete" }, {
    group = group,
    buffer = buf,
    once = true,
    callback = function()
      M.disable(buf)
    end,
  })

  M.refresh(buf)
  return true
end

---@param buf? integer
function M.disable(buf)
  buf = (not buf or buf == 0) and vim.api.nvim_get_current_buf() or buf
  local st = states[buf]
  if not st then
    display.clear_buffer(buf)
    return
  end
  close_timer(st.timer)
  pcall(vim.api.nvim_del_augroup_by_id, st.group)
  for _, item in pairs(st.items) do
    if item.placement then
      item.placement:close()
    end
  end
  restore_conceal_level(st)
  states[buf] = nil
  display.clear_buffer(buf)
end

---@param buf? integer
---@return boolean enabled
function M.toggle(buf)
  buf = (not buf or buf == 0) and vim.api.nvim_get_current_buf() or buf
  if states[buf] then
    M.disable(buf)
    return false
  end
  return M.enable(buf)
end

function M.clear_all()
  for _, buf in ipairs(vim.tbl_keys(states)) do
    M.disable(buf)
  end
  display.clear_all()
end

---@param buf? integer
---@return boolean
function M.is_enabled(buf)
  buf = (not buf or buf == 0) and vim.api.nvim_get_current_buf() or buf
  return states[buf] ~= nil
end

return M
