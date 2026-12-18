local M = {}

local DIAGRAM_ENVS = {
  tikzpicture = true,
  tikzcd = true,
  pgfpicture = true,
  circuitikz = true,
  forest = true,
  axis = true,
  semilogxaxis = true,
  semilogyaxis = true,
  loglogaxis = true,
  polaraxis = true,
  groupplot = true,
}

local MATH_ENVS = {
  equation = true,
  ["equation*"] = true,
  align = true,
  ["align*"] = true,
  alignat = true,
  ["alignat*"] = true,
  gather = true,
  ["gather*"] = true,
  multline = true,
  ["multline*"] = true,
  flalign = true,
  ["flalign*"] = true,
  eqnarray = true,
  ["eqnarray*"] = true,
  displaymath = true,
  cd = true,
  CD = true,
}
for k in pairs(DIAGRAM_ENVS) do
  MATH_ENVS[k] = true
end

local TIKZ_LANGS = {
  tikz = true,
  tikzcd = true,
  ["tikz-cd"] = true,
  pgfplots = true,
  circuitikz = true,
  forest = true,
}

local LATEX_LANGS = {
  math = true,
  latex = true,
  tex = true,
}

---@class LtxSpan
---@field kind "latex"|"tikz"|"image"
---@field text string
---@field start_row integer 1-indexed inclusive
---@field start_col integer 0-indexed inclusive
---@field end_row integer 1-indexed inclusive
---@field end_col integer 0-indexed exclusive
---@field display boolean
---@field title? string

---@param text string
---@return boolean
function M.is_diagram(text)
  for env in text:gmatch("\\begin%{([%w%*%-]+)%}") do
    if DIAGRAM_ENVS[env] then
      return true
    end
  end
  if text:find("\\documentclass", 1, true) then
    return true
  end
  return false
end

---@param str string
---@param idx integer 1-indexed byte position
---@return boolean
local function is_escaped(str, idx)
  local count = 0
  local i = idx - 1
  while i >= 1 and str:byte(i) == 92 do -- '\\'
    count = count + 1
    i = i - 1
  end
  return (count % 2) == 1
end

---@param str string
---@return string
local function url_decode(str)
  return (str:gsub("%%(%x%x)", function(hex)
    return string.char(tonumber(hex, 16))
  end))
end

---@param line string
---@return boolean
local function is_tex_comment(line)
  return line:match("^%s*%%") ~= nil
end

---Scan lines for math, TikZ, and fenced latex/tikz blocks.
---@param lines string[]
---@param opts? { line_offset?: integer, filetype?: string, from_row?: integer, to_row?: integer }
---@return LtxSpan[]
function M.find_spans(lines, opts)
  opts = opts or {}
  local offset = opts.line_offset or 0
  local ft = opts.filetype or ""
  local is_tex_ft = (ft == "tex" or ft == "plaintex" or ft == "latex" or ft == "tikz")
  local from_row = opts.from_row or 1
  local to_row = opts.to_row or (#lines + offset)
  local spans = {} ---@type LtxSpan[]

  local n = #lines
  local lidx = 1

  while lidx <= n do
    local line = lines[lidx]
    local row = lidx + offset

    -- Skip full-line TeX comments in TeX/TikZ buffers
    if is_tex_ft and is_tex_comment(line) then
      lidx = lidx + 1
    else
      -- 1. Fenced code blocks (Markdown)
      local fence_marks, fence_info = line:match("^%s*(```+)%s*(.*)$")
      if not fence_marks then
        fence_marks, fence_info = line:match("^%s*(~~~+)%s*(.*)$")
      end
      if fence_marks then
        local fchar = fence_marks:sub(1, 1)
        local flen = #fence_marks
        local lang = (fence_info:match("^([%w_%-]+)") or ""):lower()
        local start_l = lidx
        local body = {} ---@type string[]
        lidx = lidx + 1
        while lidx <= n do
          local cl = lines[lidx]
          local close_marks = cl:match("^%s*([" .. fchar .. "]+)%s*$")
          if close_marks and #close_marks >= flen then
            break
          end
          body[#body + 1] = cl
          lidx = lidx + 1
        end
        local end_l = math.min(lidx, n)
        local srow = start_l + offset
        local erow = end_l + offset
        if erow >= from_row and srow <= to_row then
          local content = vim.trim(table.concat(body, "\n"))
          if content ~= "" then
            if TIKZ_LANGS[lang] then
              spans[#spans + 1] = {
                kind = "tikz",
                text = content,
                start_row = srow,
                start_col = 0,
                end_row = erow,
                end_col = #lines[end_l],
                display = true,
                title = lang,
              }
            elseif LATEX_LANGS[lang] then
              spans[#spans + 1] = {
                kind = M.is_diagram(content) and "tikz" or "latex",
                text = content,
                start_row = srow,
                start_col = 0,
                end_row = erow,
                end_col = #lines[end_l],
                display = true,
                title = M.is_diagram(content) and "TikZ" or "LaTeX",
              }
            end
          end
        end
        lidx = lidx + 1
      else
        -- 2. Scan within line (and allow multi-line \begin{...}, \[...\], $$...$$)
        local i = 1
        local len = #line
        local jumped_to = nil ---@type integer?

        while i <= len do
          local ch = line:sub(i, i)

          -- Inline code span `...` (outside TeX buffers)
          if ch == "`" and not is_tex_ft and not is_escaped(line, i) then
            local j = i
            while j <= len and line:sub(j, j) == "`" do
              j = j + 1
            end
            local ticks = line:sub(i, j - 1)
            local close = line:find(ticks, j, true)
            if close then
              i = close + #ticks
            else
              i = j
            end
          -- Inline TeX comment %
          elseif ch == "%" and is_tex_ft and not is_escaped(line, i) then
            break
          -- Backslash environments & \[...\], \(...\)
          elseif ch == "\\" and not is_escaped(line, i) then
            local next_ch = line:sub(i + 1, i + 1)
            local env = line:match("^\\begin%{([%w%*]+)%}", i)
            if env and MATH_ENVS[env] then
              local end_tok = "\\end{" .. env .. "}"
              local end_l = lidx
              local end_pos = nil ---@type integer?
              local search_from = i + #env + 8
              while end_l <= n do
                local cur = lines[end_l]
                local k = cur:find(end_tok, search_from, true)
                while k and is_escaped(cur, k) do
                  k = cur:find(end_tok, k + 1, true)
                end
                if k then
                  end_pos = k + #end_tok - 1
                  break
                end
                end_l = end_l + 1
                search_from = 1
              end
              if end_pos then
                local srow = row
                local erow = end_l + offset
                if erow >= from_row and srow <= to_row then
                  local parts = {} ---@type string[]
                  if end_l == lidx then
                    parts[1] = line:sub(i, end_pos)
                  else
                    parts[1] = line:sub(i)
                    for m = lidx + 1, end_l - 1 do
                      parts[#parts + 1] = lines[m]
                    end
                    parts[#parts + 1] = lines[end_l]:sub(1, end_pos)
                  end
                  local text = vim.trim(table.concat(parts, "\n"))
                  spans[#spans + 1] = {
                    kind = DIAGRAM_ENVS[env] and "tikz" or "latex",
                    text = text,
                    start_row = srow,
                    start_col = i - 1,
                    end_row = erow,
                    end_col = end_pos,
                    display = true,
                    title = env,
                  }
                end
                if end_l == lidx then
                  i = end_pos + 1
                else
                  jumped_to = end_l + 1
                  break
                end
              else
                i = i + 1
              end
            elseif next_ch == "[" or next_ch == "(" then
              local is_disp = (next_ch == "[")
              local close_tok = is_disp and "\\]" or "\\)"
              local end_l = lidx
              local end_pos = nil ---@type integer?
              local search_from = i + 2
              local max_l = is_disp and n or lidx
              while end_l <= max_l do
                local cur = lines[end_l]
                local k = cur:find(close_tok, search_from, true)
                while k and is_escaped(cur, k) do
                  k = cur:find(close_tok, k + 1, true)
                end
                if k then
                  end_pos = k + 1
                  break
                end
                end_l = end_l + 1
                search_from = 1
              end
              if end_pos then
                local srow = row
                local erow = end_l + offset
                if erow >= from_row and srow <= to_row then
                  local parts = {} ---@type string[]
                  if end_l == lidx then
                    parts[1] = line:sub(i + 2, end_pos - 2)
                  else
                    parts[1] = line:sub(i + 2)
                    for m = lidx + 1, end_l - 1 do
                      parts[#parts + 1] = lines[m]
                    end
                    parts[#parts + 1] = lines[end_l]:sub(1, end_pos - 2)
                  end
                  local inner = vim.trim(table.concat(parts, "\n"))
                  if inner ~= "" then
                    spans[#spans + 1] = {
                      kind = M.is_diagram(inner) and "tikz" or "latex",
                      text = inner,
                      start_row = srow,
                      start_col = i - 1,
                      end_row = erow,
                      end_col = end_pos,
                      display = is_disp,
                    }
                  end
                end
                if end_l == lidx then
                  i = end_pos + 1
                else
                  jumped_to = end_l + 1
                  break
                end
              else
                i = i + 2
              end
            else
              i = i + 1
            end
          -- Dollar-delimited math: $$...$$ and $...$
          elseif ch == "$" and not is_escaped(line, i) then
            if line:sub(i + 1, i + 1) == "$" then
              if line:sub(i + 2, i + 2) == "$" then
                -- Skip $$$ runs
                while i <= len and line:sub(i, i) == "$" do
                  i = i + 1
                end
              else
                local end_l = lidx
                local end_pos = nil ---@type integer?
                local search_from = i + 2
                while end_l <= n do
                  local cur = lines[end_l]
                  local k = cur:find("$$", search_from, true)
                  while k and (is_escaped(cur, k) or cur:sub(k + 2, k + 2) == "$") do
                    k = cur:find("$$", k + 1, true)
                  end
                  if k then
                    end_pos = k + 1
                    break
                  end
                  end_l = end_l + 1
                  search_from = 1
                end
                if end_pos then
                  local srow = row
                  local erow = end_l + offset
                  if erow >= from_row and srow <= to_row then
                    local parts = {} ---@type string[]
                    if end_l == lidx then
                      parts[1] = line:sub(i + 2, end_pos - 2)
                    else
                      parts[1] = line:sub(i + 2)
                      for m = lidx + 1, end_l - 1 do
                        parts[#parts + 1] = lines[m]
                      end
                      parts[#parts + 1] = lines[end_l]:sub(1, end_pos - 2)
                    end
                    local inner = vim.trim(table.concat(parts, "\n"))
                    if inner ~= "" then
                      spans[#spans + 1] = {
                        kind = M.is_diagram(inner) and "tikz" or "latex",
                        text = inner,
                        start_row = srow,
                        start_col = i - 1,
                        end_row = erow,
                        end_col = end_pos,
                        display = true,
                      }
                    end
                  end
                  if end_l == lidx then
                    i = end_pos + 1
                  else
                    jumped_to = end_l + 1
                    break
                  end
                else
                  i = i + 2
                end
              end
            else
              -- Single-line inline $...$ (Pandoc/GitHub-style rules matching ltx)
              local after_open = line:sub(i + 1, i + 1)
              local rest = line:sub(i + 1)
              local is_currency = not is_tex_ft
                and rest:match("^%d+[%d,%.]*(%f[%s,.;:!?)%]}%z])") ~= nil
                and (
                  rest:match("^%d+%.%d+[%s,.;:!?)%]}]")
                  or rest:match("^%d+%.%d+$")
                  or rest:match("^%d+,%d%d%d[%s,.;:!?)%]}]")
                  or rest:match("^%d+,%d%d%d$")
                  or rest:match("^%d+[%s,.;:!?)%]}]")
                  or rest:match("^%d+$")
                )
              if after_open == "" or after_open:match("%s") or is_currency then
                i = i + 1
              else
                local found = nil ---@type integer?
                for k = i + 1, len do
                  local kc = line:sub(k, k)
                  if kc == "`" and not is_tex_ft then
                    break
                  end
                  if kc == "$" and not is_escaped(line, k) then
                    local before_close = line:sub(k - 1, k - 1)
                    local after_close = line:sub(k + 1, k + 1)
                    if before_close:match("%s") or after_close == "$" or after_close:match("%d") then
                      break
                    end
                    found = k
                    break
                  end
                end
                if found and found > i + 1 then
                  if row >= from_row and row <= to_row then
                    local inner = line:sub(i + 1, found - 1)
                    if inner:match("%S") and (is_tex_ft or not inner:match("^%s*%d+%s*$")) then
                      spans[#spans + 1] = {
                        kind = "latex",
                        text = inner,
                        start_row = row,
                        start_col = i - 1,
                        end_row = row,
                        end_col = found,
                        display = false,
                      }
                    end
                  end
                  i = found + 1
                else
                  i = i + 1
                end
              end
            end
          else
            i = i + 1
          end
        end

        lidx = jumped_to or (lidx + 1)
      end
    end
  end

  return spans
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
  target = vim.fn.expand(target)
  if not target:find("^/") then
    local buf_name = vim.api.nvim_buf_get_name(buf)
    if buf_name ~= "" then
      local rel = vim.fs.normalize(vim.fs.dirname(buf_name) .. "/" .. target)
      if vim.fn.filereadable(rel) == 1 then
        return rel
      end
    end
    local cwd_rel = vim.fs.normalize((vim.fn.getcwd()) .. "/" .. target)
    if vim.fn.filereadable(cwd_rel) == 1 then
      return cwd_rel
    end
    return nil
  end
  target = vim.fs.normalize(target)
  if vim.fn.filereadable(target) == 1 then
    return target
  end
  return nil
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

  -- Bare file://.../foo.png or /abs/path/foo.png or ~/.../foo.png
  pos = 1
  while true do
    local s, e, tok = line:find("([^%s%[%]%(%)<>\"'`]+)", pos)
    if not s then
      break
    end
    if col1 >= s and col1 <= e then
      local cleaned = tok:gsub("[.,;:]+$", "")
      local resolved = resolve_png_target(cleaned, buf)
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
  if row == span.end_row and col >= math.max(span.end_col, span.start_col + 1) then
    return false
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
  local scan_start = 1
  local scan_end = math.min(total, row + 200)
  if total > 5000 then
    scan_start = math.max(1, row - 250)
  end
  local lines = vim.api.nvim_buf_get_lines(buf, scan_start - 1, scan_end, false)
  local spans = M.find_spans(lines, {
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
  if line1 and line2 and s[1] == line1 and e[1] == line2 and vmode == "v" then
    local end_line = vim.api.nvim_buf_get_lines(buf, e[1] - 1, e[1], false)[1] or ""
    local ecol = math.min(#end_line, e[2] + 1)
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
    elseif ch == "%" and not is_escaped(str, pos) then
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
---Stops at `\begin{document}` and skips `\usepackage` (optional heavy packages are
---auto-detected per diagram by `ltx`, and unsupported packages would be rejected).
---@param lines string[]
---@return string
function M.extract_tex_preamble(lines)
  local head_lines = {} ---@type string[]
  local found_doc = false
  for _, line in ipairs(lines) do
    if not is_tex_comment(line) and line:find("\\begin{document}", 1, true) then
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
        local argc = TIKZ_PREAMBLE_CMDS[cmd]
        local p = skip_ws_and_comments(head, e + 1)
        if cmd == "definecolor" and head:sub(p, p) == "[" then
          p = scan_balanced(head, p, "[", "]") or p
          p = skip_ws_and_comments(head, p)
        end
        local ok = true
        for _ = 1, argc do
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

return M
