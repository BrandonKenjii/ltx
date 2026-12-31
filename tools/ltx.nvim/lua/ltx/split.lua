local config = require("ltx.config")
local display = require("ltx.display")
local inline = require("ltx.inline")
local inline_state = require("ltx.inline.state")
local scan = require("ltx.scan")
local util = require("ltx.util")

local M = {}

---@class LtxSplitState
---@field src_buf integer
---@field src_win? integer
---@field view_buf? integer
---@field view_win? integer
---@field position "right"|"below"
---@field group integer
---@field timer? uv.uv_timer_t
---@field last_tick integer
---@field diagrams LtxSpan[]
---@field diagrams_tick integer
---@field active_diagram? LtxSpan
---@field syncing boolean
---@field closing boolean

local splits = {} ---@type table<integer, LtxSplitState>
local view_to_src = {} ---@type table<integer, integer>

---@param buf? integer
---@return integer
function M.resolve_src_buf(buf)
  local b = util.resolve_buf(buf)
  return view_to_src[b] or b
end

---@param buf integer
---@return string
local function buf_label(buf)
  local name = vim.api.nvim_buf_get_name(buf)
  if name == "" then
    return "[No Name]"
  end
  return vim.fs.basename(name)
end

---@param s LtxSplitState
local function update_winbar(s)
  if not s.view_win or not vim.api.nvim_win_is_valid(s.view_win) then
    return
  end
  local label = buf_label(s.src_buf):gsub("%%", "%%%%")
  pcall(function()
    vim.wo[s.view_win].winbar = (" %%#Title#ltx side-by-side · %s%%*  %%#Comment#[i] inline · [s] pos · [r] refresh · [q] close%%*"):format(label)
  end)
end

---@param s LtxSplitState
local function refresh_diagrams(s)
  local tick = vim.api.nvim_buf_get_changedtick(s.src_buf)
  if tick == s.diagrams_tick then
    return
  end
  local lines = vim.api.nvim_buf_get_lines(s.src_buf, 0, -1, false)
  local spans = scan.find_spans(lines, {
    filetype = vim.bo[s.src_buf].filetype,
  })
  local diagrams = {} ---@type LtxSpan[]
  for _, sp in ipairs(spans) do
    if sp.kind == "tikz" then
      diagrams[#diagrams + 1] = sp
    end
  end
  s.diagrams = diagrams
  s.diagrams_tick = tick
end

---@param diagrams LtxSpan[]
---@param cur_row integer
---@return LtxSpan?
local function find_containing_diagram(diagrams, cur_row)
  for _, d in ipairs(diagrams) do
    if cur_row >= d.start_row and cur_row <= d.end_row then
      return d
    end
  end
  return nil
end

---@param s LtxSplitState
local function sync_scroll(s)
  if s.syncing or not config.get().split.sync_scroll then
    return
  end
  if not (s.src_win and vim.api.nvim_win_is_valid(s.src_win)) then
    return
  end
  if not (s.view_win and vim.api.nvim_win_is_valid(s.view_win)) then
    return
  end
  if not (s.view_buf and vim.api.nvim_buf_is_valid(s.view_buf)) then
    return
  end
  if vim.api.nvim_win_get_buf(s.src_win) ~= s.src_buf then
    return
  end
  s.syncing = true
  pcall(function()
    local view = vim.api.nvim_win_call(s.src_win, function()
      return vim.fn.winsaveview()
    end)
    local max_l = math.max(1, vim.api.nvim_buf_line_count(s.view_buf))
    local cur_row = view.lnum or 1
    refresh_diagrams(s)
    -- Pin the rendered diagram while the cursor is inside it; resume normal line sync once outside.
    s.active_diagram = find_containing_diagram(s.diagrams, cur_row)

    local lnum, topline
    if s.active_diagram then
      local target = math.max(1, math.min(max_l, s.active_diagram.start_row))
      lnum = target
      topline = target
    else
      lnum = math.max(1, math.min(max_l, cur_row))
      topline = math.max(1, math.min(max_l, view.topline or 1))
    end
    vim.api.nvim_win_call(s.view_win, function()
      vim.fn.winrestview({ topline = topline, lnum = lnum, topfill = 0, col = 0, leftcol = 0 })
    end)
  end)
  s.syncing = false
end

---@param s LtxSplitState
---@param force? boolean
local function sync_and_refresh(s, force)
  if not vim.api.nvim_buf_is_valid(s.src_buf) then
    M.close(s.src_buf)
    return
  end
  if not (s.view_buf and vim.api.nvim_buf_is_valid(s.view_buf)) then
    return
  end
  local tick = vim.api.nvim_buf_get_changedtick(s.src_buf)
  if force or tick ~= s.last_tick then
    local lines = vim.api.nvim_buf_get_lines(s.src_buf, 0, -1, false)
    util.set_buf_lines(s.view_buf, lines)
    s.last_tick = tick
  end
  inline.refresh(s.view_buf)
  sync_scroll(s)
  update_winbar(s)
end

---@param s LtxSplitState
---@param delay_ms? integer
local function schedule_sync(s, delay_ms)
  local delay = delay_ms ~= nil and delay_ms or (config.get().split.debounce_ms or 150)
  util.debounce(s, delay, function()
    if splits[s.src_buf] == s then
      sync_and_refresh(s, false)
    end
  end)
end

---@param view_buf integer
---@param src_buf integer
local function attach_treesitter(view_buf, src_buf)
  local ft = vim.bo[src_buf].filetype
  if not ft or ft == "" then
    return
  end
  local ok_lang, lang = pcall(vim.treesitter.language.get_lang, ft)
  lang = (ok_lang and lang) or ft
  pcall(vim.treesitter.start, view_buf, lang)
end

---@param s LtxSplitState
local function open_view_win(s)
  local cfg = config.get()
  local view_buf = util.create_scratch_buf("ltx_split", true)
  pcall(vim.api.nvim_buf_set_name, view_buf, ("ltx://side-by-side/%d/%s"):format(s.src_buf, buf_label(s.src_buf)))
  util.set_buf_lines(view_buf, vim.api.nvim_buf_get_lines(s.src_buf, 0, -1, false))
  s.last_tick = vim.api.nvim_buf_get_changedtick(s.src_buf)
  s.view_buf = view_buf

  local prev_win = vim.api.nvim_get_current_win()
  if vim.api.nvim_win_get_buf(prev_win) == s.src_buf then
    s.src_win = prev_win
  else
    local found = vim.fn.win_findbuf(s.src_buf)[1]
    s.src_win = found or prev_win
  end

  local split_cmd
  if s.position == "below" then
    split_cmd = ("botright %dsplit"):format(config.resolve_dim(cfg.split.height, math.max(8, vim.o.lines - 4), 6))
  else
    split_cmd = ("botright vertical %dsplit"):format(config.resolve_dim(cfg.split.width, math.max(24, vim.o.columns - 4), 24))
  end
  vim.cmd(split_cmd)
  local view_win = vim.api.nvim_get_current_win()
  vim.api.nvim_win_set_buf(view_win, view_buf)
  util.configure_viewer_win(view_win, false)
  vim.wo[view_win].conceallevel = 2
  vim.wo[view_win].concealcursor = "nvic"
  vim.wo[view_win].wrap = true
  vim.wo[view_win].linebreak = true
  vim.wo[view_win].scrolloff = 0
  s.view_win = view_win

  attach_treesitter(view_buf, s.src_buf)
  update_winbar(s)

  local function switch_to_inline()
    local src = s.src_buf
    local swin = s.src_win
    M.close(src)
    if swin and vim.api.nvim_win_is_valid(swin) then
      vim.api.nvim_set_current_win(swin)
    end
    if inline.enable(src) then
      vim.notify("ltx mode: inline", vim.log.levels.INFO)
    end
  end

  local function toggle_position()
    local next_pos = s.position == "right" and "below" or "right"
    local src = s.src_buf
    local swin = s.src_win
    M.close(src)
    if swin and vim.api.nvim_win_is_valid(swin) then
      vim.api.nvim_set_current_win(swin)
    end
    M.open(src, { position = next_pos, focus = true })
  end

  vim.keymap.set("n", "q", function() M.close(s.src_buf) end, { buffer = view_buf, silent = true, desc = "Close ltx side-by-side" })
  vim.keymap.set("n", "i", switch_to_inline, { buffer = view_buf, silent = true, desc = "Switch to inline rendering" })
  vim.keymap.set("n", "m", switch_to_inline, { buffer = view_buf, silent = true, desc = "Switch to inline rendering" })
  vim.keymap.set("n", "s", toggle_position, { buffer = view_buf, silent = true, desc = "Toggle right/below split position" })
  vim.keymap.set("n", "r", function() sync_and_refresh(s, true) end, { buffer = view_buf, silent = true, desc = "Refresh side-by-side view" })
  vim.keymap.set("n", "<CR>", function()
    if s.src_win and vim.api.nvim_win_is_valid(s.src_win) then
      vim.api.nvim_set_current_win(s.src_win)
    end
  end, { buffer = view_buf, silent = true, desc = "Focus source buffer" })

  inline.attach_mirrored(view_buf, s.src_buf, {
    card = cfg.split.card,
    max_width = cfg.split.max_width,
    max_height = cfg.split.max_height,
    debounce_ms = cfg.split.debounce_ms,
  })
  sync_scroll(s)
end

---@param s LtxSplitState
local function attach_autocmds(s)
  local group = s.group
  vim.api.nvim_create_autocmd({ "TextChanged", "TextChangedI", "BufWritePost" }, {
    group = group,
    buffer = s.src_buf,
    callback = function()
      schedule_sync(s)
    end,
  })
  vim.api.nvim_create_autocmd({ "CursorMoved", "CursorMovedI" }, {
    group = group,
    buffer = s.src_buf,
    callback = function()
      sync_scroll(s)
    end,
  })
  vim.api.nvim_create_autocmd("WinScrolled", {
    group = group,
    buffer = s.src_buf,
    callback = function()
      sync_scroll(s)
      if vim.api.nvim_buf_is_valid(s.src_buf) and vim.api.nvim_buf_line_count(s.src_buf) > inline_state.EAGER_MAX_LINES then
        schedule_sync(s, 80)
      end
    end,
  })
  if s.view_buf then
    vim.api.nvim_create_autocmd("WinScrolled", {
      group = group,
      buffer = s.view_buf,
      callback = function()
        if vim.api.nvim_buf_is_valid(s.src_buf) and vim.api.nvim_buf_line_count(s.src_buf) > inline_state.EAGER_MAX_LINES then
          schedule_sync(s, 80)
        end
      end,
    })
  end
  vim.api.nvim_create_autocmd({ "WinResized", "VimResized" }, {
    group = group,
    callback = function()
      if splits[s.src_buf] == s then
        schedule_sync(s, 60)
      end
    end,
  })
  vim.api.nvim_create_autocmd("User", {
    group = group,
    pattern = "LtxTermSizeReady",
    callback = function()
      if splits[s.src_buf] == s then
        schedule_sync(s, 10)
      end
    end,
  })
  vim.api.nvim_create_autocmd("BufEnter", {
    group = group,
    buffer = s.src_buf,
    callback = function()
      local win = vim.api.nvim_get_current_win()
      if win ~= s.view_win then
        s.src_win = win
      end
    end,
  })
  if s.view_win then
    vim.api.nvim_create_autocmd("WinClosed", {
      group = group,
      pattern = tostring(s.view_win),
      once = true,
      callback = function()
        if not s.closing then
          M.close(s.src_buf)
        end
      end,
    })
  end
  vim.api.nvim_create_autocmd({ "BufWipeout", "BufDelete" }, {
    group = group,
    buffer = s.src_buf,
    once = true,
    callback = function()
      M.close(s.src_buf)
    end,
  })
end

---@param src_buf? integer
---@param opts? { position?: "right"|"below", focus?: boolean }
---@return boolean
function M.open(src_buf, opts)
  opts = opts or {}
  src_buf = M.resolve_src_buf(src_buf)
  if not vim.api.nvim_buf_is_valid(src_buf) then
    return false
  end
  local e = display.env()
  if not e.placeholders then
    vim.notify(
      ("ltx.nvim: side-by-side mode requires Kitty Unicode placeholders (detected: %s)"):format(e.name),
      vim.log.levels.WARN
    )
    return false
  end

  local cfg = config.get()
  local pos = (opts.position == "below" or opts.position == "right") and opts.position or (cfg.split.position or "right")

  -- Keep inline and side-by-side mutually exclusive per buffer
  if inline.is_enabled(src_buf) then
    inline.disable(src_buf)
  end

  local existing = splits[src_buf]
  if existing then
    if existing.position ~= pos then
      M.close(src_buf)
    else
      if opts.focus and existing.view_win and vim.api.nvim_win_is_valid(existing.view_win) then
        vim.api.nvim_set_current_win(existing.view_win)
      end
      sync_and_refresh(existing, true)
      return true
    end
  end

  local prev_win = vim.api.nvim_get_current_win()
  local group = vim.api.nvim_create_augroup("ltx.split." .. src_buf, { clear = true })
  local s = {
    src_buf = src_buf,
    src_win = nil,
    view_buf = nil,
    view_win = nil,
    position = pos,
    group = group,
    timer = nil,
    last_tick = -1,
    diagrams = {},
    diagrams_tick = -1,
    active_diagram = nil,
    syncing = false,
    closing = false,
  }
  local ok, err = pcall(open_view_win, s)
  if not ok then
    pcall(vim.api.nvim_del_augroup_by_id, group)
    if s.view_buf and vim.api.nvim_buf_is_valid(s.view_buf) then
      inline.disable(s.view_buf)
      pcall(vim.api.nvim_buf_delete, s.view_buf, { force = true })
    end
    if s.view_win and vim.api.nvim_win_is_valid(s.view_win) then
      pcall(vim.api.nvim_win_close, s.view_win, true)
    end
    vim.notify("ltx.nvim: failed to open side-by-side split: " .. tostring(err), vim.log.levels.ERROR)
    return false
  end
  splits[src_buf] = s
  if s.view_buf then
    view_to_src[s.view_buf] = src_buf
  end
  attach_autocmds(s)
  if not opts.focus and vim.api.nvim_win_is_valid(prev_win) then
    vim.api.nvim_set_current_win(prev_win)
  end
  return true
end

---@param src_buf? integer
function M.close(src_buf)
  src_buf = M.resolve_src_buf(src_buf)
  local s = splits[src_buf]
  if not s then
    return
  end
  splits[src_buf] = nil
  if s.view_buf then
    view_to_src[s.view_buf] = nil
  end
  s.closing = true
  util.close_timer(s.timer)
  s.timer = nil
  pcall(vim.api.nvim_del_augroup_by_id, s.group)
  if s.view_buf and vim.api.nvim_buf_is_valid(s.view_buf) then
    inline.disable(s.view_buf)
  end
  if s.view_win and vim.api.nvim_win_is_valid(s.view_win) then
    pcall(vim.api.nvim_win_close, s.view_win, true)
  end
  if s.view_buf and vim.api.nvim_buf_is_valid(s.view_buf) then
    pcall(vim.api.nvim_buf_delete, s.view_buf, { force = true })
  end
  s.closing = false
end

function M.close_all()
  for _, src_buf in ipairs(vim.tbl_keys(splits)) do
    M.close(src_buf)
  end
end

---@param src_buf? integer
---@param opts? { position?: "right"|"below", focus?: boolean }
---@return boolean enabled
function M.toggle(src_buf, opts)
  src_buf = M.resolve_src_buf(src_buf)
  if splits[src_buf] then
    M.close(src_buf)
    return false
  end
  return M.open(src_buf, opts)
end

---@param src_buf? integer
---@return boolean
function M.is_enabled(src_buf)
  return splits[M.resolve_src_buf(src_buf)] ~= nil
end

return M
