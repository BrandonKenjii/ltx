local spans_mod = require("ltx.scan.spans")

local M = {}

---@param str string
---@return string
local function url_decode(str)
  return (str:gsub("%%(%x%x)", function(hex)
    return string.char(tonumber(hex, 16))
  end))
end

---@param raw string
---@param buf integer
---@return string?
local function resolve_png_target(raw, buf)
  local target = vim.trim(raw):gsub("^<", ""):gsub(">$", "")
  if target:find("^file://") then
    target = url_decode(target:gsub("^file://localhost", ""):gsub("^file://", ""))
  elseif target:find("^%w+://") then
    return nil
  else
    target = url_decode(target)
  end
  if not target:lower():match("%.png$") then
    return nil
  end
  target = vim.fs.normalize(target)
  if not target:find("^/") then
    local buf_name = vim.api.nvim_buf_get_name(buf)
    if buf_name ~= "" then
      local rel = vim.fs.normalize(vim.fs.dirname(buf_name) .. "/" .. target)
      if vim.fn.filereadable(rel) == 1 then
        return rel
      end
    end
    local cwd_rel = vim.fs.normalize(vim.fn.getcwd() .. "/" .. target)
    return vim.fn.filereadable(cwd_rel) == 1 and cwd_rel or nil
  end
  return vim.fn.filereadable(target) == 1 and target or nil
end

---@param buf integer
---@param row integer 1-indexed
---@param col integer 0-indexed
---@return LtxSpan?
local function image_at_cursor(buf, row, col)
  local line = vim.api.nvim_buf_get_lines(buf, row - 1, row, false)[1]
  if not line then
    return nil
  end
  local col1 = col + 1

  -- Markdown link/image: ![alt](target) or [label](target)
  local pos = 1
  while true do
    local s, e, alt, target = line:find("(!?%[[^%]]*%])%(([^%)]+)%)", pos)
    if not s then
      break
    end
    if col1 >= s and col1 <= e then
      local resolved = resolve_png_target(target, buf)
      if resolved then
        local label = alt:gsub("^!?%[", ""):gsub("%]$", "")
        return {
          kind = "image",
          text = resolved,
          title = label ~= "" and label or vim.fs.basename(resolved),
          start_row = row,
          start_col = s - 1,
          end_row = row,
          end_col = e,
          display = true,
        }
      end
    end
    pos = e + 1
  end

  -- Bare file://.../foo.png, /abs/path/foo.png, or ~/.../foo.png
  pos = 1
  while true do
    local s, e, tok = line:find("([^%s%[%]%(%)<>\"'`]+)", pos)
    if not s then
      break
    end
    if col1 >= s and col1 <= e then
      local resolved = resolve_png_target(tok:gsub("[.,;:]+$", ""), buf)
      if resolved then
        return {
          kind = "image",
          text = resolved,
          title = vim.fs.basename(resolved),
          start_row = row,
          start_col = s - 1,
          end_row = row,
          end_col = e,
          display = true,
        }
      end
    end
    pos = e + 1
  end
  return nil
end

---@param span LtxSpan
---@param row integer 1-indexed
---@param col integer 0-indexed
---@return boolean
local function contains(span, row, col)
  if row < span.start_row or row > span.end_row then
    return false
  end
  if row == span.start_row and col < span.start_col then
    return false
  end
  if row == span.end_row then
    local max_end = (span.start_row == span.end_row)
      and math.max(span.end_col, span.start_col + 1)
      or math.max(span.end_col, 1)
    if col >= max_end then
      return false
    end
  end
  return true
end

---@param buf integer
---@param row integer 1-indexed
---@param col integer 0-indexed
---@return LtxSpan?
function M.at_cursor(buf, row, col)
  local img = image_at_cursor(buf, row, col)
  if img then
    return img
  end

  local total = vim.api.nvim_buf_line_count(buf)
  local scan_start = total > 5000 and math.max(1, row - 250) or 1
  local scan_end = math.min(total, row + 200)
  local lines = vim.api.nvim_buf_get_lines(buf, scan_start - 1, scan_end, false)
  local spans = spans_mod.find_spans(lines, {
    line_offset = scan_start - 1,
    filetype = vim.bo[buf].filetype,
    from_row = row,
    to_row = row,
  })

  local best = nil ---@type LtxSpan?
  local best_size = math.huge
  for _, s in ipairs(spans) do
    if contains(s, row, col) then
      local size = (s.end_row - s.start_row) * 10000 + (s.end_col - s.start_col)
      if size < best_size then
        best = s
        best_size = size
      end
    end
  end
  if best then
    return best
  end

  -- For .tikz buffers, fall back to rendering the whole buffer
  if vim.bo[buf].filetype == "tikz" then
    local all = vim.api.nvim_buf_get_lines(buf, 0, -1, false)
    local text = vim.trim(table.concat(all, "\n"))
    if text ~= "" then
      local name = vim.api.nvim_buf_get_name(buf)
      return {
        kind = "tikz",
        text = text,
        title = name ~= "" and vim.fs.basename(name) or "TikZ",
        start_row = 1,
        start_col = 0,
        end_row = total,
        end_col = #(all[total] or ""),
        display = true,
      }
    end
  end
  return nil
end

---Extract the visual selection or an explicit 1-indexed line range from a buffer.
---@param buf integer
---@param line1? integer
---@param line2? integer
---@return string
function M.get_range_text(buf, line1, line2)
  local s = vim.api.nvim_buf_get_mark(buf, "<")
  local e = vim.api.nvim_buf_get_mark(buf, ">")
  local vmode = vim.fn.visualmode()
  local last_cmd = vim.fn.histget(":", -1) or ""
  local from_visual = (not line1 and not line2) or last_cmd:find("^%s*'<,'>") ~= nil
  if from_visual and line1 and line2 and s[1] == line1 and e[1] == line2 and vmode == "v" then
    local end_line = vim.api.nvim_buf_get_lines(buf, e[1] - 1, e[1], false)[1] or ""
    local ecol = math.min(#end_line, e[2] + 1)
    if e[2] < #end_line and vim.str_utf_end then
      local ok_u, rem = pcall(vim.str_utf_end, end_line, e[2] + 1)
      if ok_u and type(rem) == "number" and rem > 0 then
        ecol = math.min(#end_line, e[2] + 1 + rem)
      end
    end
    local scol = math.max(0, s[2])
    if s[1] == e[1] and ecol < scol then
      scol, ecol = ecol, scol
    end
    local ok, chunk = pcall(vim.api.nvim_buf_get_text, buf, s[1] - 1, scol, e[1] - 1, ecol, {})
    if ok and #chunk > 0 then
      return table.concat(chunk, "\n")
    end
  end
  local l1 = math.max(1, line1 or s[1] or 1)
  local l2 = math.max(l1, line2 or e[1] or l1)
  return table.concat(vim.api.nvim_buf_get_lines(buf, l1 - 1, l2, false), "\n")
end

return M
