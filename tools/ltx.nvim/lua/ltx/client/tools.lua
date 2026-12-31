local cache = require("ltx.client.cache")
local process = require("ltx.client.process")
local config = require("ltx.config")

local M = {}

---@class LtxRenderResult
---@field path string
---@field paths string[]
---@field width? integer
---@field height? integer
---@field dpi? integer

local inflight = {} ---@type table<string, (fun(err: string?, result: LtxRenderResult?))[]>
local cache_gen = 0

function M.invalidate_inflight()
  cache_gen = cache_gen + 1
end

---@param v any
---@param lo number
---@param hi number
---@return number?
local function clamp_num(v, lo, hi)
  if type(v) ~= "number" or v ~= v or v == math.huge or v == -math.huge then
    return nil
  end
  return math.max(lo, math.min(hi, v))
end

---@param expr string
---@return string inner, boolean? forced_display
local function strip_outer_typst_delims(expr)
  local s = vim.trim(expr)
  if s:sub(1, 2) == "$$" and s:sub(-2) == "$$" and #s > 4 then
    local inner = s:sub(3, -3)
    if not inner:find("$$", 1, true) then
      return vim.trim(inner), true
    end
  end
  if s:sub(1, 1) == "$" and s:sub(-1) == "$" and #s > 2 and s:sub(1, 2) ~= "$$" then
    local raw_inner = s:sub(2, -2)
    local has_unescaped = false
    local pos = 1
    while true do
      local k = raw_inner:find("$", pos, true)
      if not k then
        break
      end
      local bs = 0
      local j = k - 1
      while j >= 1 and raw_inner:byte(j) == 92 do
        bs = bs + 1
        j = j - 1
      end
      if (bs % 2) == 0 then
        has_unescaped = true
        break
      end
      pos = k + 1
    end
    if not has_unescaped then
      local is_disp = raw_inner:sub(1, 1):match("%s") ~= nil and raw_inner:sub(-1):match("%s") ~= nil
      return vim.trim(raw_inner), is_disp
    end
  end
  return s, nil
end

---@param args table
---@param opts table
---@param cfg LtxConfig
---@param default_dpi? number
---@param include_tex_optical? boolean
local function apply_common_args(args, opts, cfg, default_dpi, include_tex_optical)
  args.card = (opts.card ~= nil) and (opts.card == true) or (cfg.card == true)
  local light = (opts.light ~= nil) and (opts.light == true) or (cfg.light == true)
  if light then
    args.light = true
  end
  local dpi = clamp_num(opts.dpi or default_dpi, 72, 600)
  if dpi then
    args.dpi = math.floor(dpi + 0.5)
  end
  local fg = opts.fg or cfg.fg
  if type(fg) == "string" and fg ~= "" then
    args.fg = fg
  end
  local bg = opts.bg or cfg.bg
  if type(bg) == "string" and bg ~= "" then
    args.bg = bg
  end
  local weight = clamp_num(opts.weight ~= nil and opts.weight or cfg.weight, 0.7, 2.0)
  if weight ~= nil then
    args.weight = weight
  end
  if include_tex_optical ~= false then
    local font = opts.font ~= nil and opts.font or cfg.font
    if type(font) == "string" and font ~= "" and font ~= "auto" then
      args.font = font
    end
    local opt_on = (opts.optical ~= nil) and (opts.optical ~= false) or (cfg.optical ~= false)
    if not opt_on then
      args.optical = false
    end
  end
end

---@param op "latex"|"tikz"|"typst"
---@param arguments table
---@param meta { dpi?: integer }
---@param cb fun(err: string?, result: LtxRenderResult?)
local function request_render(op, arguments, meta, cb)
  local key = op .. "|" .. cache.canonical_key(arguments)
  local can_cache = arguments.format == nil or arguments.format == "png"
  if can_cache then
    local cached = cache.get(key)
    if cached then
      vim.schedule(function()
        cb(nil, cached)
      end)
      return
    end
  end
  if inflight[key] then
    inflight[key][#inflight[key] + 1] = cb
    return
  end
  inflight[key] = { cb }
  local req_gen = cache_gen

  local function finish(err, res)
    local cbs = inflight[key] or { cb }
    inflight[key] = nil
    if not err and res and can_cache and req_gen == cache_gen then
      cache.set(key, res)
    end
    for _, fn in ipairs(cbs) do
      fn(err, res)
    end
  end

  process.request(op, arguments, function(err, result)
    if err then
      finish(err, nil)
      return
    end
    if type(result) ~= "table" or type(result.path) ~= "string" or result.path == "" then
      finish("ltx worker returned unexpected response", nil)
      return
    end
    local paths = type(result.paths) == "table" and result.paths or { result.path }
    finish(nil, {
      path = result.path,
      paths = paths,
      width = tonumber(result.width),
      height = tonumber(result.height),
      dpi = tonumber(result.dpi) or meta.dpi,
    })
  end)
end

---@param latex string
---@param opts? table
---@param cb fun(err: string?, result: LtxRenderResult?)
function M.render_latex(latex, opts, cb)
  opts = opts or {}
  local cfg = config.get()
  local args = { latex = latex }
  if opts.display ~= nil then
    args.display = opts.display == true
  end
  apply_common_args(args, opts, cfg, cfg.dpi, true)
  local scale = clamp_num(opts.scale ~= nil and opts.scale or cfg.scale, 0.2, 5.0)
  if scale ~= nil and scale ~= 1.0 then
    args.scale = scale
  end
  local cw = clamp_num(opts.cell_width, 1, 200)
  if cw ~= nil then
    args.cell_width = cw
  end
  local ch = clamp_num(opts.cell_height, 1, 400)
  if ch ~= nil then
    args.cell_height = ch
  end
  request_render("latex", args, { dpi = args.dpi }, cb)
end

---@param code string
---@param opts? table
---@param cb fun(err: string?, result: LtxRenderResult?)
function M.render_tikz(code, opts, cb)
  opts = opts or {}
  local cfg = config.get()
  local args = { code = code }
  apply_common_args(args, opts, cfg, cfg.tikz_dpi, true)
  local raw_colors = (opts.raw_colors ~= nil) and (opts.raw_colors == true) or (cfg.raw_colors == true)
  if raw_colors then
    args.raw_colors = true
  end
  if type(opts.border) == "number" and opts.border == opts.border and opts.border >= 0 then
    args.border = opts.border
  end
  if type(opts.libraries) == "table" and #opts.libraries > 0 then
    args.libraries = opts.libraries
  end
  if type(opts.format) == "string" and opts.format ~= "" then
    args.format = opts.format
  end
  request_render("tikz", args, { dpi = args.dpi or 220 }, cb)
end

---@param code string
---@param opts? table
---@param cb fun(err: string?, result: LtxRenderResult?)
function M.render_typst(code, opts, cb)
  opts = opts or {}
  local cfg = config.get()
  local is_snippet = opts.snippet == true
  local eff_code = code
  local forced_disp = nil ---@type boolean?
  if not is_snippet then
    eff_code, forced_disp = strip_outer_typst_delims(code)
  end
  local args = { code = eff_code }
  if opts.display ~= nil then
    args.display = opts.display == true
  elseif forced_disp ~= nil then
    args.display = forced_disp
  end
  if is_snippet then
    args.snippet = true
  end
  apply_common_args(args, opts, cfg, cfg.typst_dpi, false)
  local scale = clamp_num(opts.scale ~= nil and opts.scale or cfg.scale, 0.2, 5.0)
  if scale ~= nil and scale ~= 1.0 then
    args.scale = scale
  end
  local ch = clamp_num(opts.cell_height, 1, 400)
  if ch ~= nil then
    args.cell_height = ch
  end
  if type(opts.preamble) == "string" and opts.preamble ~= "" then
    args.preamble = opts.preamble
  end
  request_render("typst", args, { dpi = args.dpi }, cb)
end

return M
