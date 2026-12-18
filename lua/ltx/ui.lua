local client = require("ltx.client")
local config = require("ltx.config")
local display = require("ltx.display")

local uv = vim.uv or vim.loop

local M = {}

---@class LtxRenderEntry
---@field path string
---@field title? string
---@field kind? "latex"|"tikz"|"image"
---@field width? integer
---@field height? integer
---@field dpi? integer
---@field source? string
---@field timestamp? number
---@field pid? integer

local preview = {
  buf = nil, ---@type integer?
  win = nil, ---@type integer?
  placement = nil, ---@type LtxPlacement?
  pinned = false,
  augroup = nil, ---@type integer?
  info = nil, ---@type LtxRenderEntry?
  load_timer = nil, ---@type uv.uv_timer_t?
  seq = 0,
}

local watch = {
  active = false,
  background = false,
  fs = nil, ---@type uv.uv_fs_event_t?
  timer = nil, ---@type uv.uv_timer_t?
  buf = nil, ---@type integer?
  win = nil, ---@type integer?
  placement = nil, ---@type LtxPlacement?
  layout = "split", ---@type "split"|"float"
  entries = {}, ---@type LtxRenderEntry[]
  index = 1,
  last_seen_sig = nil, ---@type string?
  augroup = nil, ---@type integer?
  closing = false,
}

local session_meta = {} ---@type table<string, LtxRenderEntry>

local function close_timer(t)
  if t and not t:is_closing() then
    pcall(function()
      t:stop()
      t:close()
    end)
  end
end

---@param win integer
---@param is_float boolean
local function configure_viewer_win(win, is_float)
  local wo = vim.wo[win]
  wo.number = false
  wo.relativenumber = false
  wo.cursorline = false
  wo.cursorcolumn = false
  wo.signcolumn = "no"
  wo.foldcolumn = "0"
  wo.colorcolumn = ""
  wo.wrap = false
  wo.spell = false
  wo.list = false
  wo.statuscolumn = ""
  if is_float then
    wo.winblend = 0
  end
  pcall(function()
    wo.winfixbuf = true
  end)
end

---@param buf integer
---@param lines string[]
local function set_buf_lines(buf, lines)
  if not vim.api.nvim_buf_is_valid(buf) then
    return
  end
  vim.bo[buf].modifiable = true
  vim.api.nvim_buf_set_lines(buf, 0, -1, false, lines)
  vim.bo[buf].modifiable = false
  vim.bo[buf].modified = false
end

---@param path string
local function yank_path(path)
  if not path or path == "" then
    return
  end
  pcall(vim.fn.setreg, '"', path)
  pcall(vim.fn.setreg, "+", path)
  vim.notify("Copied path: " .. path, vim.log.levels.INFO)
end

---@param path string
---@return table?
local function read_json(path)
  local fd = io.open(path, "r")
  if not fd then
    return nil
  end
  local raw = fd:read("*a")
  fd:close()
  if not raw or raw == "" then
    return nil
  end
  local ok, data = pcall(vim.json.decode, raw)
  if not ok or type(data) ~= "table" then
    return nil
  end
  return data
end

---@param entry LtxRenderEntry
function M.record_session(entry)
  if entry and entry.path then
    session_meta[entry.path] = entry
  end
end

---@param render_dir? string
---@return LtxRenderEntry[]
function M.list_history(render_dir)
  local dir = render_dir or config.get().render_dir
  local entries = {} ---@type LtxRenderEntry[]
  local seen = {} ---@type table<string, boolean>

  local hist = read_json(dir .. "/history.json")
  if type(hist) == "table" then
    for _, item in ipairs(hist) do
      if type(item) == "table" and type(item.path) == "string" and not seen[item.path] then
        local st = uv.fs_stat(item.path)
        if st and st.type == "file" then
          seen[item.path] = true
          entries[#entries + 1] = {
            path = item.path,
            title = type(item.title) == "string" and item.title or vim.fs.basename(item.path),
            kind = item.kind == "tikz" and "tikz" or "latex",
            width = tonumber(item.width),
            height = tonumber(item.height),
            dpi = tonumber(item.dpi),
            source = type(item.source) == "string" and item.source or nil,
            timestamp = tonumber(item.timestamp) or (st.mtime and st.mtime.sec) or 0,
            pid = tonumber(item.pid),
          }
        end
      end
    end
  end

  local extra = {} ---@type LtxRenderEntry[]
  local handle = uv.fs_scandir(dir)
  if handle then
    while true do
      local name, ftype = uv.fs_scandir_next(handle)
      if not name then
        break
      end
      if (ftype == "file" or ftype == "link") and not name:find("^%.") and name:lower():match("%.png$") then
        local full = vim.fs.normalize(dir .. "/" .. name)
        if not seen[full] then
          local st = uv.fs_stat(full)
          if st and st.type == "file" then
            local meta = session_meta[full]
            local ts = (st.mtime and (st.mtime.sec + (st.mtime.nsec or 0) / 1e9)) or 0
            extra[#extra + 1] = {
              path = full,
              title = (meta and meta.title) or name,
              kind = (meta and meta.kind) or "latex",
              width = meta and meta.width or nil,
              height = meta and meta.height or nil,
              dpi = meta and meta.dpi or nil,
              source = meta and meta.source or nil,
              timestamp = (meta and meta.timestamp) or ts,
              pid = meta and meta.pid or nil,
            }
          end
        end
      end
    end
  end

  vim.list_extend(entries, extra)

  -- Also check latest.json in case history.json was absent or stale
  local latest = read_json(dir .. "/latest.json")
  if type(latest) == "table" and type(latest.path) == "string" then
    local st = uv.fs_stat(latest.path)
    if st and st.type == "file" then
      local lts = tonumber(latest.timestamp) or (st.mtime and st.mtime.sec) or 0
      local found_idx = nil
      for idx, item in ipairs(entries) do
        if item.path == latest.path then
          found_idx = idx
          break
        end
      end
      if found_idx then
        local cur = entries[found_idx]
        if lts >= (cur.timestamp or 0) then
          cur.timestamp = lts
          if type(latest.title) == "string" and latest.title ~= "" then
            cur.title = latest.title
          end
          if latest.kind == "tikz" or latest.kind == "latex" then
            cur.kind = latest.kind
          end
          cur.width = tonumber(latest.width) or cur.width
          cur.height = tonumber(latest.height) or cur.height
          cur.dpi = tonumber(latest.dpi) or cur.dpi
          if type(latest.source) == "string" then
            cur.source = latest.source
          end
          cur.pid = tonumber(latest.pid) or cur.pid
        end
      else
        entries[#entries + 1] = {
          path = latest.path,
          title = type(latest.title) == "string" and latest.title or vim.fs.basename(latest.path),
          kind = latest.kind == "tikz" and "tikz" or "latex",
          width = tonumber(latest.width),
          height = tonumber(latest.height),
          dpi = tonumber(latest.dpi),
          source = type(latest.source) == "string" and latest.source or nil,
          timestamp = lts,
          pid = tonumber(latest.pid),
        }
      end
    end
  end

  table.sort(entries, function(a, b)
    return (a.timestamp or 0) > (b.timestamp or 0)
  end)

  return entries
end

---@param buf integer
---@param placement_ref { placement: LtxPlacement? }
---@param entry LtxRenderEntry
---@param max_cols integer
---@param max_rows integer
---@param opts? { center_in_win?: boolean, win_cols?: integer, win_rows?: integer, pixel_scale?: number }
---@return integer cols, integer rows
local function render_entry_in_buf(buf, placement_ref, entry, max_cols, max_rows, opts)
  opts = opts or {}
  if placement_ref.placement then
    placement_ref.placement:close()
    placement_ref.placement = nil
  end
  display.clear_buffer(buf)

  local e = display.env()
  local px_w, px_h = entry.width, entry.height
  if not px_w or not px_h then
    px_w, px_h = display.png_dim(entry.path)
  end

  if not e.supported or not px_w or not px_h then
    local reason = not e.supported and ("Kitty graphics unavailable (%s)"):format(
      not vim.o.termguicolors and "enable termguicolors" or e.name
    ) or "Unable to read PNG dimensions"
    local lines = {
      " " .. (entry.title or vim.fs.basename(entry.path)),
      " " .. reason,
      " File: " .. entry.path,
      " View: kitten icat " .. vim.fn.shellescape(entry.path),
    }
    set_buf_lines(buf, lines)
    local w = 24
    for _, l in ipairs(lines) do
      w = math.max(w, vim.fn.strdisplaywidth(l) + 1)
    end
    return math.min(max_cols, w), math.min(max_rows, #lines)
  end

  local cols, rows = display.fit_cells(px_w, px_h, max_cols, max_rows, opts.pixel_scale or 1.0)
  local pad_left, pad_top = 0, 0
  if opts.center_in_win then
    local wc = opts.win_cols or max_cols
    local wr = opts.win_rows or max_rows
    pad_left = math.max(0, math.floor((wc - cols) / 2))
    pad_top = math.max(0, math.floor((wr - rows) / 2))
  end

  local p, err = display.place(buf, entry.path, {
    mode = "buffer",
    cols = cols,
    rows = rows,
    pad_left = pad_left,
    pad_top = pad_top,
  })
  if not p then
    local lines = { " Failed to display image: " .. tostring(err), " File: " .. entry.path }
    set_buf_lines(buf, lines)
    return math.min(max_cols, 60), #lines
  end
  placement_ref.placement = p
  return cols, rows
end

-- ---------------------------------------------------------------------------
-- Floating preview window
-- ---------------------------------------------------------------------------

local function cancel_load_timer()
  close_timer(preview.load_timer)
  preview.load_timer = nil
end

function M.close_preview()
  cancel_load_timer()
  if preview.augroup then
    pcall(vim.api.nvim_del_augroup_by_id, preview.augroup)
    preview.augroup = nil
  end
  if preview.placement then
    preview.placement:close()
    preview.placement = nil
  end
  if preview.win and vim.api.nvim_win_is_valid(preview.win) then
    pcall(vim.api.nvim_win_close, preview.win, true)
  end
  if preview.buf and vim.api.nvim_buf_is_valid(preview.buf) then
    pcall(vim.api.nvim_buf_delete, preview.buf, { force = true })
  end
  preview.buf = nil
  preview.win = nil
  preview.info = nil
  preview.pinned = false
end

local function update_preview_chrome()
  if not preview.win or not vim.api.nvim_win_is_valid(preview.win) or not preview.info then
    return
  end
  local label = preview.info.title or vim.fs.basename(preview.info.path)
  local dims = (preview.info.width and preview.info.height)
      and (" (%dx%d)"):format(preview.info.width, preview.info.height)
    or ""
  local pin_tag = preview.pinned and " [pinned]" or ""
  local pin_hint = preview.pinned and "[p] unpin" or "[p] pin"
  local w = vim.api.nvim_win_get_width(preview.win)
  local footer = w >= 30 and (" [q] close  %s  [y] yank "):format(pin_hint) or " [q] [p] [y] "
  pcall(vim.api.nvim_win_set_config, preview.win, {
    title = (" ltx · %s%s%s "):format(label, dims, pin_tag),
    title_pos = "center",
    footer = footer,
    footer_pos = "center",
  })
end

local function install_preview_autocmds()
  if preview.augroup then
    pcall(vim.api.nvim_del_augroup_by_id, preview.augroup)
    preview.augroup = nil
  end
  preview.augroup = vim.api.nvim_create_augroup("ltx.preview", { clear = true })
  if not preview.pinned then
    local events = config.get().preview.close_events
    if events and #events > 0 then
      vim.api.nvim_create_autocmd(events, {
        group = preview.augroup,
        callback = function(ev)
          if not preview.win or not vim.api.nvim_win_is_valid(preview.win) then
            return true
          end
          if ev.event == "BufLeave" then
            vim.schedule(function()
              if preview.win and vim.api.nvim_win_is_valid(preview.win) then
                if vim.api.nvim_get_current_win() ~= preview.win then
                  M.close_preview()
                end
              end
            end)
            return
          end
          if vim.api.nvim_get_current_win() == preview.win then
            return
          end
          M.close_preview()
        end,
      })
    end
  end
end

---@param title? string
---@return integer seq
function M.begin_loading(title)
  preview.seq = preview.seq + 1
  local seq = preview.seq
  cancel_load_timer()
  local timer = uv.new_timer()
  preview.load_timer = timer
  if timer then
    timer:start(180, 0, function()
      close_timer(timer)
      if preview.load_timer == timer then
        preview.load_timer = nil
      end
      vim.schedule(function()
        if preview.seq ~= seq then
          return
        end
        if preview.win and vim.api.nvim_win_is_valid(preview.win) and preview.info then
          return
        end
        local msg = (" Rendering %s… "):format(title or "LaTeX")
        local buf = vim.api.nvim_create_buf(false, true)
        vim.bo[buf].bufhidden = "wipe"
        vim.bo[buf].buftype = "nofile"
        vim.bo[buf].swapfile = false
        set_buf_lines(buf, { msg })
        local w = math.max(20, #msg + 2)
        local win = vim.api.nvim_open_win(buf, false, {
          relative = "cursor",
          row = 1,
          col = 0,
          width = w,
          height = 1,
          style = "minimal",
          border = config.get().border,
          focusable = false,
          zindex = 60,
        })
        configure_viewer_win(win, true)
        preview.buf = buf
        preview.win = win
      end)
    end)
  end
  return seq
end

---@param seq integer
---@return boolean
function M.is_current_seq(seq)
  return preview.seq == seq
end

---@param seq integer
function M.cancel_loading(seq)
  if preview.seq ~= seq then
    return
  end
  cancel_load_timer()
  if preview.win and vim.api.nvim_win_is_valid(preview.win) and not preview.info then
    M.close_preview()
  end
end

---@param entry LtxRenderEntry
---@param opts? { pin?: boolean, center?: boolean, enter?: boolean, pixel_scale?: number, seq?: integer }
function M.show_preview(entry, opts)
  opts = opts or {}
  if opts.seq and opts.seq ~= preview.seq then
    return
  end
  M.close_preview()
  M.record_session(entry)

  local cfg = config.get()
  local usable_cols = math.max(20, vim.o.columns - 4)
  local usable_lines = math.max(6, vim.o.lines - vim.o.cmdheight - 4)
  local max_cols = config.resolve_dim(cfg.preview.max_width, usable_cols, 12)
  local max_rows = config.resolve_dim(cfg.preview.max_height, usable_lines, 3)

  local buf = vim.api.nvim_create_buf(false, true)
  vim.bo[buf].bufhidden = "wipe"
  vim.bo[buf].buftype = "nofile"
  vim.bo[buf].swapfile = false
  vim.bo[buf].filetype = "ltx_preview"

  if not entry.width or not entry.height then
    local w, h = display.png_dim(entry.path)
    entry.width = entry.width or w
    entry.height = entry.height or h
  end

  local cols, rows = render_entry_in_buf(buf, preview, entry, max_cols, max_rows, {
    pixel_scale = opts.pixel_scale,
  })
  local win_w = math.max(18, cols)
  local win_h = math.max(1, rows)

  local win_cfg ---@type vim.api.keyset.win_config
  local use_center = opts.center or (win_w > usable_cols * 0.65 and win_h > usable_lines * 0.5)
  if use_center then
    win_cfg = {
      relative = "editor",
      row = math.max(1, math.floor((vim.o.lines - vim.o.cmdheight - win_h - 2) / 2)),
      col = math.max(1, math.floor((vim.o.columns - win_w - 2) / 2)),
      width = win_w,
      height = win_h,
      style = "minimal",
      border = cfg.border,
      zindex = 60,
    }
  else
    local cur_row = vim.fn.screenrow()
    local cur_col = vim.fn.screencol()
    local below = vim.o.lines - vim.o.cmdheight - cur_row - 1
    local above = cur_row - 2
    local row = cur_row
    if below >= win_h + 2 then
      row = cur_row
    elseif above >= win_h + 2 then
      row = cur_row - win_h - 3
    else
      row = math.max(1, math.floor((vim.o.lines - vim.o.cmdheight - win_h - 2) / 2))
    end
    local col = cur_col - 1
    if col + win_w + 2 > vim.o.columns then
      col = math.max(0, vim.o.columns - win_w - 2)
    end
    win_cfg = {
      relative = "editor",
      row = math.max(0, row),
      col = math.max(0, col),
      width = win_w,
      height = win_h,
      style = "minimal",
      border = cfg.border,
      zindex = 60,
    }
  end

  local pinned = opts.pin ~= nil and opts.pin or cfg.preview.pin
  local enter = opts.enter == true
  local win = vim.api.nvim_open_win(buf, enter, win_cfg)
  configure_viewer_win(win, true)

  preview.buf = buf
  preview.win = win
  preview.info = entry
  preview.pinned = pinned

  vim.keymap.set("n", "q", M.close_preview, { buffer = buf, silent = true, desc = "Close ltx preview" })
  vim.keymap.set("n", "<Esc>", M.close_preview, { buffer = buf, silent = true, desc = "Close ltx preview" })
  vim.keymap.set("n", "y", function()
    if preview.info then
      yank_path(preview.info.path)
    end
  end, { buffer = buf, silent = true, desc = "Yank rendered PNG path" })
  vim.keymap.set("n", "p", function()
    preview.pinned = not preview.pinned
    install_preview_autocmds()
    update_preview_chrome()
  end, { buffer = buf, silent = true, desc = "Toggle pin on ltx preview" })

  update_preview_chrome()
  install_preview_autocmds()
end

-- ---------------------------------------------------------------------------
-- Live MCP watch window (~/.cache/ltx/renders/)
-- ---------------------------------------------------------------------------

local function watch_float_config(win_w, win_h)
  local cfg = config.get()
  local anchor = cfg.watch.float_anchor or "NE"
  local top = anchor:sub(1, 1) == "N"
  local left = anchor:sub(2, 2) == "W"
  local row = top and 1 or math.max(1, vim.o.lines - vim.o.cmdheight - win_h - 3)
  local col = left and 1 or math.max(1, vim.o.columns - win_w - 3)
  return {
    relative = "editor",
    row = row,
    col = col,
    width = win_w,
    height = win_h,
    style = "minimal",
    border = cfg.border,
    zindex = 45,
  }
end

local function watch_update_chrome()
  if not watch.win or not vim.api.nvim_win_is_valid(watch.win) then
    return
  end
  local entry = watch.entries[watch.index]
  local total = #watch.entries
  local title
  if entry then
    local label = entry.title or vim.fs.basename(entry.path)
    local dims = (entry.width and entry.height) and (" %dx%d"):format(entry.width, entry.height) or ""
    title = ("ltx watch [%d/%d] %s%s"):format(watch.index, total, label, dims)
  else
    title = "ltx watch (waiting for renders…)"
  end
  if watch.layout == "float" then
    pcall(vim.api.nvim_win_set_config, watch.win, {
      title = " " .. title .. " ",
      title_pos = "center",
      footer = " [[]/[]] nav  [s] split  [y] yank  [q] quit ",
      footer_pos = "center",
    })
  else
    pcall(function()
      vim.wo[watch.win].winbar = " %#Title#" .. title:gsub("%%", "%%%%") .. "%*  %#Comment#[ / ] nav · s float · q quit%*"
    end)
  end
end

local function watch_redraw()
  if not watch.buf or not vim.api.nvim_buf_is_valid(watch.buf) then
    return
  end
  if not watch.win or not vim.api.nvim_win_is_valid(watch.win) then
    return
  end
  local cfg = config.get()
  local entry = watch.entries[watch.index]
  if not entry then
    if watch.placement then
      watch.placement:close()
      watch.placement = nil
    end
    display.clear_buffer(watch.buf)
    set_buf_lines(watch.buf, {
      "",
      "  Waiting for ltx MCP renders in:",
      "  " .. cfg.render_dir,
      "",
      "  Trigger render_latex or render_tikz from your MCP client",
      "  (e.g. Antigravity CLI) or run :Ltx in another buffer.",
    })
    watch_update_chrome()
    return
  end

  if not entry.width or not entry.height then
    local w, h = display.png_dim(entry.path)
    entry.width = entry.width or w
    entry.height = entry.height or h
  end

  if watch.layout == "float" then
    local max_cols = config.resolve_dim(cfg.watch.width, math.max(20, vim.o.columns - 6), 24)
    local max_rows = config.resolve_dim(cfg.watch.height, math.max(6, vim.o.lines - vim.o.cmdheight - 6), 5)
    local cols, rows = render_entry_in_buf(watch.buf, watch, entry, max_cols, max_rows, {
      pixel_scale = cfg.scale,
    })
    local win_w = math.max(28, cols)
    local win_h = math.max(3, rows)
    pcall(vim.api.nvim_win_set_config, watch.win, watch_float_config(win_w, win_h))
  else
    local win_w = math.max(10, vim.api.nvim_win_get_width(watch.win))
    local win_h = math.max(3, vim.api.nvim_win_get_height(watch.win) - 1)
    render_entry_in_buf(watch.buf, watch, entry, win_w, win_h, {
      center_in_win = true,
      win_cols = win_w,
      win_rows = win_h,
      pixel_scale = cfg.scale,
    })
  end
  watch_update_chrome()
end

local function watch_open_window(focus)
  if watch.win and vim.api.nvim_win_is_valid(watch.win) then
    if focus then
      vim.api.nvim_set_current_win(watch.win)
    end
    return
  end
  local cfg = config.get()
  local prev_win = vim.api.nvim_get_current_win()

  if not watch.buf or not vim.api.nvim_buf_is_valid(watch.buf) then
    local buf = vim.api.nvim_create_buf(false, true)
    vim.bo[buf].bufhidden = "wipe"
    vim.bo[buf].buftype = "nofile"
    vim.bo[buf].swapfile = false
    vim.bo[buf].buflisted = false
    vim.bo[buf].filetype = "ltx_watch"
    pcall(vim.api.nvim_buf_set_name, buf, "ltx://watch")
    watch.buf = buf

    local function nav(delta)
      if #watch.entries == 0 then
        return
      end
      watch.index = math.max(1, math.min(#watch.entries, watch.index + delta))
      watch_redraw()
    end

    vim.keymap.set("n", "q", M.watch_stop, { buffer = buf, silent = true, desc = "Close ltx watch" })
    vim.keymap.set("n", "[", function() nav(1) end, { buffer = buf, silent = true, desc = "Older render" })
    vim.keymap.set("n", "k", function() nav(1) end, { buffer = buf, silent = true, desc = "Older render" })
    vim.keymap.set("n", "]", function() nav(-1) end, { buffer = buf, silent = true, desc = "Newer render" })
    vim.keymap.set("n", "j", function() nav(-1) end, { buffer = buf, silent = true, desc = "Newer render" })
    vim.keymap.set("n", "g", function()
      watch.entries = M.list_history()
      watch.index = 1
      watch_redraw()
    end, { buffer = buf, silent = true, desc = "Jump to latest render" })
    vim.keymap.set("n", "r", function()
      watch.entries = M.list_history()
      watch.index = math.min(watch.index, math.max(1, #watch.entries))
      watch_redraw()
    end, { buffer = buf, silent = true, desc = "Refresh ltx watch" })
    vim.keymap.set("n", "y", function()
      local entry = watch.entries[watch.index]
      if entry then
        yank_path(entry.path)
      end
    end, { buffer = buf, silent = true, desc = "Yank rendered PNG path" })
    vim.keymap.set("n", "<CR>", function()
      local entry = watch.entries[watch.index]
      if entry then
        M.show_preview(vim.deepcopy(entry), { center = true, pin = true, enter = true, pixel_scale = cfg.scale })
      end
    end, { buffer = buf, silent = true, desc = "Open centered preview" })
    vim.keymap.set("n", "s", function()
      local next_layout = watch.layout == "split" and "float" or "split"
      watch.closing = true
      if watch.placement then
        watch.placement:close()
        watch.placement = nil
      end
      if watch.win and vim.api.nvim_win_is_valid(watch.win) then
        local closed = pcall(vim.api.nvim_win_close, watch.win, true)
        if not closed and vim.api.nvim_win_is_valid(watch.win) then
          watch.closing = false
          vim.notify("ltx.nvim: cannot close the only window to toggle layout", vim.log.levels.WARN)
          return
        end
      end
      watch.win = nil
      watch.buf = nil
      watch.closing = false
      watch.layout = next_layout
      watch_open_window(true)
      watch_redraw()
    end, { buffer = buf, silent = true, desc = "Toggle split/float layout" })
  end

  local win ---@type integer
  if watch.layout == "float" then
    local w = config.resolve_dim(cfg.watch.width, math.max(20, vim.o.columns - 6), 30)
    local h = config.resolve_dim(cfg.watch.height, math.max(6, vim.o.lines - vim.o.cmdheight - 6), 6)
    win = vim.api.nvim_open_win(watch.buf, focus == true, watch_float_config(w, h))
    configure_viewer_win(win, true)
  else
    local split_cmd
    if cfg.watch.position == "below" then
      local h = config.resolve_dim(cfg.watch.height, math.max(6, vim.o.lines - 4), 6)
      split_cmd = ("botright %dsplit"):format(h)
    else
      local w = config.resolve_dim(cfg.watch.width, math.max(20, vim.o.columns - 4), 28)
      split_cmd = ("botright vertical %dsplit"):format(w)
    end
    vim.cmd(split_cmd)
    win = vim.api.nvim_get_current_win()
    vim.api.nvim_win_set_buf(win, watch.buf)
    configure_viewer_win(win, false)
    if not focus and vim.api.nvim_win_is_valid(prev_win) then
      vim.api.nvim_set_current_win(prev_win)
    end
  end
  watch.win = win

  if watch.augroup then
    pcall(vim.api.nvim_del_augroup_by_id, watch.augroup)
  end
  watch.augroup = vim.api.nvim_create_augroup("ltx.watch", { clear = true })
  vim.api.nvim_create_autocmd({ "WinResized", "VimResized" }, {
    group = watch.augroup,
    callback = function()
      vim.schedule(watch_redraw)
    end,
  })
  vim.api.nvim_create_autocmd("User", {
    group = watch.augroup,
    pattern = "LtxTermSizeReady",
    callback = function()
      vim.schedule(watch_redraw)
    end,
  })
  vim.api.nvim_create_autocmd("WinClosed", {
    group = watch.augroup,
    pattern = tostring(win),
    once = true,
    callback = function()
      if watch.closing then
        return
      end
      watch.win = nil
      if not watch.background then
        M.watch_stop()
      end
    end,
  })
end

---@return string?
local function compute_latest_sig()
  local dir = config.get().render_dir
  local latest_path = dir .. "/latest.json"
  local lst = uv.fs_stat(latest_path)
  if lst then
    local data = read_json(latest_path)
    if type(data) == "table" and type(data.path) == "string" then
      if config.get().watch.ignore_self and data.pid and data.pid == client.pid() then
        return watch.last_seen_sig
      end
      return ("latest:%s:%s"):format(data.path, tostring(data.timestamp or (lst.mtime and lst.mtime.sec) or 0))
    end
  end
  local entries = M.list_history(dir)
  if #entries > 0 then
    local top = entries[1]
    if config.get().watch.ignore_self and top.pid and top.pid == client.pid() then
      return watch.last_seen_sig
    end
    return ("png:%s:%s"):format(top.path, tostring(top.timestamp or 0))
  end
  return nil
end

local function on_watch_event()
  if not watch.active then
    return
  end
  local sig = compute_latest_sig()
  if sig == watch.last_seen_sig then
    return
  end
  watch.last_seen_sig = sig
  watch.entries = M.list_history()
  watch.index = 1
  if not watch.win or not vim.api.nvim_win_is_valid(watch.win) then
    if watch.background then
      watch_open_window(false)
    else
      return
    end
  end
  watch_redraw()
end

---@param opts? { layout?: "split"|"float", background?: boolean, focus?: boolean }
function M.watch_start(opts)
  opts = opts or {}
  local cfg = config.get()
  local dir = cfg.render_dir
  vim.fn.mkdir(dir, "p")

  watch.layout = opts.layout or cfg.watch.layout or "split"
  watch.background = opts.background == true

  if not watch.active then
    local fs = uv.new_fs_event()
    if not fs then
      vim.notify("ltx.nvim: failed to initialize filesystem watcher", vim.log.levels.ERROR)
      return
    end
    local ok, err = fs:start(dir, {}, function(ferr, fname)
      if ferr then
        return
      end
      if type(fname) == "string" and fname:find("^%.") then
        return
      end
      if type(fname) == "string" and fname ~= "latest.json" and not fname:lower():match("%.png$") then
        return
      end
      close_timer(watch.timer)
      local t = uv.new_timer()
      watch.timer = t
      if t then
        t:start(cfg.watch.debounce_ms or 60, 0, function()
          close_timer(t)
          if watch.timer == t then
            watch.timer = nil
          end
          vim.schedule(on_watch_event)
        end)
      end
    end)
    if not ok then
      pcall(function()
        fs:close()
      end)
      vim.notify("ltx.nvim: cannot watch " .. dir .. ": " .. tostring(err), vim.log.levels.ERROR)
      return
    end
    watch.fs = fs
    watch.active = true
    vim.api.nvim_create_autocmd("VimLeavePre", {
      group = vim.api.nvim_create_augroup("ltx.watch.leave", { clear = true }),
      once = true,
      callback = function()
        M.watch_stop()
      end,
    })
  end

  watch.entries = M.list_history(dir)
  watch.index = 1
  watch.last_seen_sig = compute_latest_sig()

  if not watch.background then
    watch_open_window(opts.focus == true)
    watch_redraw()
  end
end

function M.watch_stop()
  watch.active = false
  watch.background = false
  close_timer(watch.timer)
  watch.timer = nil
  if watch.fs and not watch.fs:is_closing() then
    pcall(function()
      watch.fs:stop()
      watch.fs:close()
    end)
  end
  watch.fs = nil
  if watch.augroup then
    pcall(vim.api.nvim_del_augroup_by_id, watch.augroup)
    watch.augroup = nil
  end
  if watch.placement then
    watch.placement:close()
    watch.placement = nil
  end
  watch.closing = true
  if watch.win and vim.api.nvim_win_is_valid(watch.win) then
    pcall(vim.api.nvim_win_close, watch.win, true)
  end
  if watch.buf and vim.api.nvim_buf_is_valid(watch.buf) then
    pcall(vim.api.nvim_buf_delete, watch.buf, { force = true })
  end
  watch.closing = false
  watch.win = nil
  watch.buf = nil
end

---@param opts? { layout?: "split"|"float" }
function M.watch_toggle(opts)
  if watch.active and watch.win and vim.api.nvim_win_is_valid(watch.win) then
    M.watch_stop()
  else
    M.watch_start(opts)
  end
end

---@param opts? { pin?: boolean, center?: boolean }
function M.show_latest(opts)
  opts = opts or {}
  local entries = M.list_history()
  if #entries == 0 then
    vim.notify("ltx.nvim: no renders found in " .. config.get().render_dir, vim.log.levels.INFO)
    return
  end
  M.show_preview(entries[1], {
    pin = opts.pin,
    center = opts.center ~= false,
    pixel_scale = config.get().scale,
  })
end

function M.pick()
  local entries = M.list_history()
  if #entries == 0 then
    vim.notify("ltx.nvim: no renders found in " .. config.get().render_dir, vim.log.levels.INFO)
    return
  end
  vim.ui.select(entries, {
    prompt = "ltx renders:",
    ---@param item LtxRenderEntry
    format_item = function(item)
      local tag = item.kind == "tikz" and "[tikz]" or "[latex]"
      local title = item.title or vim.fs.basename(item.path)
      local when = item.timestamp and os.date("%H:%M:%S", math.floor(item.timestamp)) or ""
      local src = item.source and (" — " .. item.source:gsub("%s+", " "):sub(1, 50)) or ""
      return ("%s %s %s%s"):format(when, tag, title, src)
    end,
  }, function(choice)
    if not choice then
      return
    end
    if watch.active and watch.win and vim.api.nvim_win_is_valid(watch.win) then
      watch.entries = entries
      for i, e in ipairs(entries) do
        if e.path == choice.path then
          watch.index = i
          break
        end
      end
      watch_redraw()
    else
      M.show_preview(choice, { center = true, pin = true, enter = true, pixel_scale = config.get().scale })
    end
  end)
end

---@return boolean
function M.is_watching()
  return watch.active
end

return M
