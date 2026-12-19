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
---@field kind "latex"|"tikz"
---@field title string
---@field text string

local inflight = {} ---@type table<string, (fun(err: string?, result: LtxRenderResult?))[]>

---@param text string
---@return string[], integer?, integer?, string?
local function parse_render_text(text)
  local paths = {} ---@type string[]
  local first_w, first_h, vector_path = nil, nil, nil
  for _, line in ipairs(vim.split(text, "\n", { plain = true })) do
    local w, h, p = line:match("^Saved PNG preview %((%d+)x(%d+)%):%s+(.+)$")
    if not p then
      w, h, p = line:match("^Saved PNG %((%d+)x(%d+)%):%s+(.+)$")
    end
    if p then
      paths[#paths + 1] = vim.trim(p)
      if not first_w then
        first_w = tonumber(w)
        first_h = tonumber(h)
      end
    else
      local vp = line:match("^Saved SVG:%s+(.+)$") or line:match("^Saved PDF:%s+(.+)$")
      if vp and not vector_path then
        vector_path = vim.trim(vp)
      end
    end
  end
  return paths, first_w, first_h, vector_path
end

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

---@param tool "render_latex"|"render_tikz"
---@param arguments table
---@param meta { kind: "latex"|"tikz", title: string, dpi?: integer }
---@param cb fun(err: string?, result: LtxRenderResult?)
function M.call_tool(tool, arguments, meta, cb)
  local key = tool .. "|" .. cache.canonical_key(arguments)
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

  process.request("tools/call", { name = tool, arguments = arguments }, function(err, result)
    if err then
      finish(err, nil)
      return
    end
    if type(result) ~= "table" then
      finish("ltx MCP returned unexpected response", nil)
      return
    end

    local texts = {} ---@type string[]
    for _, block in ipairs(result.content or {}) do
      if type(block) == "table" and block.type == "text" and type(block.text) == "string" then
        texts[#texts + 1] = block.text
      end
    end
    local combined = table.concat(texts, "\n")

    if result.isError then
      finish(combined ~= "" and combined or "ltx render failed", nil)
      return
    end

    local paths, w, h, vec = parse_render_text(combined)
    if #paths == 0 then
      finish("ltx MCP response did not include a saved PNG path", nil)
      return
    end

    finish(nil, {
      path = paths[1],
      paths = paths,
      vector_path = vec,
      width = w,
      height = h,
      dpi = meta.dpi,
      kind = meta.kind,
      title = meta.title,
      text = combined,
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
  local args = { latex = latex, title = title }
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
  M.call_tool("render_latex", args, { kind = "latex", title = title, dpi = args.dpi }, cb)
end

---@param code string
---@param opts? table
---@param cb fun(err: string?, result: LtxRenderResult?)
function M.render_tikz(code, opts, cb)
  opts = opts or {}
  local cfg = config.get()
  local title = opts.title or "TikZ"
  local args = { code = code, title = title }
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
  M.call_tool("render_tikz", args, { kind = "tikz", title = title, dpi = args.dpi or 220 }, cb)
end

return M
