local config = require("ltx.config")
local env = require("ltx.display.env")
local protocol = require("ltx.display.protocol")

local uv = vim.uv or vim.loop

local M = {}

---@class LtxTermSize
---@field width integer
---@field height integer
---@field cols integer
---@field rows integer
---@field cell_width number
---@field cell_height number
---@field detected boolean

local cached_size = nil ---@type LtxTermSize?
local csi16_probed = false
local ffi_ready = false

function M.reset()
  cached_size = nil
  csi16_probed = false
end

local function probe_csi16()
  if csi16_probed or not env.has_ui() then
    return
  end
  local e = env.get()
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

---@return LtxTermSize?
local function query_ioctl_winsize()
  local tiocgwinsz = nil
  if vim.fn.has("linux") == 1 then
    tiocgwinsz = 0x5413
  elseif vim.fn.has("mac") == 1 or vim.fn.has("bsd") == 1 then
    tiocgwinsz = 0x40087468
  end
  if not tiocgwinsz then
    return nil
  end
  local ok_ffi, ffi = pcall(require, "ffi")
  if not ok_ffi then
    return nil
  end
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
      return nil
    end
    local ok_call, rc = pcall(ffi.C.ioctl, fd, tiocgwinsz, sz)
    if ok_call and rc == 0 and sz.col > 0 and sz.row > 0 and sz.xpixel > 0 and sz.ypixel > 0 then
      return {
        width = tonumber(sz.xpixel),
        height = tonumber(sz.ypixel),
        cols = tonumber(sz.col),
        rows = tonumber(sz.row),
        cell_width = sz.xpixel / sz.col,
        cell_height = sz.ypixel / sz.row,
        detected = true,
      }
    end
    return nil
  end

  local found = query_fd(1) or query_fd(2) or query_fd(0)
  if found then
    return found
  end
  if env.has_ui() then
    local tty_fd = uv.fs_open("/dev/tty", "r", 0)
    if tty_fd then
      found = query_fd(tty_fd)
      pcall(uv.fs_close, tty_fd)
    end
  end
  return found
end

---@return LtxTermSize
function M.term_size()
  if cached_size then
    return cached_size
  end
  local res = query_ioctl_winsize()
  if not res then
    local cfg = config.get()
    local fallback_w = (cfg.cell_size and cfg.cell_size.width) or 10
    local fallback_h = (cfg.cell_size and cfg.cell_size.height) or 20
    res = {
      width = vim.o.columns * fallback_w,
      height = vim.o.lines * fallback_h,
      cols = vim.o.columns,
      rows = vim.o.lines,
      cell_width = fallback_w,
      cell_height = fallback_h,
      detected = false,
    }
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
  local tw, th = px_w * s, px_h * s
  local cap_cols = math.max(1, math.min(protocol.MAX_GRID, max_cols))
  local cap_rows = math.max(1, math.min(protocol.MAX_GRID, max_rows))

  -- Keep slightly-tall single-line inline math (e.g. superscripts) on one row
  if fit_inline_row and th > ch and th <= ch * 1.45 then
    local ratio = ch / th
    tw = tw * ratio
    th = ch
  end

  local max_px_w, max_px_h = cap_cols * cw, cap_rows * ch
  if tw > max_px_w or th > max_px_h then
    local ratio = math.min(max_px_w / tw, max_px_h / th)
    tw = tw * ratio
    th = th * ratio
  end

  local cols = math.max(1, math.min(cap_cols, math.ceil((tw - 1e-6) / cw)))
  local rows = math.max(1, math.min(cap_rows, math.ceil((th - 1e-6) / ch)))
  return cols, rows
end

return M
