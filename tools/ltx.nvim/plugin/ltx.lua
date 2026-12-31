if vim.g.loaded_ltx == 1 then
  return
end
vim.g.loaded_ltx = 1

vim.filetype.add({
  extension = {
    tikz = "tikz",
    typ = "typst",
  },
})

local function ltx()
  return require("ltx")
end

local function filter_completions(items)
  return function(arglead)
    local lead = (arglead or ""):lower()
    if lead == "" then
      return items
    end
    return vim.tbl_filter(function(item)
      return vim.startswith(item, lead)
    end, items)
  end
end

local function parse_split_pos(opts)
  if opts.bang then
    return "below", true
  end
  local arg = vim.trim(opts.args or ""):lower()
  if arg == "" then
    return nil, true
  end
  if arg == "right" or arg == "below" then
    return arg, true
  end
  vim.notify(("ltx.nvim: invalid split position %q (expected 'right' or 'below')"):format(arg), vim.log.levels.WARN)
  return nil, false
end

local split_complete = filter_completions({ "right", "below" })

vim.api.nvim_create_user_command("Ltx", function(opts)
  local pin = opts.bang
  local args = vim.trim(opts.args or "")
  if args ~= "" then
    local buf = require("ltx.split").resolve_src_buf(0)
    if vim.bo[buf].filetype == "typst" and not require("ltx.scan").is_diagram(args) then
      ltx().render_typst(args, { buf = buf, pin = pin })
    else
      ltx().render(args, { pin = pin })
    end
  elseif opts.range > 0 then
    ltx().preview_range(nil, opts.line1, opts.line2, { pin = pin })
  else
    ltx().preview_cursor({ pin = pin })
  end
end, {
  nargs = "*",
  range = true,
  bang = true,
  desc = "Preview LaTeX/Typst/TikZ (arg, selection, or under cursor); add ! to pin",
})

vim.api.nvim_create_user_command("LtxTikz", function(opts)
  local pin = opts.bang
  local args = vim.trim(opts.args or "")
  if args ~= "" then
    ltx().render_tikz(args, { pin = pin })
  elseif opts.range > 0 then
    ltx().preview_range("tikz", opts.line1, opts.line2, { pin = pin })
  else
    local buf = require("ltx.split").resolve_src_buf(0)
    local pos = vim.api.nvim_win_get_cursor(0)
    local span = require("ltx.scan").at_cursor(buf, pos[1], pos[2])
    if span and span.kind == "tikz" then
      ltx().render_tikz(span.text, { buf = buf, pin = pin, title = span.title or "TikZ" })
    else
      local all = vim.api.nvim_buf_get_lines(buf, 0, -1, false)
      ltx().render_tikz(table.concat(all, "\n"), { buf = buf, pin = pin })
    end
  end
end, {
  nargs = "*",
  range = true,
  bang = true,
  desc = "Preview TikZ (arg, selection, span under cursor, or buffer); add ! to pin",
})

vim.api.nvim_create_user_command("LtxTypst", function(opts)
  local pin = opts.bang
  local args = vim.trim(opts.args or "")
  local buf = require("ltx.split").resolve_src_buf(0)
  if args ~= "" then
    ltx().render_typst(args, { buf = buf, pin = pin })
  elseif opts.range > 0 then
    ltx().preview_range("typst", opts.line1, opts.line2, { pin = pin })
  else
    local pos = vim.api.nvim_win_get_cursor(0)
    local span = require("ltx.scan").at_cursor(buf, pos[1], pos[2])
    if span and span.kind == "typst" then
      ltx().render_typst(
        span.text,
        { buf = buf, pin = pin, display = span.display, snippet = span.snippet, title = span.title or "Typst" }
      )
    else
      local all = vim.api.nvim_buf_get_lines(buf, 0, -1, false)
      ltx().render_typst(table.concat(all, "\n"), { buf = buf, pin = pin, snippet = true })
    end
  end
end, {
  nargs = "*",
  range = true,
  bang = true,
  desc = "Preview Typst (arg, selection, span under cursor, or buffer); add ! to pin",
})

vim.api.nvim_create_user_command("LtxToggle", function()
  ltx().inline_toggle(0)
end, { desc = "Toggle inline ltx rendering in the current buffer (closes side-by-side split)" })

vim.api.nvim_create_user_command("LtxSplit", function(opts)
  local pos, ok = parse_split_pos(opts)
  if ok then
    ltx().split_open(0, { position = pos })
  end
end, {
  nargs = "?",
  bang = true,
  complete = split_complete,
  desc = "Open side-by-side rendered view for the current buffer (right or below; ! for below)",
})

vim.api.nvim_create_user_command("LtxSplitToggle", function(opts)
  local pos, ok = parse_split_pos(opts)
  if ok then
    ltx().split_toggle(0, { position = pos })
  end
end, {
  nargs = "?",
  bang = true,
  complete = split_complete,
  desc = "Toggle side-by-side rendered view for the current buffer (! for below)",
})

vim.api.nvim_create_user_command("LtxSplitStop", function()
  ltx().split_close(0)
end, { desc = "Close side-by-side rendered view for the current buffer" })

vim.api.nvim_create_user_command("LtxMode", function(opts)
  local arg = vim.trim(opts.args or ""):lower()
  ltx().set_mode(arg, 0)
end, {
  nargs = 1,
  complete = filter_completions({ "inline", "split", "side-by-side", "off" }),
  desc = "Switch current buffer rendering mode (inline, split/side-by-side, or off)",
})

vim.api.nvim_create_user_command("LtxClear", function(opts)
  ltx().clear(0, opts.bang)
end, { bang = true, desc = "Clear inline and side-by-side ltx renders in current buffer (! for all)" })

vim.api.nvim_create_user_command("LtxClose", function()
  ltx().close()
end, { desc = "Close the ltx preview window" })

vim.api.nvim_create_user_command("LtxRestart", function()
  ltx().restart()
end, { desc = "Restart the background ltx render worker" })
