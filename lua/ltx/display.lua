local config = require("ltx.config")

local bit = require("bit")
local uv = vim.uv or vim.loop

local M = {}

local ns = vim.api.nvim_create_namespace("ltx.image")
M.ns = ns

local PLACEHOLDER = vim.fn.nr2char(0x10EEEE)
local CHUNK_SIZE = 4096
local MAX_CACHED_IMAGES = 256
local HAS_CONCEAL_LINES = vim.fn.has("nvim-0.11.4") == 1
local INLINE_PRIORITY = 1000
-- Keep image IDs in the upper half of the 14-bit per-process slot (0x2000..0x3FFF)
-- so they never collide with snacks.image (which starts at 31 in 0x0000..0x1FFF).
local IMG_SLOT_MIN = 0x2000
local IMG_SLOT_MAX = 0x3FFF

-- Official Kitty Unicode placeholder row/column diacritics (297 entries).
-- stylua: ignore
local DIACRITICS = vim.split("0305,030D,030E,0310,0312,033D,033E,033F,0346,034A,034B,034C,0350,0351,0352,0357,035B,0363,0364,0365,0366,0367,0368,0369,036A,036B,036C,036D,036E,036F,0483,0484,0485,0486,0487,0592,0593,0594,0595,0597,0598,0599,059C,059D,059E,059F,05A0,05A1,05A8,05A9,05AB,05AC,05AF,05C4,0610,0611,0612,0613,0614,0615,0616,0617,0657,0658,0659,065A,065B,065D,065E,06D6,06D7,06D8,06D9,06DA,06DB,06DC,06DF,06E0,06E1,06E2,06E4,06E7,06E8,06EB,06EC,0730,0732,0733,0735,0736,073A,073D,073F,0740,0741,0743,0745,0747,0749,074A,07EB,07EC,07ED,07EE,07EF,07F0,07F1,07F3,0816,0817,0818,0819,081B,081C,081D,081E,081F,0820,0821,0822,0823,0825,0826,0827,0829,082A,082B,082C,082D,0951,0953,0954,0F82,0F83,0F86,0F87,135D,135E,135F,17DD,193A,1A17,1A75,1A76,1A77,1A78,1A79,1A7A,1A7B,1A7C,1B6B,1B6D,1B6E,1B6F,1B70,1B71,1B72,1B73,1CD0,1CD1,1CD2,1CDA,1CDB,1CE0,1DC0,1DC1,1DC3,1DC4,1DC5,1DC6,1DC7,1DC8,1DC9,1DCB,1DCC,1DD1,1DD2,1DD3,1DD4,1DD5,1DD6,1DD7,1DD8,1DD9,1DDA,1DDB,1DDC,1DDD,1DDE,1DDF,1DE0,1DE1,1DE2,1DE3,1DE4,1DE5,1DE6,1DFE,20D0,20D1,20D4,20D5,20D6,20D7,20DB,20DC,20E1,20E7,20E9,20F0,2CEF,2CF0,2CF1,2DE0,2DE1,2DE2,2DE3,2DE4,2DE5,2DE6,2DE7,2DE8,2DE9,2DEA,2DEB,2DEC,2DED,2DEE,2DEF,2DF0,2DF1,2DF2,2DF3,2DF4,2DF5,2DF6,2DF7,2DF8,2DF9,2DFA,2DFB,2DFC,2DFD,2DFE,2DFF,A66F,A67C,A67D,A6F0,A6F1,A8E0,A8E1,A8E2,A8E3,A8E4,A8E5,A8E6,A8E7,A8E8,A8E9,A8EA,A8EB,A8EC,A8ED,A8EE,A8EF,A8F0,A8F1,AAB0,AAB2,AAB3,AAB7,AAB8,AABE,AABF,AAC1,FE20,FE21,FE22,FE23,FE24,FE25,FE26,10A0F,10A38,1D185,1D186,1D187,1D188,1D189,1D1AA,1D1AB,1D1AC,1D1AD,1D242,1D243,1D244", ",", { plain = true })
local MAX_GRID = #DIACRITICS

local diacritic_chars = setmetatable({}, {
  __index = function(t, k)
    local hex = DIACRITICS[k]
    if not hex then
      return ""
    end
    local ch = vim.fn.nr2char(tonumber(hex, 16))
    t[k] = ch
    return ch
  end,
})

---@class LtxTermEnv
---@field name string
---@field supported boolean
---@field placeholders boolean
---@field tmux boolean
---@field remote boolean

---@class LtxTermSize
---@field width integer
---@field height integer
---@field cols integer
---@field rows integer
---@field cell_width number
---@field cell_height number
---@field detected boolean

---@class LtxCachedImage
---@field key string
---@field path string
---@field id integer
---@field px_w integer
---@field px_h integer
---@field cols? integer
---@field rows? integer
---@field vplaced? boolean
---@field last_used integer
---@field placements table<integer, boolean>

---@class LtxPlacement
---@field id integer
---@field img_id integer
---@field img_key string
---@field buf integer
---@field path string
---@field cols integer
---@field rows integer
---@field px_w integer
---@field px_h integer
---@field hl string
---@field mode "buffer"|"inline"
---@field eids integer[]
---@field hidden boolean
---@field closed boolean
---@field opts table
---@field grid string[]
---@field close fun(self: LtxPlacement)
---@field hide fun(self: LtxPlacement)
---@field show fun(self: LtxPlacement)
---@field reposition fun(self: LtxPlacement, new_opts: table)

local cached_env = nil ---@type LtxTermEnv?
local cached_size = nil ---@type LtxTermSize?
local tmux_configured = false
local csi16_probed = false
local ffi_ready = false
local nvim_id = nil ---@type integer?
local img_slot = IMG_SLOT_MIN - 1
local next_pid = 0
local use_seq = 0

local images = {} ---@type table<string, LtxCachedImage>
local buf_placements = {} ---@type table<integer, table<integer, LtxPlacement>>
local autocmds_setup = false
local ensure_autocmds

local function has_ui()
  return #vim.api.nvim_list_uis() > 0 and vim.api.nvim_ui_send ~= nil
end

---@return LtxTermEnv
function M.env()
  ensure_autocmds()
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
  elseif override == "kitty" then
    name = "kitty"
    supported = true
    placeholders = true
  elseif override == "ghostty" then
    name = "ghostty"
    supported = true
    placeholders = true
  elseif override == "wezterm" then
    name = "wezterm"
    supported = true
    placeholders = false
  elseif not in_zellij then
    if (vim.env.KITTY_WINDOW_ID and vim.env.KITTY_WINDOW_ID ~= "") or term:find("kitty", 1, true) then
      name = "kitty"
      supported = true
      placeholders = true
    elseif (vim.env.GHOSTTY_RESOURCES_DIR and vim.env.GHOSTTY_RESOURCES_DIR ~= "") or term:find("ghostty", 1, true) or term_program == "ghostty" then
      name = "ghostty"
      supported = true
      placeholders = true
    elseif (vim.env.WEZTERM_EXECUTABLE and vim.env.WEZTERM_EXECUTABLE ~= "") or term_program == "wezterm" then
      name = "wezterm"
      supported = true
      placeholders = false
    elseif (vim.env.KONSOLE_VERSION and vim.env.KONSOLE_VERSION ~= "") then
      name = "konsole"
      supported = true
      placeholders = false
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

function M.reset_env()
  cached_env = nil
  cached_size = nil
end

---@param data string
local function write_raw(data)
  if not has_ui() then
    return
  end
  local e = M.env()
  if e.tmux then
    data = "\27Ptmux;" .. data:gsub("\27", "\27\27") .. "\27\\"
  end
  vim.api.nvim_ui_send(data)
end

---@param params table<string, string|number>
---@param payload? string
local function kitty_cmd(params, payload)
  local parts = {} ---@type string[]
  for k, v in pairs(params) do
    parts[#parts + 1] = ("%s=%s"):format(k, tostring(v))
  end
  local body = table.concat(parts, ",")
  if payload and payload ~= "" then
    body = body .. ";" .. payload
  end
  write_raw("\27_G" .. body .. "\27\\")
end

ensure_autocmds = function()
  if autocmds_setup then
    return
  end
  autocmds_setup = true
  local group = vim.api.nvim_create_augroup("ltx.display", { clear = true })
  vim.api.nvim_create_autocmd("VimResized", {
    group = group,
    callback = function()
      cached_size = nil
    end,
  })
  vim.api.nvim_create_autocmd("OptionSet", {
    group = group,
    pattern = "termguicolors",
    callback = function()
      cached_env = nil
    end,
  })
  vim.api.nvim_create_autocmd("ColorScheme", {
    group = group,
    callback = function()
      for _, img in pairs(images) do
        if img.vplaced and next(img.placements) then
          vim.api.nvim_set_hl(0, "LtxImage" .. img.id, {
            fg = img.id,
            sp = 1,
            bg = "NONE",
            nocombine = true,
          })
        end
      end
    end,
  })
  vim.api.nvim_create_autocmd({ "BufWipeout", "BufDelete" }, {
    group = group,
    callback = function(ev)
      M.clear_buffer(ev.buf)
    end,
  })
  vim.api.nvim_create_autocmd("VimLeavePre", {
    group = group,
    callback = function()
      M.clear_all()
    end,
  })
end

local function probe_csi16()
  if csi16_probed or not has_ui() then
    return
  end
  local e = M.env()
  if not e.supported or e.tmux then
    return
  end
  csi16_probed = true
  local group = vim.api.nvim_create_augroup("ltx.display.csi16", { clear = true })
  vim.api.nvim_create_autocmd("TermResponse", {
    group = group,
    callback = function(ev)
      local seq = ev.data and ev.data.sequence
      if type(seq) ~= "string" then
        return
      end
      local ch, cw = seq:match("%[6;(%d+);(%d+)t")
      if ch and cw then
        local nw, nh = tonumber(cw), tonumber(ch)
        if nw and nh and nw > 0 and nh > 0 then
          cached_size = {
            width = vim.o.columns * nw,
            height = vim.o.lines * nh,
            cols = vim.o.columns,
            rows = vim.o.lines,
            cell_width = nw,
            cell_height = nh,
            detected = true,
          }
          pcall(vim.api.nvim_exec_autocmds, "User", { pattern = "LtxTermSizeReady" })
          return true
        end
      end
    end,
  })
  vim.api.nvim_ui_send("\27[16t")
end

---@return LtxTermSize
function M.term_size()
  ensure_autocmds()
  if cached_size then
    return cached_size
  end

  local cfg = config.get()
  local fallback_w = (cfg.cell_size and cfg.cell_size.width) or 10
  local fallback_h = (cfg.cell_size and cfg.cell_size.height) or 20
  local res = {
    width = vim.o.columns * fallback_w,
    height = vim.o.lines * fallback_h,
    cols = vim.o.columns,
    rows = vim.o.lines,
    cell_width = fallback_w,
    cell_height = fallback_h,
    detected = false,
  }

  local tiocgwinsz = nil
  if vim.fn.has("linux") == 1 then
    tiocgwinsz = 0x5413
  elseif vim.fn.has("mac") == 1 or vim.fn.has("bsd") == 1 then
    tiocgwinsz = 0x40087468
  end

  if tiocgwinsz then
    local ok_ffi, ffi = pcall(require, "ffi")
    if ok_ffi then
      if not ffi_ready then
        pcall(
          ffi.cdef,
          [[
            struct ltx_winsize {
              unsigned short row;
              unsigned short col;
              unsigned short xpixel;
              unsigned short ypixel;
            };
            int ioctl(int fd, unsigned long request, ...);
          ]]
        )
        ffi_ready = true
      end

      local function query_fd(fd)
        local ok_sz, sz = pcall(ffi.new, "struct ltx_winsize")
        if not ok_sz then
          return false
        end
        local ok_call, rc = pcall(ffi.C.ioctl, fd, tiocgwinsz, sz)
        if ok_call and rc == 0 and sz.col > 0 and sz.row > 0 and sz.xpixel > 0 and sz.ypixel > 0 then
          res = {
            width = tonumber(sz.xpixel),
            height = tonumber(sz.ypixel),
            cols = tonumber(sz.col),
            rows = tonumber(sz.row),
            cell_width = sz.xpixel / sz.col,
            cell_height = sz.ypixel / sz.row,
            detected = true,
          }
          return true
        end
        return false
      end

      local found = query_fd(1) or query_fd(2) or query_fd(0)
      if not found and has_ui() then
        local tty_fd = uv.fs_open("/dev/tty", "r", 0)
        if tty_fd then
          query_fd(tty_fd)
          pcall(uv.fs_close, tty_fd)
        end
      end
    end
  end

  cached_size = res
  if not res.detected then
    probe_csi16()
  end
  return res
end

---@param kind "latex"|"tikz"
---@param is_display boolean
---@return integer
function M.auto_dpi(kind, is_display)
  local cfg = config.get()
  local scale = cfg.scale or 1.0
  local sz = M.term_size()
  if not sz.detected then
    local base = kind == "tikz" and 220 or (is_display and 240 or 180)
    return math.max(72, math.min(600, math.floor(base * scale + 0.5)))
  end
  local factor = is_display and 6.5 or 5.2
  return math.max(72, math.min(600, math.floor(factor * sz.cell_height * scale + 0.5)))
end

---@param path string
---@return integer?, integer?, string?
function M.png_dim(path)
  local fd, err = io.open(path, "rb")
  if not fd then
    return nil, nil, err or ("cannot open " .. path)
  end
  local header = fd:read(24)
  fd:close()
  if not header or #header < 24 then
    return nil, nil, "truncated PNG header"
  end
  if header:sub(1, 8) ~= "\137PNG\r\n\26\n" then
    return nil, nil, "not a PNG file"
  end
  local w = ((header:byte(17) * 256 + header:byte(18)) * 256 + header:byte(19)) * 256 + header:byte(20)
  local h = ((header:byte(21) * 256 + header:byte(22)) * 256 + header:byte(23)) * 256 + header:byte(24)
  if w <= 0 or h <= 0 then
    return nil, nil, "invalid PNG dimensions"
  end
  return w, h, nil
end

---@param px_w integer
---@param px_h integer
---@param max_cols integer
---@param max_rows integer
---@param pixel_scale? number
---@param fit_inline_row? boolean
---@return integer cols, integer rows
function M.fit_cells(px_w, px_h, max_cols, max_rows, pixel_scale, fit_inline_row)
  local sz = M.term_size()
  local cw = math.max(1, sz.cell_width)
  local ch = math.max(1, sz.cell_height)
  local s = pixel_scale or 1.0
  local tw = px_w * s
  local th = px_h * s
  local cap_cols = math.max(1, math.min(MAX_GRID, max_cols))
  local cap_rows = math.max(1, math.min(MAX_GRID, max_rows))

  -- Keep slightly-tall single-line inline math (e.g. superscripts) on one row
  if fit_inline_row and th > ch and th <= ch * 1.45 then
    local ratio = ch / th
    tw = tw * ratio
    th = ch
  end

  local max_px_w = cap_cols * cw
  local max_px_h = cap_rows * ch

  if tw > max_px_w or th > max_px_h then
    local ratio = math.min(max_px_w / tw, max_px_h / th)
    tw = tw * ratio
    th = th * ratio
  end

  local cols = math.max(1, math.min(cap_cols, math.ceil((tw - 1e-6) / cw)))
  local rows = math.max(1, math.min(cap_rows, math.ceil((th - 1e-6) / ch)))
  return cols, rows
end

---@param cols integer
---@param rows integer
---@return string[]
function M.build_grid(cols, rows)
  local r_max = math.max(1, math.min(MAX_GRID, rows))
  local c_max = math.max(1, math.min(MAX_GRID, cols))
  local grid = {} ---@type string[]
  for r = 1, r_max do
    local rd = diacritic_chars[r]
    local line = {} ---@type string[]
    for c = 1, c_max do
      line[#line + 1] = PLACEHOLDER
      line[#line + 1] = rd
      line[#line + 1] = diacritic_chars[c]
    end
    grid[r] = table.concat(line)
  end
  return grid
end

---@return integer
local function alloc_img_id()
  if not nvim_id then
    local pid = vim.fn.getpid()
    nvim_id = bit.band(bit.bxor(pid, bit.rshift(pid, 5), bit.rshift(pid, 10)), 0x3FF)
  end
  img_slot = img_slot + 1
  if img_slot > IMG_SLOT_MAX then
    img_slot = IMG_SLOT_MIN
  end
  return bit.bor(bit.lshift(nvim_id, 14), img_slot)
end

local function evict_if_needed()
  local count = vim.tbl_count(images)
  if count < MAX_CACHED_IMAGES then
    return
  end
  local list = {} ---@type LtxCachedImage[]
  for _, img in pairs(images) do
    if not next(img.placements) then
      list[#list + 1] = img
    end
  end
  table.sort(list, function(a, b)
    return a.last_used < b.last_used
  end)
  for _, img in ipairs(list) do
    kitty_cmd({ a = "d", d = "I", i = img.id, q = 2 })
    images[img.key] = nil
    count = count - 1
    if count < math.floor(MAX_CACHED_IMAGES * 0.75) then
      break
    end
  end
end

---@param path string
---@param st uv.fs_stat.result
---@param px_w integer
---@param px_h integer
---@param vcols? integer
---@param vrows? integer
---@return LtxCachedImage?, string?
local function transmit(path, st, px_w, px_h, vcols, vrows)
  local mtime_s = (st.mtime and st.mtime.sec) or 0
  local mtime_ns = (st.mtime and st.mtime.nsec) or 0
  -- Key virtual-placeholder images by (cols, rows) so each image ID has at most
  -- one virtual placement (Neovim omits `sp` without underline=true, so Kitty
  -- disambiguates by image ID alone rather than placement ID).
  local size_tag = (vcols and vrows) and (":%dx%d"):format(vcols, vrows) or ""
  local key = ("%s:%d:%d:%d%s"):format(path, mtime_s, mtime_ns, st.size or 0, size_tag)
  local existing = images[key]
  if existing then
    use_seq = use_seq + 1
    existing.last_used = use_seq
    if vcols and vrows and not existing.vplaced then
      kitty_cmd({ a = "p", U = 1, i = existing.id, p = 1, C = 1, c = vcols, r = vrows, q = 2 })
      existing.vplaced = true
    end
    return existing, nil
  end

  evict_if_needed()
  local id = alloc_img_id()
  local e = M.env()
  local vplaced = false

  if e.remote then
    local fd, oerr = io.open(path, "rb")
    if not fd then
      return nil, oerr
    end
    local raw = fd:read("*a")
    fd:close()
    local b64 = vim.base64.encode(raw)
    local offset = 1
    while offset <= #b64 do
      local chunk = b64:sub(offset, offset + CHUNK_SIZE - 1)
      local first = offset == 1
      offset = offset + CHUNK_SIZE
      local more = offset <= #b64 and 1 or 0
      if first then
        kitty_cmd({ a = "t", t = "d", f = 100, i = id, q = 2, m = more }, chunk)
      else
        kitty_cmd({ q = 2, m = more }, chunk)
      end
    end
    if vcols and vrows then
      kitty_cmd({ a = "p", U = 1, i = id, p = 1, C = 1, c = vcols, r = vrows, q = 2 })
      vplaced = true
    end
  elseif vcols and vrows then
    -- Single-command transmit + create virtual placement for local files
    kitty_cmd(
      { a = "T", U = 1, C = 1, t = "f", f = 100, i = id, p = 1, c = vcols, r = vrows, q = 2 },
      vim.base64.encode(path)
    )
    vplaced = true
  else
    kitty_cmd({ a = "t", t = "f", f = 100, i = id, q = 2 }, vim.base64.encode(path))
  end

  use_seq = use_seq + 1
  local entry = {
    key = key,
    path = path,
    id = id,
    px_w = px_w,
    px_h = px_h,
    cols = vcols,
    rows = vrows,
    vplaced = vplaced,
    last_used = use_seq,
    placements = {},
  }
  images[key] = entry
  return entry, nil
end

---@param buf integer
---@return boolean
local function buf_can_conceal(buf)
  local wins = vim.fn.win_findbuf(buf)
  if #wins == 0 then
    return false
  end
  for _, win in ipairs(wins) do
    if vim.api.nvim_win_is_valid(win) and (vim.wo[win].conceallevel or 0) < 2 then
      return false
    end
  end
  return true
end

---@param p LtxPlacement
local function clear_extmarks(p)
  if not vim.api.nvim_buf_is_valid(p.buf) then
    p.eids = {}
    return
  end
  for _, eid in ipairs(p.eids) do
    pcall(vim.api.nvim_buf_del_extmark, p.buf, ns, eid)
  end
  p.eids = {}
end

---@param p LtxPlacement
local function render_extmarks(p)
  if p.closed or not vim.api.nvim_buf_is_valid(p.buf) then
    return
  end
  clear_extmarks(p)
  if p.hidden then
    return
  end

  if p.mode == "buffer" then
    local pad = p.opts.pad_left and string.rep(" ", p.opts.pad_left) or ""
    local lines = {} ---@type string[]
    local top_pad = p.opts.pad_top or 0
    for _ = 1, top_pad do
      lines[#lines + 1] = ""
    end
    for _ = 1, #p.grid do
      lines[#lines + 1] = ""
    end
    local was_mod = vim.bo[p.buf].modifiable
    vim.bo[p.buf].modifiable = true
    vim.api.nvim_buf_set_lines(p.buf, 0, -1, false, lines)
    vim.bo[p.buf].modifiable = was_mod
    for r, row_text in ipairs(p.grid) do
      local virt = pad ~= "" and { { pad }, { row_text, p.hl } } or { { row_text, p.hl } }
      local eid = vim.api.nvim_buf_set_extmark(p.buf, ns, top_pad + r - 1, 0, {
        virt_text = virt,
        virt_text_pos = "overlay",
        undo_restore = false,
        strict = false,
      })
      p.eids[#p.eids + 1] = eid
    end
    return
  end

  -- Inline mode inside an editable buffer
  local line_count = vim.api.nvim_buf_line_count(p.buf)
  local end_row = math.max(1, math.min(line_count, p.opts.end_row or 1))
  local start_row = math.max(1, math.min(end_row, p.opts.start_row or end_row))
  local start_col = math.max(0, p.opts.start_col or 0)
  local end_col = math.max(0, p.opts.end_col or 0)
  local can_conceal = (p.opts.conceal == true) and buf_can_conceal(p.buf)
  local indent = (p.opts.indent and p.opts.indent > 0) and string.rep(" ", p.opts.indent) or ""

  -- 1. Single-line inline math: replace span in-place only when conceal actually hides it
  if p.rows == 1 and start_row == end_row and p.opts.inline_single and can_conceal then
    local eid = vim.api.nvim_buf_set_extmark(p.buf, ns, start_row - 1, start_col, {
      end_row = end_row - 1,
      end_col = end_col,
      conceal = "",
      virt_text = { { p.grid[1], p.hl } },
      virt_text_pos = "inline",
      virt_text_hide = false,
      hl_mode = "replace",
      priority = INLINE_PRIORITY,
      undo_restore = false,
      strict = false,
    })
    p.eids[#p.eids + 1] = eid
    return
  end

  -- 2. Standalone display math / TikZ block: replace row 1 inline and conceal remaining lines
  if p.opts.standalone and can_conceal and (start_row == end_row or HAS_CONCEAL_LINES) then
    local first_line = vim.api.nvim_buf_get_lines(p.buf, start_row - 1, start_row, false)[1] or ""
    local first_end = (start_row == end_row) and math.min(#first_line, end_col) or #first_line
    local tail_virt = nil ---@type table[]?
    if #p.grid > 1 then
      tail_virt = {}
      for r = 2, #p.grid do
        if indent ~= "" then
          tail_virt[#tail_virt + 1] = { { indent }, { p.grid[r], p.hl } }
        else
          tail_virt[#tail_virt + 1] = { { p.grid[r], p.hl } }
        end
      end
    end
    local eid1 = vim.api.nvim_buf_set_extmark(p.buf, ns, start_row - 1, start_col, {
      end_row = start_row - 1,
      end_col = first_end,
      conceal = "",
      virt_text = { { p.grid[1], p.hl } },
      virt_text_pos = "inline",
      virt_text_hide = false,
      hl_mode = "replace",
      virt_lines = tail_virt,
      priority = INLINE_PRIORITY,
      undo_restore = false,
      strict = false,
    })
    p.eids[#p.eids + 1] = eid1

    if end_row > start_row then
      local eid2 = vim.api.nvim_buf_set_extmark(p.buf, ns, start_row, 0, {
        end_row = end_row - 1,
        conceal_lines = "",
        priority = INLINE_PRIORITY,
        undo_restore = false,
        strict = false,
      })
      p.eids[#p.eids + 1] = eid2
    end
    return
  end

  -- 3. Non-concealed fallback: render below in virtual lines so source text is never chopped
  local virt_lines = {} ---@type table[]
  for _, row_text in ipairs(p.grid) do
    if indent ~= "" then
      virt_lines[#virt_lines + 1] = { { indent }, { row_text, p.hl } }
    else
      virt_lines[#virt_lines + 1] = { { row_text, p.hl } }
    end
  end

  local eid = vim.api.nvim_buf_set_extmark(p.buf, ns, end_row - 1, 0, {
    virt_lines = virt_lines,
    virt_text_hide = false,
    priority = INLINE_PRIORITY,
    undo_restore = false,
    strict = false,
  })
  p.eids[#p.eids + 1] = eid
end

---@param p LtxPlacement
local function render_direct(p)
  if p.closed or not has_ui() or not vim.api.nvim_buf_is_valid(p.buf) then
    return
  end
  local wins = vim.fn.win_findbuf(p.buf)
  for _, win in ipairs(wins) do
    if vim.api.nvim_win_is_valid(win) then
      local pos = vim.api.nvim_win_get_position(win)
      local wcfg = vim.api.nvim_win_get_config(win)
      local btop = (wcfg.border and wcfg.border ~= "none") and 1 or 0
      local bleft = (wcfg.border and wcfg.border ~= "none") and 1 or 0
      local pad_top = p.opts.pad_top or 0
      local pad_left = p.opts.pad_left or 0
      local row = pos[1] + 1 + btop + pad_top
      local col = pos[2] + 1 + bleft + pad_left
      write_raw(("\27[s\27[%d;%dH"):format(row, col))
      kitty_cmd({ a = "p", i = p.img_id, p = p.id, C = 1, c = p.cols, r = p.rows, q = 2 })
      write_raw("\27[u")
    end
  end
end

---@param buf integer
---@param path string
---@param opts? table
---@return LtxPlacement?, string?
function M.place(buf, path, opts)
  ensure_autocmds()
  opts = opts or {}
  local e = M.env()
  if not e.supported then
    return nil, "terminal does not support Kitty graphics protocol"
  end
  local mode = opts.mode or "buffer"
  if mode == "inline" and not e.placeholders then
    return nil, "terminal does not support Kitty Unicode placeholders"
  end
  if not vim.api.nvim_buf_is_valid(buf) then
    return nil, "invalid buffer"
  end

  local st = uv.fs_stat(path)
  if not st or st.type ~= "file" then
    return nil, "file not found: " .. path
  end
  local px_w, px_h = opts.px_w, opts.px_h
  if not px_w or not px_h then
    local derr
    px_w, px_h, derr = M.png_dim(path)
    if not px_w or not px_h then
      return nil, derr
    end
  end

  local max_cols = opts.max_cols or math.max(10, vim.o.columns - 4)
  local max_rows = opts.max_rows or math.max(4, vim.o.lines - 4)
  local cols, rows
  if opts.cols and opts.rows then
    cols = math.max(1, math.min(MAX_GRID, opts.cols))
    rows = math.max(1, math.min(MAX_GRID, opts.rows))
  else
    cols, rows = M.fit_cells(px_w, px_h, max_cols, max_rows, opts.pixel_scale or 1.0, opts.fit_inline_row == true)
  end

  local img, err = transmit(path, st, px_w, px_h, e.placeholders and cols or nil, e.placeholders and rows or nil)
  if not img then
    return nil, err
  end

  next_pid = next_pid + 1
  if next_pid > 65535 then
    next_pid = 1
  end
  local pid = next_pid
  local hl = "LtxImage" .. img.id
  local grid = {} ---@type string[]

  if e.placeholders then
    if not next(img.placements) then
      vim.api.nvim_set_hl(0, hl, {
        fg = img.id,
        sp = 1,
        bg = "NONE",
        nocombine = true,
      })
    end
    grid = M.build_grid(cols, rows)
  end

  img.placements[pid] = true

  ---@type LtxPlacement
  local p = {
    id = pid,
    img_id = img.id,
    img_key = img.key,
    buf = buf,
    path = path,
    cols = cols,
    rows = rows,
    px_w = img.px_w,
    px_h = img.px_h,
    hl = hl,
    mode = mode,
    eids = {},
    hidden = opts.hidden == true,
    closed = false,
    opts = opts,
    grid = grid,
    close = function() end,
    hide = function() end,
    show = function() end,
    reposition = function() end,
  }

  function p:close()
    if self.closed then
      return
    end
    self.closed = true
    clear_extmarks(self)
    local cached = images[self.img_key]
    if cached then
      cached.placements[self.id] = nil
      if not next(cached.placements) then
        if cached.vplaced then
          kitty_cmd({ a = "d", d = "i", i = self.img_id, p = 1, q = 2 })
          cached.vplaced = false
        else
          kitty_cmd({ a = "d", d = "i", i = self.img_id, p = self.id, q = 2 })
        end
      end
    else
      kitty_cmd({ a = "d", d = "i", i = self.img_id, p = e.placeholders and 1 or self.id, q = 2 })
    end
    if buf_placements[self.buf] then
      buf_placements[self.buf][self.id] = nil
      if not next(buf_placements[self.buf]) then
        buf_placements[self.buf] = nil
      end
    end
  end

  function p:hide()
    if self.closed or self.hidden then
      return
    end
    self.hidden = true
    clear_extmarks(self)
  end

  function p:show()
    if self.closed or not self.hidden then
      return
    end
    self.hidden = false
    if M.env().placeholders then
      render_extmarks(self)
    end
  end

  function p:reposition(new_opts)
    if self.closed then
      return
    end
    self.opts = vim.tbl_extend("force", self.opts, new_opts or {})
    if not self.hidden and M.env().placeholders then
      render_extmarks(self)
    end
  end

  buf_placements[buf] = buf_placements[buf] or {}
  buf_placements[buf][pid] = p

  if e.placeholders then
    render_extmarks(p)
  else
    vim.schedule(function()
      render_direct(p)
    end)
  end

  return p, nil
end

---@param buf integer
function M.clear_buffer(buf)
  local map = buf_placements[buf]
  if not map then
    return
  end
  for _, p in ipairs(vim.tbl_values(map)) do
    p:close()
  end
  buf_placements[buf] = nil
end

function M.clear_all()
  for _, buf in ipairs(vim.tbl_keys(buf_placements)) do
    M.clear_buffer(buf)
  end
  for key, img in pairs(images) do
    kitty_cmd({ a = "d", d = "I", i = img.id, q = 2 })
    images[key] = nil
  end
end

return M
