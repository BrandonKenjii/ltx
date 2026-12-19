local spans = require("ltx.scan.spans")

local M = {}

local TIKZ_PREAMBLE_CMDS = {
  usetikzlibrary = 1,
  usepgflibrary = 1,
  usepgfplotslibrary = 1,
  useforestlibrary = 1,
  tikzset = 1,
  pgfplotsset = 1,
  ctikzset = 1,
  forestset = 1,
  colorlet = 2,
  definecolor = 3,
}

---@param str string
---@param pos integer 1-indexed
---@return integer
local function skip_ws_and_comments(str, pos)
  local n = #str
  while pos <= n do
    local ch = str:sub(pos, pos)
    if ch == " " or ch == "\t" or ch == "\r" or ch == "\n" then
      pos = pos + 1
    elseif ch == "%" and not spans.is_escaped(str, pos) then
      local nl = str:find("\n", pos + 1, true)
      pos = nl and (nl + 1) or (n + 1)
    else
      break
    end
  end
  return pos
end

---@param str string
---@param pos integer 1-indexed (must point at `{` or `[`)
---@param open_ch string
---@param close_ch string
---@return integer? next_pos
local function scan_balanced(str, pos, open_ch, close_ch)
  if str:sub(pos, pos) ~= open_ch then
    return nil
  end
  local depth = 0
  local n = #str
  local i = pos
  while i <= n do
    local ch = str:sub(i, i)
    if ch == "\\" then
      i = i + 2
    elseif ch == "%" then
      local nl = str:find("\n", i + 1, true)
      i = nl and (nl + 1) or (n + 1)
    elseif ch == open_ch then
      depth = depth + 1
      i = i + 1
    elseif ch == close_ch then
      depth = depth - 1
      i = i + 1
      if depth == 0 then
        return i
      end
    else
      i = i + 1
    end
  end
  return nil
end

---Extract safe TikZ library/style/color directives from a .tex document preamble.
---@param lines string[]
---@return string
function M.extract_tex_preamble(lines)
  local head_lines = {} ---@type string[]
  local found_doc = false
  for _, line in ipairs(lines) do
    if not spans.is_tex_comment(line) and line:find("\\begin{document}", 1, true) then
      found_doc = true
      local before = line:match("^(.-)\\begin%{document%}")
      if before and before:match("%S") then
        head_lines[#head_lines + 1] = before
      end
      break
    end
    head_lines[#head_lines + 1] = line
    if #head_lines >= 400 then
      break
    end
  end
  if not found_doc or #head_lines == 0 then
    return ""
  end

  local head = table.concat(head_lines, "\n")
  local out = {} ---@type string[]
  local n = #head
  local i = 1
  while i <= n do
    i = skip_ws_and_comments(head, i)
    if i > n then
      break
    end
    if head:sub(i, i) == "\\" then
      local s, e, cmd = head:find("^\\([A-Za-z]+)", i)
      if cmd == "tikzstyle" then
        local eq = head:find("=", e + 1, true)
        local p = eq and skip_ws_and_comments(head, eq + 1) or nil
        local nxt = p and scan_balanced(head, p, "[", "]") or nil
        if nxt then
          out[#out + 1] = vim.trim(head:sub(s, nxt - 1))
          i = nxt
        else
          i = e + 1
        end
      elseif cmd and TIKZ_PREAMBLE_CMDS[cmd] then
        local p = skip_ws_and_comments(head, e + 1)
        if cmd == "definecolor" and head:sub(p, p) == "[" then
          p = skip_ws_and_comments(head, scan_balanced(head, p, "[", "]") or p)
        end
        local ok = true
        for _ = 1, TIKZ_PREAMBLE_CMDS[cmd] do
          p = skip_ws_and_comments(head, p)
          local nxt = scan_balanced(head, p, "{", "}")
          if not nxt then
            ok = false
            break
          end
          p = nxt
        end
        if ok then
          out[#out + 1] = vim.trim(head:sub(s, p - 1))
          i = p
        else
          i = e + 1
        end
      else
        i = (e or i) + 1
      end
    else
      local nl = head:find("\n", i + 1, true)
      i = nl and (nl + 1) or (n + 1)
    end
  end
  return table.concat(out, "\n")
end

---@param buf integer
---@return string
function M.tex_preamble_for_buf(buf)
  if not vim.api.nvim_buf_is_valid(buf) then
    return ""
  end
  local ft = vim.bo[buf].filetype
  if ft ~= "tex" and ft ~= "plaintex" and ft ~= "latex" then
    return ""
  end
  local tick = vim.api.nvim_buf_get_changedtick(buf)
  if vim.b[buf].ltx_preamble_tick == tick and type(vim.b[buf].ltx_preamble_val) == "string" then
    return vim.b[buf].ltx_preamble_val
  end
  local limit = math.min(vim.api.nvim_buf_line_count(buf), 400)
  local lines = vim.api.nvim_buf_get_lines(buf, 0, limit, false)
  local pre = M.extract_tex_preamble(lines)
  vim.b[buf].ltx_preamble_tick = tick
  vim.b[buf].ltx_preamble_val = pre
  return pre
end

---@param src string
---@param buf integer
---@return string
function M.with_tex_preamble(src, buf)
  if src:find("\\documentclass", 1, true) or src:find("\\begin{document}", 1, true) then
    return src
  end
  local pre = M.tex_preamble_for_buf(buf)
  return pre ~= "" and (pre .. "\n" .. src) or src
end

return M
