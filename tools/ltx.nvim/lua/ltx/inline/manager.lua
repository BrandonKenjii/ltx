local client = require("ltx.client")
local config = require("ltx.config")
local display = require("ltx.display")
local conceal = require("ltx.inline.conceal")
local state = require("ltx.inline.state")
local scan = require("ltx.scan")
local util = require("ltx.util")

local M = {}

local states = state.states
local diag_ns = vim.api.nvim_create_namespace("ltx.inline.diagnostics")
local snacks_warned = false
local schedule_refresh ---@type fun(buf: integer, delay_ms?: integer)
local KIND_RANK = { latex = 1, typst = 2, tikz = 3 }

local function sync_diagnostics(src_buf, diags)
  if not vim.api.nvim_buf_is_valid(src_buf) then
    return
  end
  local list = {} ---@type vim.Diagnostic[]
  for _, d in pairs(diags or {}) do
    list[#list + 1] = d
  end
  vim.diagnostic.set(diag_ns, src_buf, list, { virtual_text = { prefix = "ltx: " }, signs = false })
end

local function clear_diagnostics(src_buf)
  if vim.api.nvim_buf_is_valid(src_buf) then
    vim.diagnostic.reset(diag_ns, src_buf)
  end
end

local function warn_snacks_once()
  if not snacks_warned and util.snacks_math_enabled() then
    snacks_warned = true
    vim.notify(
      "ltx.nvim: snacks.image math is enabled (it renders every $...$ separately, including inside TikZ); set `image = { enabled = true, math = { enabled = false } }` in snacks.nvim",
      vim.log.levels.WARN
    )
  end
end

local function collect_wanted(src_buf, spans, tex_preamble, typ_preamble, sz, cfg, win_text_w, vis_from, vis_to, max_width_override, card_override)
  local cfg_max_cols = max_width_override or cfg.inline.max_width or 80
  local wanted = {} ---@type table<string, LtxWantedSpan>
  local wanted_list = {} ---@type LtxWantedSpan[]
  for _, span in ipairs(spans) do
    if span.kind == "latex" or span.kind == "tikz" or span.kind == "typst" then
      local src = span.text
      local preamble = ""
      if
        span.kind == "tikz"
        and tex_preamble ~= ""
        and not src:find("\\documentclass", 1, true)
        and not src:find("\\begin{document}", 1, true)
      then
        src = tex_preamble .. "\n" .. src
      elseif span.kind == "typst" and typ_preamble ~= "" then
        preamble = typ_preamble
      end
      local layout = state.span_layout(src_buf, span)
      local span_max_cols = math.min(cfg_max_cols, math.max(8, win_text_w - layout.indent - 1))
      local ckey = state.content_key(span, preamble ~= "" and (preamble .. "\n" .. src) or src, sz, cfg, card_override)
      local key = state.span_key(span, ckey)
      if not wanted[key] then
        local entry = {
          key = key,
          content_key = ckey,
          span = span,
          src = src,
          preamble = preamble,
          layout = layout,
          max_cols = span_max_cols,
          visible = span.end_row >= vis_from and span.start_row <= vis_to,
        }
        wanted[key] = entry
        wanted_list[#wanted_list + 1] = entry
      end
    end
  end
  return wanted, wanted_list
end

local function partition_stale(st, wanted)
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
        reusable[item.content_key] = reusable[item.content_key] or {}
        table.insert(reusable[item.content_key], item)
      else
        to_drop[#to_drop + 1] = item
      end
    end
  end
  return reusable, to_drop
end

local function take_reusable(reusable, w)
  local bucket = reusable[w.content_key]
  if not bucket or #bucket == 0 then
    return nil
  end
  local best_i, best_d = nil, math.huge
  for bi, cand in ipairs(bucket) do
    local p = cand.placement
    if p and p.cols <= w.max_cols and (cand.max_cols == w.max_cols or p.cols < cand.max_cols) then
      local d = math.abs(cand.span.start_row - w.span.start_row)
      if d < best_d then
        best_d, best_i = d, bi
      end
    end
  end
  return best_i and table.remove(bucket, best_i) or nil
end

local function request_span(buf, src_buf, st, w, tick, max_rows, sz, cfg)
  local use_card = st.card ~= nil and st.card or cfg.inline.card
  local item = {
    key = w.key,
    content_key = w.content_key,
    span = w.span,
    max_cols = w.max_cols,
    tick = tick,
    placement = nil,
    failed = false,
  }
  st.items[w.key] = item

  local function on_done(err, res)
    local cur = states[buf]
    if not cur or cur.items[w.key] ~= item or not vim.api.nvim_buf_is_valid(buf) or not vim.api.nvim_buf_is_valid(src_buf) then
      return
    end
    if err or not res or not res.path then
      item.failed = true
      if err and err ~= "" then
        cur.diagnostics = cur.diagnostics or {}
        local first_line = tostring(err):match("^([^\r\n]+)") or tostring(err)
        cur.diagnostics[w.key] = {
          lnum = math.max(0, w.span.start_row - 1),
          end_lnum = math.max(0, w.span.end_row - 1),
          col = math.max(0, w.span.start_col),
          end_col = math.max(0, w.span.end_col),
          severity = vim.diagnostic.severity.WARN,
          source = "ltx",
          message = first_line:sub(1, 160),
        }
        sync_diagnostics(src_buf, cur.diagnostics)
      end
      return
    end
    if cur.diagnostics and cur.diagnostics[w.key] then
      cur.diagnostics[w.key] = nil
      sync_diagnostics(src_buf, cur.diagnostics)
    end
    if vim.api.nvim_buf_get_changedtick(src_buf) ~= item.tick then
      cur.items[w.key] = nil
      if not cur.always_conceal then
        schedule_refresh(buf, vim.fn.mode():sub(1, 1) == "i" and nil or 10)
      end
      return
    end
    local latest_cfg = config.get()
    local latest_conceal = cur.always_conceal or latest_cfg.inline.conceal
    local latest_card = cur.card ~= nil and cur.card or latest_cfg.inline.card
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
      conceal = latest_conceal,
      inline_single = w.layout.inline_single,
      fit_inline_row = w.layout.inline_single and (latest_card == true or w.span.kind == "typst" or latest_cfg.optical == false),
      hidden = (not cur.always_conceal) and conceal.overlaps_cursor(buf, w.span, latest_cfg),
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
    client.render_tikz(w.src, { card = use_card, dpi = dpi, title = w.span.title or "TikZ" }, on_done)
  elseif w.span.kind == "typst" then
    local req_opts = {
      display = w.span.display,
      snippet = w.span.snippet == true,
      card = use_card,
      title = w.span.title or "Typst",
      scale = cfg.scale,
      cell_height = sz.cell_height,
      preamble = (w.preamble and w.preamble ~= "") and w.preamble or nil,
    }
    if cfg.typst_dpi then
      req_opts.dpi = cfg.typst_dpi
    elseif cfg.optical == false then
      req_opts.dpi = display.auto_dpi("latex", w.span.display)
    end
    client.render_typst(w.src, req_opts, on_done)
  else
    local req_opts = {
      display = w.span.display,
      card = use_card,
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

---@param buf integer
function M.refresh(buf)
  local st = states[buf]
  if not st or not vim.api.nvim_buf_is_valid(buf) then
    return
  end
  local src_buf = st.source_buf or buf
  if not vim.api.nvim_buf_is_valid(src_buf) then
    return
  end
  local vis_from, vis_to, win_text_w = state.visible_bounds(buf)
  if vis_to < vis_from then
    return
  end

  if not st.always_conceal then
    conceal.apply_level(st, buf)
  end

  local cfg = config.get()
  local total = vim.api.nvim_buf_line_count(src_buf)
  local tick = vim.api.nvim_buf_get_changedtick(src_buf)
  local full_scan = total <= state.EAGER_MAX_LINES
  local scan_start = full_scan and 1 or math.max(1, vis_from - 200)
  local scan_end = full_scan and total or math.min(total, vis_to + 200)
  st.full_scan = full_scan
  st.last_win_text_w = win_text_w
  st.last_tick = tick

  local lines = vim.api.nvim_buf_get_lines(src_buf, scan_start - 1, scan_end, false)
  local spans = scan.find_spans(lines, {
    line_offset = scan_start - 1,
    filetype = vim.bo[src_buf].filetype,
    from_row = full_scan and 1 or vis_from,
    to_row = full_scan and total or vis_to,
  })

  local tex_preamble = scan.tex_preamble_for_buf(src_buf)
  local has_typst = vim.bo[src_buf].filetype == "typst"
  if not has_typst then
    for _, sp in ipairs(spans) do
      if sp.kind == "typst" then
        has_typst = true
        break
      end
    end
  end
  local typ_preamble = has_typst and scan.typst_preamble_for_buf(src_buf) or ""
  local sz = display.term_size()
  local max_rows = st.max_height or cfg.inline.max_height or 24
  local wanted, wanted_list = collect_wanted(src_buf, spans, tex_preamble, typ_preamble, sz, cfg, win_text_w, vis_from, vis_to, st.max_width, st.card)
  if st.diagnostics then
    local changed = false
    for dk in pairs(st.diagnostics) do
      if not wanted[dk] then
        st.diagnostics[dk] = nil
        changed = true
      end
    end
    if changed then
      sync_diagnostics(src_buf, st.diagnostics)
    end
  end
  local reusable, to_drop = partition_stale(st, wanted)

  -- Group latex first (strict weak ordering via KIND_RANK) so the worker's micro-batcher compiles fast-path math in one pass.
  local cur_row = vim.api.nvim_get_current_buf() == src_buf and vim.fn.line(".") or vis_from
  table.sort(wanted_list, function(a, b)
    local ra, rb = KIND_RANK[a.span.kind] or 9, KIND_RANK[b.span.kind] or 9
    if ra ~= rb then
      return ra < rb
    end
    if a.visible ~= b.visible then
      return a.visible
    end
    local da, db = math.abs(a.span.start_row - cur_row), math.abs(b.span.start_row - cur_row)
    if da ~= db then
      return da < db
    end
    if a.span.start_row ~= b.span.start_row then
      return a.span.start_row < b.span.start_row
    end
    return a.span.start_col < b.span.start_col
  end)

  local use_conceal = st.always_conceal or cfg.inline.conceal
  for _, w in ipairs(wanted_list) do
    local existing = st.items[w.key]
    if existing then
      existing.tick = tick
    else
      local reused = take_reusable(reusable, w)
      if reused and reused.placement then
        reused.key = w.key
        reused.span = w.span
        reused.max_cols = w.max_cols
        reused.tick = tick
        reused.placement:reposition({
          start_row = w.span.start_row,
          start_col = w.span.start_col,
          end_row = w.span.end_row,
          end_col = w.span.end_col,
          indent = w.layout.indent,
          standalone = w.layout.standalone,
          inline_single = w.layout.inline_single,
          conceal = use_conceal,
        })
        st.items[w.key] = reused
      else
        request_span(buf, src_buf, st, w, tick, max_rows, sz, cfg)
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
  if not st.always_conceal then
    conceal.update(buf)
  end
end

schedule_refresh = function(buf, delay_ms)
  local st = states[buf]
  if not st then
    return
  end
  local delay = delay_ms ~= nil and delay_ms or (st.debounce_ms or config.get().inline.debounce_ms or 200)
  util.debounce(st, delay, function()
    if states[buf] == st then
      M.refresh(buf)
    end
  end)
end

local function attach_autocmds(buf, st)
  local group = st.group
  vim.api.nvim_create_autocmd({ "TextChanged", "TextChangedI", "BufWritePost" }, {
    group = group,
    buffer = buf,
    callback = function()
      schedule_refresh(buf)
    end,
  })
  vim.api.nvim_create_autocmd({ "VimResized", "WinResized" }, {
    group = group,
    callback = function()
      if states[buf] == st then
        schedule_refresh(buf)
      end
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
        local _, _, tw = state.visible_bounds(buf)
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
      conceal.apply_level(st, buf)
      for _, item in pairs(st.items) do
        if item.placement then
          item.placement:sync_conceal()
        end
      end
      schedule_refresh(buf, 10)
    end,
  })
  vim.api.nvim_create_autocmd("BufWinLeave", {
    group = group,
    buffer = buf,
    callback = function()
      vim.schedule(function()
        if states[buf] == st then
          conceal.restore_level(st, buf)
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
  vim.api.nvim_create_autocmd({ "CursorMoved", "CursorMovedI", "ModeChanged", "BufEnter", "BufLeave" }, {
    group = group,
    buffer = buf,
    callback = function()
      conceal.update(buf)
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
end

---@param buf? integer
---@return boolean
function M.enable(buf)
  buf = util.resolve_buf(buf)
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
  warn_snacks_once()

  local group = vim.api.nvim_create_augroup("ltx.inline." .. buf, { clear = true })
  local st = state.new_state(buf, group)
  states[buf] = st
  attach_autocmds(buf, st)
  M.refresh(buf)
  return true
end

---@param buf? integer
function M.disable(buf)
  buf = util.resolve_buf(buf)
  local st = states[buf]
  if not st then
    display.clear_buffer(buf)
    return
  end
  util.close_timer(st.timer)
  if st.group then
    pcall(vim.api.nvim_del_augroup_by_id, st.group)
  end
  for _, item in pairs(st.items) do
    if item.placement then
      item.placement:close()
    end
  end
  conceal.restore_level(st)
  clear_diagnostics(st.source_buf or buf)
  states[buf] = nil
  display.clear_buffer(buf)
end

---@param buf? integer
---@return boolean enabled
function M.toggle(buf)
  buf = util.resolve_buf(buf)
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

---@param view_buf integer
---@param src_buf integer
---@param opts? { card?: boolean, max_width?: integer, max_height?: integer, debounce_ms?: integer }
---@return boolean
function M.attach_mirrored(view_buf, src_buf, opts)
  opts = opts or {}
  if not vim.api.nvim_buf_is_valid(view_buf) or not vim.api.nvim_buf_is_valid(src_buf) then
    return false
  end
  if not display.env().placeholders then
    return false
  end
  local st = state.new_state(view_buf, nil, {
    source_buf = src_buf,
    always_conceal = true,
    card = opts.card,
    max_width = opts.max_width,
    max_height = opts.max_height,
    debounce_ms = opts.debounce_ms,
  })
  states[view_buf] = st
  M.refresh(view_buf)
  return true
end

---@param buf? integer
---@return boolean
function M.is_enabled(buf)
  return states[util.resolve_buf(buf)] ~= nil
end

return M
