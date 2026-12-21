if vim.g.loaded_ltx == 1 then
  return
end
vim.g.loaded_ltx = 1

vim.filetype.add({
  extension = {
    tikz = "tikz",
  },
})

local function ltx()
  return require("ltx")
end

vim.api.nvim_create_user_command("Ltx", function(opts)
  local pin = opts.bang
  local args = vim.trim(opts.args or "")
  if args ~= "" then
    ltx().render(args, { pin = pin })
  elseif opts.range > 0 then
    ltx().preview_range(nil, opts.line1, opts.line2, { pin = pin })
  else
    ltx().preview_cursor({ pin = pin })
  end
end, {
  nargs = "*",
  range = true,
  bang = true,
  desc = "Preview LaTeX/TikZ (arg, selection, or under cursor); add ! to pin",
})

vim.api.nvim_create_user_command("LtxTikz", function(opts)
  local pin = opts.bang
  local args = vim.trim(opts.args or "")
  if args ~= "" then
    ltx().render_tikz(args, { pin = pin })
  elseif opts.range > 0 then
    ltx().preview_range("tikz", opts.line1, opts.line2, { pin = pin })
  else
    local buf = vim.api.nvim_get_current_buf()
    local pos = vim.api.nvim_win_get_cursor(0)
    local span = require("ltx.scan").at_cursor(buf, pos[1], pos[2])
    if span and span.kind ~= "image" then
      ltx().render_tikz(span.text, { buf = buf, pin = pin, title = span.title or "TikZ" })
    else
      local all = vim.api.nvim_buf_get_lines(buf, 0, -1, false)
      ltx().render_tikz(table.concat(all, "\n"), { pin = pin })
    end
  end
end, {
  nargs = "*",
  range = true,
  bang = true,
  desc = "Preview TikZ (arg, selection, span under cursor, or buffer); add ! to pin",
})

vim.api.nvim_create_user_command("LtxWatch", function(opts)
  local arg = vim.trim(opts.args or ""):lower()
  local layout = opts.bang and "float" or (arg == "float" or arg == "split") and arg or nil
  ltx().watch({ layout = layout })
end, {
  nargs = "?",
  bang = true,
  complete = function()
    return { "split", "float" }
  end,
  desc = "Open live viewer watching ltx MCP renders (split or float; ! for float)",
})

vim.api.nvim_create_user_command("LtxWatchToggle", function()
  ltx().watch_toggle()
end, { desc = "Toggle live ltx MCP render viewer" })

vim.api.nvim_create_user_command("LtxWatchStop", function()
  ltx().watch_stop()
end, { desc = "Stop watching ltx MCP renders and close viewer" })

vim.api.nvim_create_user_command("LtxLatest", function(opts)
  ltx().latest({ pin = opts.bang })
end, { bang = true, desc = "Preview the most recent ltx MCP render; add ! to pin" })

vim.api.nvim_create_user_command("LtxPick", function()
  ltx().pick()
end, { desc = "Pick a recent ltx MCP render to preview" })

vim.api.nvim_create_user_command("LtxToggle", function()
  ltx().inline_toggle(0)
end, { desc = "Toggle inline ltx rendering in the current buffer (closes side-by-side split)" })

vim.api.nvim_create_user_command("LtxSplit", function(opts)
  local arg = vim.trim(opts.args or ""):lower()
  local pos = opts.bang and "below" or ((arg == "right" or arg == "below") and arg or nil)
  ltx().split_open(0, { position = pos })
end, {
  nargs = "?",
  bang = true,
  complete = function()
    return { "right", "below" }
  end,
  desc = "Open side-by-side rendered view for the current buffer (right or below; ! for below)",
})

vim.api.nvim_create_user_command("LtxSplitToggle", function(opts)
  local arg = vim.trim(opts.args or ""):lower()
  local pos = opts.bang and "below" or ((arg == "right" or arg == "below") and arg or nil)
  ltx().split_toggle(0, { position = pos })
end, {
  nargs = "?",
  bang = true,
  complete = function()
    return { "right", "below" }
  end,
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
  complete = function()
    return { "inline", "split", "side-by-side", "off" }
  end,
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
end, { desc = "Restart the background ltx --mcp server" })
