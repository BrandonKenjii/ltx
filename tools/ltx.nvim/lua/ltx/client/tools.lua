local cache = require("ltx.client.cache")
local process = require("ltx.client.process")
local config = require("ltx.config")

local M = {}

---@class LtxRenderResult
---@field path string
---@field paths string[]
---@field vector_path? string
---@field width? integer
---@field height? integer
---@field dpi? integer
---@field kind "latex"|"tikz"|"typst"
---@field title string

local inflight = {} ---@type table<string, (fun(err: string?, result: LtxRenderResult?))[]>

---@param args table
---@param opts table
---@param cfg LtxConfig
---@param default_dpi? number
local function apply_common_args(args, opts, cfg, default_dpi)
  if opts.card ~= nil then
    args.card = opts.card
  else
    args.card = cfg.card
  end
  if opts.light ~= nil then
    args.light = opts.light
  elseif cfg.light then
    args.light = true
  end
  local dpi = opts.dpi or default_dpi
  if dpi then
    args.dpi = math.max(72, math.min(600, math.floor(dpi + 0.5)))
  end
  local fg = opts.fg or cfg.fg
  if fg then
    args.fg = fg
  end
  local bg = opts.bg or cfg.bg
  if bg then
    args.bg = bg
  end
  local font = opts.font ~= nil and opts.font or cfg.font
  if font and font ~= "" and font ~= "auto" then
    args.font = font
  end
  local weight = opts.weight ~= nil and opts.weight or cfg.weight
  if weight ~= nil then
    args.weight = weight
  end
  if opts.optical ~= nil then
    args.optical = opts.optical
  elseif cfg.optical == false then
    args.optical = false
  end
end

---@param op "latex"|"tikz"|"typst"
---@param arguments table
---@param meta { kind: "latex"|"tikz"|"typst", title: string, dpi?: integer }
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

  local function finish(err, res)
    local cbs = inflight[key] or { cb }
    inflight[key] = nil
    if not err and res and can_cache then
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
      vector_path = type(result.vector_path) == "string" and result.vector_path or nil,
      width = tonumber(result.width),
      height = tonumber(result.height),
      dpi = tonumber(result.dpi) or meta.dpi,
      kind = meta.kind,
      title = meta.title,
    })
  end)
end

---@param latex string
---@param opts? table
---@param cb fun(err: string?, result: LtxRenderResult?)
function M.render_latex(latex, opts, cb)
  opts = opts or {}
  local cfg = config.get()
  local title = opts.title or "LaTeX"
  local args = { latex = latex }
  if opts.display ~= nil then
    args.display = opts.display
  end
  apply_common_args(args, opts, cfg, cfg.dpi)
  local scale = opts.scale ~= nil and opts.scale or cfg.scale
  if scale ~= nil and scale ~= 1.0 then
    args.scale = scale
  end
  if opts.cell_width ~= nil then
    args.cell_width = opts.cell_width
  end
  if opts.cell_height ~= nil then
    args.cell_height = opts.cell_height
  end
  request_render("latex", args, { kind = "latex", title = title, dpi = args.dpi }, cb)
end

---@param code string
---@param opts? table
---@param cb fun(err: string?, result: LtxRenderResult?)
function M.render_tikz(code, opts, cb)
  opts = opts or {}
  local cfg = config.get()
  local title = opts.title or "TikZ"
  local args = { code = code }
  apply_common_args(args, opts, cfg, cfg.tikz_dpi)
  if opts.raw_colors ~= nil then
    args.raw_colors = opts.raw_colors
  elseif cfg.raw_colors then
    args.raw_colors = true
  end
  if opts.border ~= nil then
    args.border = opts.border
  end
  if opts.libraries then
    args.libraries = opts.libraries
  end
  if opts.format then
    args.format = opts.format
  end
  request_render("tikz", args, { kind = "tikz", title = title, dpi = args.dpi or 220 }, cb)
end

---@param code string
---@param opts? table
---@param cb fun(err: string?, result: LtxRenderResult?)
function M.render_typst(code, opts, cb)
  opts = opts or {}
  local cfg = config.get()
  local title = opts.title or "Typst"
  local args = { code = code }
  if opts.display ~= nil then
    args.display = opts.display
  end
  if opts.snippet ~= nil then
    args.snippet = opts.snippet
  end
  apply_common_args(args, opts, cfg, cfg.typst_dpi)
  local scale = opts.scale ~= nil and opts.scale or cfg.scale
  if scale ~= nil and scale ~= 1.0 then
    args.scale = scale
  end
  if opts.cell_height ~= nil then
    args.cell_height = opts.cell_height
  end
  if type(opts.preamble) == "string" and opts.preamble ~= "" then
    args.preamble = opts.preamble
  end
  request_render("typst", args, { kind = "typst", title = title, dpi = args.dpi }, cb)
end

return M
