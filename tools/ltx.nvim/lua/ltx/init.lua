local client = require("ltx.client")
local config = require("ltx.config")
local display = require("ltx.display")
local inline = require("ltx.inline")
local scan = require("ltx.scan")
local split = require("ltx.split")
local ui = require("ltx.ui")

local M = {}

local setup_augroup = nil ---@type integer?

---@param opts? table
function M.setup(opts)
  local cfg = config.setup(opts)
  display.reset_env()
  client.clear_cache()

  if setup_augroup then
    pcall(vim.api.nvim_del_augroup_by_id, setup_augroup)
    setup_augroup = nil
  end
  if cfg.inline.auto and cfg.inline.filetypes and #cfg.inline.filetypes > 0 then
    setup_augroup = vim.api.nvim_create_augroup("ltx.auto_inline", { clear = true })
    vim.api.nvim_create_autocmd("FileType", {
      group = setup_augroup,
      pattern = cfg.inline.filetypes,
      callback = function(ev)
        if display.env().placeholders then
          inline.enable(ev.buf)
        end
      end,
    })
    -- Also attach to any matching buffer already loaded before setup() ran
    if display.env().placeholders then
      local allowed = {} ---@type table<string, boolean>
      for _, ft in ipairs(cfg.inline.filetypes) do
        allowed[ft] = true
      end
      for _, b in ipairs(vim.api.nvim_list_bufs()) do
        if vim.api.nvim_buf_is_loaded(b) and allowed[vim.bo[b].filetype] then
          inline.enable(b)
        end
      end
    end
  end
end

---@param path string
---@param opts? { title?: string, pin?: boolean, center?: boolean, enter?: boolean }
function M.preview_file(path, opts)
  opts = opts or {}
  local resolved = vim.fs.normalize(path)
  if vim.fn.filereadable(resolved) ~= 1 then
    vim.notify("ltx.nvim: file not found: " .. resolved, vim.log.levels.ERROR)
    return
  end
  ui.show_preview({
    path = resolved,
    title = opts.title or vim.fs.basename(resolved),
    kind = "image",
  }, {
    pin = opts.pin,
    center = opts.center,
    enter = opts.enter,
    pixel_scale = config.get().scale,
  })
end

---@param kind "latex"|"tikz"|"typst"
---@param source string
---@param opts? table
local function render_and_preview(kind, source, opts)
  opts = opts or {}
  local trimmed = vim.trim(source or "")
  if trimmed == "" then
    vim.notify("ltx.nvim: nothing to render", vim.log.levels.WARN)
    return
  end

  local cfg = config.get()
  local default_title = kind == "tikz" and "TikZ" or (kind == "typst" and "Typst" or "LaTeX")
  local title = opts.title or default_title
  local is_display = opts.display ~= false
  local seq = ui.begin_loading(title)

  local function on_done(err, res)
    if not ui.is_current_seq(seq) then
      return
    end
    if err or not res then
      ui.cancel_loading(seq)
      vim.notify("ltx render error: " .. tostring(err or "unknown error"), vim.log.levels.ERROR)
      return
    end
    ui.show_preview({
      path = res.path,
      title = title,
      kind = kind,
      width = res.width,
      height = res.height,
    }, {
      seq = seq,
      pin = opts.pin,
      center = opts.center,
      enter = opts.enter,
      pixel_scale = 1.0,
    })
  end

  if kind == "tikz" then
    local dpi = opts.dpi or cfg.tikz_dpi or display.auto_dpi("tikz", true)
    client.render_tikz(trimmed, vim.tbl_extend("force", opts, { dpi = dpi, title = title }), on_done)
  elseif kind == "typst" then
    local req_opts = vim.tbl_extend("force", opts, { display = is_display, title = title })
    if not opts.dpi and not cfg.typst_dpi then
      local sz = display.term_size()
      if cfg.optical ~= false and sz.detected then
        req_opts.cell_height = sz.cell_height
        req_opts.scale = cfg.scale
      else
        req_opts.dpi = display.auto_dpi("latex", is_display)
      end
    end
    client.render_typst(trimmed, req_opts, on_done)
  else
    local req_opts = vim.tbl_extend("force", opts, { display = is_display, title = title })
    if not opts.dpi and not cfg.dpi then
      local sz = display.term_size()
      if cfg.optical ~= false and sz.detected then
        req_opts.cell_height = sz.cell_height
        req_opts.scale = cfg.scale
      else
        req_opts.dpi = display.auto_dpi("latex", is_display)
      end
    end
    client.render_latex(trimmed, req_opts, on_done)
  end
end

---@param expr string
---@param opts? table
function M.render_latex(expr, opts)
  render_and_preview("latex", expr, opts)
end

---@param source string
---@param opts? table
function M.render_tikz(source, opts)
  opts = opts or {}
  local code = opts.buf and scan.with_tex_preamble(source, opts.buf) or source
  render_and_preview("tikz", code, opts)
end

---@param source string
---@param opts? table
function M.render_typst(source, opts)
  opts = opts or {}
  local req_opts = opts
  if opts.preamble == nil then
    local buf = split.resolve_src_buf(opts.buf or 0)
    local pre = scan.typst_preamble_for_buf(buf)
    if pre ~= "" then
      req_opts = vim.tbl_extend("force", opts, { preamble = pre })
    end
  end
  render_and_preview("typst", source, req_opts)
end

---@param source string
---@param opts? table
function M.render(source, opts)
  local kind = scan.is_diagram(source) and "tikz" or "latex"
  render_and_preview(kind, source, opts)
end

---@param opts? table
function M.preview_cursor(opts)
  opts = opts or {}
  local cur_buf = vim.api.nvim_get_current_buf()
  local buf = split.resolve_src_buf(cur_buf)
  local pos = vim.api.nvim_win_get_cursor(0)
  local span = scan.at_cursor(buf, pos[1], pos[2])
  if not span then
    vim.notify("ltx.nvim: no LaTeX, Typst, TikZ, or PNG image under cursor", vim.log.levels.INFO)
    return
  end
  if span.kind == "image" then
    M.preview_file(span.text, { title = span.title, pin = opts.pin, center = opts.center, enter = opts.enter })
    return
  end
  local req_opts = vim.tbl_extend("force", opts, { display = span.display, snippet = span.snippet, title = span.title })
  if span.kind == "typst" and req_opts.preamble == nil then
    local pre = scan.typst_preamble_for_buf(buf)
    if pre ~= "" then
      req_opts.preamble = pre
    end
  end
  local src = span.kind == "tikz" and scan.with_tex_preamble(span.text, buf) or span.text
  render_and_preview(span.kind, src, req_opts)
end

---@param kind? "latex"|"tikz"|"typst"
---@param line1? integer
---@param line2? integer
---@param opts? table
function M.preview_range(kind, line1, line2, opts)
  opts = opts or {}
  local cur_buf = vim.api.nvim_get_current_buf()
  local buf = split.resolve_src_buf(cur_buf)
  local text = vim.trim(scan.get_range_text(cur_buf, line1, line2))
  if text == "" then
    vim.notify("ltx.nvim: selection is empty", vim.log.levels.WARN)
    return
  end
  local chosen = kind
  if not chosen then
    if vim.bo[buf].filetype == "typst" then
      chosen = "typst"
    else
      chosen = scan.is_diagram(text) and "tikz" or "latex"
    end
  end
  local req_opts = opts
  if chosen == "tikz" then
    text = scan.with_tex_preamble(text, buf)
  elseif chosen == "typst" and opts.preamble == nil then
    local pre = scan.typst_preamble_for_buf(buf)
    if pre ~= "" then
      req_opts = vim.tbl_extend("force", opts, { preamble = pre })
    end
  end
  render_and_preview(chosen, text, req_opts)
end

---@param buf? integer
function M.inline_enable(buf)
  local target = split.resolve_src_buf(buf)
  split.close(target)
  inline.enable(target)
end

---@param buf? integer
function M.inline_disable(buf)
  inline.disable(split.resolve_src_buf(buf))
end

---@param buf? integer
function M.inline_toggle(buf)
  local target = split.resolve_src_buf(buf)
  local was_on = inline.is_enabled(target)
  if not was_on then
    split.close(target)
  end
  local on = inline.toggle(target)
  if on or was_on then
    vim.notify("ltx inline rendering: " .. (on and "ON" or "OFF"), vim.log.levels.INFO)
  end
end

---@param buf? integer
---@param opts? { position?: "right"|"below", focus?: boolean }
function M.split_open(buf, opts)
  split.open(buf, opts)
end

---@param buf? integer
function M.split_close(buf)
  split.close(buf)
end

---@param buf? integer
---@param opts? { position?: "right"|"below", focus?: boolean }
function M.split_toggle(buf, opts)
  local target = split.resolve_src_buf(buf)
  local was_on = split.is_enabled(target)
  local on = split.toggle(target, opts)
  if on or was_on then
    vim.notify("ltx side-by-side: " .. (on and "ON" or "OFF"), vim.log.levels.INFO)
  end
end

---@param mode "inline"|"split"|"side-by-side"|"off"
---@param buf? integer
---@param opts? { position?: "right"|"below", focus?: boolean }
function M.set_mode(mode, buf, opts)
  local target = split.resolve_src_buf(buf)
  local m = (mode or ""):lower()
  if m == "inline" then
    split.close(target)
    if inline.enable(target) then
      vim.notify("ltx mode: inline", vim.log.levels.INFO)
    end
  elseif m == "split" or m == "side-by-side" then
    inline.disable(target)
    if split.open(target, opts) then
      vim.notify("ltx mode: side-by-side", vim.log.levels.INFO)
    end
  elseif m == "off" then
    split.close(target)
    inline.disable(target)
    vim.notify("ltx mode: off", vim.log.levels.INFO)
  else
    vim.notify("ltx.nvim: invalid mode (use inline, split, or off)", vim.log.levels.ERROR)
  end
end

---@param buf? integer
---@param all? boolean
function M.clear(buf, all)
  if all then
    ui.close_preview()
    split.close_all()
    inline.clear_all()
  else
    local target = split.resolve_src_buf(buf)
    split.close(target)
    inline.disable(target)
  end
end

function M.close()
  ui.close_preview()
end

function M.restart()
  client.restart()
  vim.notify("ltx render worker restarted", vim.log.levels.INFO)
end

function M.status()
  return {
    client = client.status(),
    env = display.env(),
    term_size = display.term_size(),
    inline_active = inline.is_enabled(0),
    split_active = split.is_enabled(0),
  }
end

return M
