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

local TYPST_LANGS = {
  typst = true,
  typ = true,
}

---@class LtxSpan
---@field kind "latex"|"tikz"|"typst"|"image"
---@field text string
---@field start_row integer 1-indexed inclusive
---@field start_col integer 0-indexed inclusive
---@field end_row integer 1-indexed inclusive
---@field end_col integer 0-indexed exclusive
---@field display boolean
---@field snippet? boolean
---@field title? string

---@param text string
---@return boolean
function M.is_diagram(text)
  for env in text:gmatch("\\begin%{([%w%*%-]+)%}") do
    if DIAGRAM_ENVS[env] then
      return true
    end
  end
  return text:find("\\documentclass", 1, true) ~= nil
end

---@param str string
---@param idx integer 1-indexed byte position
---@return boolean
function M.is_escaped(str, idx)
  local count = 0
  local i = idx - 1
  while i >= 1 and str:byte(i) == 92 do -- '\\'
    count = count + 1
    i = i - 1
  end
  return (count % 2) == 1
end

---@param line string
---@return boolean
function M.is_tex_comment(line)
  return line:match("^%s*%%") ~= nil
end

---@param lines string[]
---@param start_l integer
---@param start_col1 integer
---@param end_l integer
---@param end_col1 integer
---@return string
local function slice_lines(lines, start_l, start_col1, end_l, end_col1)
  if end_l == start_l then
    return vim.trim(lines[start_l]:sub(start_col1, end_col1))
  end
  local in_bq = lines[start_l]:sub(1, math.max(0, start_col1 - 1)):match("^%s*>") ~= nil
  local function strip_bq(s)
    return in_bq and (s:gsub("^%s*>+%s?", "")) or s
  end
  local parts = { lines[start_l]:sub(start_col1) }
  for m = start_l + 1, end_l - 1 do
    parts[#parts + 1] = strip_bq(lines[m])
  end
  parts[#parts + 1] = strip_bq(lines[end_l]:sub(1, end_col1))
  return vim.trim(table.concat(parts, "\n"))
end

---@param line string
---@param pos integer 1-indexed
---@return boolean
local function is_in_tex_comment(line, pos)
  for k = 1, pos - 1 do
    if line:byte(k) == 37 and not M.is_escaped(line, k) then -- '%'
      return true
    end
  end
  return false
end

---Advance past a Typst `#let`/`#import`/`#show`/`#set` statement starting at `start_l`,
---balancing `()[]{}` while ignoring strings, raw spans, and line/nested block comments.
---@param lines string[]
---@param start_l integer
---@param limit? integer
---@return integer end_l Inclusive last line of the statement
function M.typst_preamble_end_line(lines, start_l, limit)
  local max_l = math.min(#lines, limit or #lines)
  local balance = 0
  local comment_depth = 0
  local in_string = false
  local lidx = start_l
  while lidx <= max_l do
    local line = lines[lidx]
    local i, len = 1, #line
    while i <= len do
      if comment_depth > 0 then
        local o = line:find("/*", i, true)
        local c = line:find("*/", i, true)
        if o and (not c or o < c) then
          comment_depth = comment_depth + 1
          i = o + 2
        elseif c then
          comment_depth = comment_depth - 1
          i = c + 2
        else
          break
        end
      elseif in_string then
        local ch = line:sub(i, i)
        if ch == "\\" then
          i = i + 2
        elseif ch == '"' then
          in_string = false
          i = i + 1
        else
          i = i + 1
        end
      else
        local two = line:sub(i, i + 1)
        if two == "//" then
          break
        elseif two == "/*" then
          comment_depth = 1
          i = i + 2
        else
          local ch = line:sub(i, i)
          if ch == '"' then
            in_string = true
            i = i + 1
          elseif ch == "`" and not M.is_escaped(line, i) then
            local j = i
            while j <= len and line:sub(j, j) == "`" do
              j = j + 1
            end
            local ticks = line:sub(i, j - 1)
            local close = line:find(ticks, j, true)
            i = close and (close + #ticks) or j
          elseif ch == "(" or ch == "{" or ch == "[" then
            balance = balance + 1
            i = i + 1
          elseif ch == ")" or ch == "}" or ch == "]" then
            balance = math.max(0, balance - 1)
            i = i + 1
          else
            i = i + 1
          end
        end
      end
    end
    if balance <= 0 and comment_depth == 0 and not in_string then
      return lidx
    end
    lidx = lidx + 1
  end
  return max_l
end

---@param lines string[]
---@param start_l integer
---@param max_l integer
---@param search_from integer
---@param token string
---@param reject_next_dollar? boolean
---@param skip_tex_comments? boolean
---@return integer? end_l, integer? end_pos
local function find_closing_token(lines, start_l, max_l, search_from, token, reject_next_dollar, skip_tex_comments)
  local end_l = start_l
  local tlen = #token
  while end_l <= max_l do
    local cur = lines[end_l]
    local k = cur:find(token, search_from, true)
    while k do
      local bad = M.is_escaped(cur, k)
        or (reject_next_dollar and cur:sub(k + tlen, k + tlen) == "$")
        or (skip_tex_comments and is_in_tex_comment(cur, k))
      if not bad then
        return end_l, k + tlen - 1
      end
      k = cur:find(token, k + 1, true)
    end
    end_l = end_l + 1
    search_from = 1
  end
  return nil, nil
end

---@param lines string[]
---@param start_l integer
---@param search_from integer
---@param env string
---@param skip_tex_comments boolean
---@return integer? end_l, integer? end_pos
local function find_closing_env(lines, start_l, search_from, env, skip_tex_comments)
  local begin_tok = "\\begin{" .. env .. "}"
  local end_tok = "\\end{" .. env .. "}"
  local blen, elen = #begin_tok, #end_tok
  local depth = 1
  local lidx = start_l
  local max_l = #lines
  local pos = search_from
  while lidx <= max_l do
    local cur = lines[lidx]
    local len = #cur
    while pos <= len do
      local nb = cur:find(begin_tok, pos, true)
      while nb and (M.is_escaped(cur, nb) or (skip_tex_comments and is_in_tex_comment(cur, nb))) do
        nb = cur:find(begin_tok, nb + 1, true)
      end
      local ne = cur:find(end_tok, pos, true)
      while ne and (M.is_escaped(cur, ne) or (skip_tex_comments and is_in_tex_comment(cur, ne))) do
        ne = cur:find(end_tok, ne + 1, true)
      end
      if not nb and not ne then
        break
      end
      if nb and (not ne or nb < ne) then
        depth = depth + 1
        pos = nb + blen
      elseif ne then
        depth = depth - 1
        if depth == 0 then
          return lidx, ne + elen - 1
        end
        pos = ne + elen
      end
    end
    lidx = lidx + 1
    pos = 1
  end
  return nil, nil
end

---Find closing `$` for Typst block math `$ ... $`, stopping at blank lines, code fences, or comments.
---@param lines string[]
---@param start_l integer
---@param search_from integer
---@return integer? end_l, integer? end_pos
local function find_typst_block_close(lines, start_l, search_from)
  local max_l = #lines
  local lidx = start_l
  while lidx <= max_l do
    local cur = lines[lidx]
    if lidx > start_l then
      if cur:match("^%s*$") then
        return nil, nil
      end
      local fm, fi = cur:match("^%s*(```+)%s*(.*)$")
      if fm and not fi:find("`", 1, true) then
        return nil, nil
      end
    end
    local pos = (lidx == start_l) and search_from or 1
    local len = #cur
    while pos <= len do
      local two = cur:sub(pos, pos + 1)
      if two == "//" or two == "/*" then
        break
      end
      local ch = cur:sub(pos, pos)
      if ch == "`" and not M.is_escaped(cur, pos) then
        break
      end
      if ch == "$" and not M.is_escaped(cur, pos) then
        if cur:sub(pos + 1, pos + 1) ~= "$" then
          return lidx, pos
        end
        pos = pos + 2
      else
        pos = pos + 1
      end
    end
    lidx = lidx + 1
  end
  return nil, nil
end

---@param lines string[]
---@param lidx integer
---@param fence_marks string
---@param fence_info string
---@param ctx table
---@return integer next_lidx
local function scan_fenced_block(lines, lidx, fence_marks, fence_info, ctx)
  local fchar = fence_marks:sub(1, 1)
  local flen = #fence_marks
  local lang = (fence_info:match("^([%w_%-]+)") or ""):lower()
  local start_l = lidx
  local body = {} ---@type string[]
  local n = #lines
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
  local srow, erow = start_l + ctx.offset, end_l + ctx.offset
  if erow >= ctx.from_row and srow <= ctx.to_row then
    local content = vim.trim(table.concat(body, "\n"))
    if content ~= "" then
      if TIKZ_LANGS[lang] then
        ctx.spans[#ctx.spans + 1] = {
          kind = "tikz",
          text = content,
          start_row = srow,
          start_col = 0,
          end_row = erow,
          end_col = #lines[end_l],
          display = true,
          title = lang,
        }
      elseif TYPST_LANGS[lang] then
        ctx.spans[#ctx.spans + 1] = {
          kind = "typst",
          text = content,
          start_row = srow,
          start_col = 0,
          end_row = erow,
          end_col = #lines[end_l],
          display = true,
          snippet = true,
          title = "Typst",
        }
      elseif LATEX_LANGS[lang] then
        local diag = M.is_diagram(content)
        ctx.spans[#ctx.spans + 1] = {
          kind = diag and "tikz" or "latex",
          text = content,
          start_row = srow,
          start_col = 0,
          end_row = erow,
          end_col = #lines[end_l],
          display = true,
          title = diag and "TikZ" or "LaTeX",
        }
      end
    end
  end
  return lidx + 1
end

---@param lines string[]
---@param lidx integer
---@param i integer
---@param ctx table
---@return integer next_i, integer? jumped_lidx
local function scan_backslash_span(lines, lidx, i, ctx)
  local line = lines[lidx]
  local row = lidx + ctx.offset
  local next_ch = line:sub(i + 1, i + 1)
  local env = line:match("^\\begin%{([%w%*]+)%}", i)
  if env and MATH_ENVS[env] then
    local end_l, end_pos = find_closing_env(lines, lidx, i + #env + 8, env, ctx.is_tex_ft)
    if not end_l or not end_pos then
      return i + 1, nil
    end
    local erow = end_l + ctx.offset
    if erow >= ctx.from_row and row <= ctx.to_row then
      ctx.spans[#ctx.spans + 1] = {
        kind = DIAGRAM_ENVS[env] and "tikz" or "latex",
        text = slice_lines(lines, lidx, i, end_l, end_pos),
        start_row = row,
        start_col = i - 1,
        end_row = erow,
        end_col = end_pos,
        display = true,
        title = env,
      }
    end
    if end_l == lidx then
      return end_pos + 1, nil
    end
    return end_pos + 1, end_l
  end

  if next_ch == "[" or next_ch == "(" then
    local is_disp = (next_ch == "[")
    local end_l, end_pos = find_closing_token(
      lines,
      lidx,
      is_disp and #lines or lidx,
      i + 2,
      is_disp and "\\]" or "\\)",
      false,
      ctx.is_tex_ft
    )
    if not end_l or not end_pos then
      return i + 2, nil
    end
    local erow = end_l + ctx.offset
    if erow >= ctx.from_row and row <= ctx.to_row then
      local inner = slice_lines(lines, lidx, i + 2, end_l, end_pos - 2)
      if inner ~= "" then
        ctx.spans[#ctx.spans + 1] = {
          kind = M.is_diagram(inner) and "tikz" or "latex",
          text = inner,
          start_row = row,
          start_col = i - 1,
          end_row = erow,
          end_col = end_pos,
          display = is_disp,
        }
      end
    end
    if end_l == lidx then
      return end_pos + 1, nil
    end
    return end_pos + 1, end_l
  end

  return i + 1, nil
end

---@param rest string
---@return boolean
local function is_currency_token(rest)
  if rest:match("^%d+[%d,%.]*(%f[%s,.;:!?)%]}%z])") == nil then
    return false
  end
  return (
    rest:match("^%d+%.%d+[%s,.;:!?)%]}]")
    or rest:match("^%d+%.%d+$")
    or rest:match("^%d+,%d%d%d[%s,.;:!?)%]}]")
    or rest:match("^%d+,%d%d%d$")
    or rest:match("^%d+[%s,.;:!?)%]}]")
    or rest:match("^%d+$")
  ) ~= nil
end

---@param inner string
---@return boolean
local function is_numeric_only(inner)
  local s = vim.trim(inner)
  if s:match("^%d+$") or s:match("^%d+%.%d+$") then
    return true
  end
  local stripped = s:gsub(",%d%d%d", "")
  return stripped ~= s and (stripped:match("^%d+$") ~= nil or stripped:match("^%d+%.%d+$") ~= nil)
end

---@param inner string
---@return boolean
local function has_math_after_num(inner)
  local _, e = inner:find("^%d+")
  if not e then
    return false
  end
  while true do
    local _, ce = inner:find("^,%d%d%d", e + 1)
    if not ce then
      break
    end
    e = ce
  end
  local _, de = inner:find("^%.%d+", e + 1)
  if de then
    e = de
  end
  local tail = inner:sub(e + 1)
  if tail:match("^%s*[+%-%*/=<>\\^_~|&]") then
    return true
  end
  local sep_rest = tail:match("^[,:;]%s*(.+)$")
  if sep_rest then
    if sep_rest:match("^%d") or sep_rest:match("^\\") or sep_rest:match("^%.%.%.") then
      return true
    end
    local single_letter, after = sep_rest:match("^(%a)(.*)$")
    if single_letter and (after == "" or after:match("^%s*[,;:=<>+%-%*/^_]")) then
      return true
    end
  end
  return false
end

---@param line string
---@param i integer
---@param row integer
---@param ctx table
---@param kind "latex"|"typst"
---@return integer next_i
local function scan_inline_dollar(line, i, row, ctx, kind)
  local len = #line
  local is_curr = (not ctx.is_tex_ft) and is_currency_token(line:sub(i + 1))
  local found = nil ---@type integer?
  for k = i + 1, len do
    local kc = line:sub(k, k)
    if kc == "`" and not ctx.is_tex_ft then
      break
    end
    if kc == "$" and not M.is_escaped(line, k) then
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
    local inner = line:sub(i + 1, found - 1)
    if
      inner:match("%S")
      and (ctx.is_tex_ft or (not is_numeric_only(inner) and (not is_curr or has_math_after_num(inner))))
    then
      if row >= ctx.from_row and row <= ctx.to_row then
        local span = {
          kind = kind,
          text = inner,
          start_row = row,
          start_col = i - 1,
          end_row = row,
          end_col = found,
          display = false,
        }
        if kind == "typst" then
          span.snippet = false
          span.title = "Typst"
        end
        ctx.spans[#ctx.spans + 1] = span
      end
    end
    return found + 1
  end
  return i + 1
end

---@param lines string[]
---@param lidx integer
---@param i integer
---@param ctx table
---@return integer next_i, integer? jumped_lidx
local function scan_typst_dollar_span(lines, lidx, i, ctx)
  local line = lines[lidx]
  local row = lidx + ctx.offset

  if line:sub(i + 1, i + 1) == "$" then
    return i + 2, nil
  end
  local after_open = line:sub(i + 1, i + 1)
  local starts_ws = (after_open == "") or (after_open:match("%s") ~= nil)

  if starts_ws then
    -- Typst block/display math: `$ ... $` (may span multiple lines, capped at blank lines/fences/comments)
    local end_l, end_pos = find_typst_block_close(lines, lidx, i + 1)
    if not end_l or not end_pos then
      return i + 1, nil
    end
    local eline = lines[end_l]
    local before_close = eline:sub(end_pos - 1, end_pos - 1)
    local before_ws = (end_pos == 1) or (before_close:match("%s") ~= nil)
    local after_close = eline:sub(end_pos + 1, end_pos + 1)
    if (end_l == lidx and end_pos == i + 1) or (not before_ws) or after_close:match("%d") then
      return i + 1, nil
    end
    local erow = end_l + ctx.offset
    if erow >= ctx.from_row and row <= ctx.to_row then
      local inner = slice_lines(lines, lidx, i + 1, end_l, end_pos - 1)
      if inner ~= "" then
        ctx.spans[#ctx.spans + 1] = {
          kind = "typst",
          text = inner,
          start_row = row,
          start_col = i - 1,
          end_row = erow,
          end_col = end_pos,
          display = true,
          snippet = false,
          title = "Typst",
        }
      end
    end
    if end_l == lidx then
      return end_pos + 1, nil
    end
    return end_pos + 1, end_l
  end

  return scan_inline_dollar(line, i, row, ctx, "typst"), nil
end

---@param lines string[]
---@param lidx integer
---@param i integer
---@param ctx table
---@return integer next_i, integer? jumped_lidx
local function scan_dollar_span(lines, lidx, i, ctx)
  local line = lines[lidx]
  local len = #line
  local row = lidx + ctx.offset

  if line:sub(i + 1, i + 1) == "$" then
    if line:sub(i + 2, i + 2) == "$" then
      while i <= len and line:sub(i, i) == "$" do
        i = i + 1
      end
      return i, nil
    end
    local end_l, end_pos = find_closing_token(lines, lidx, #lines, i + 2, "$$", true, ctx.is_tex_ft)
    if not end_l or not end_pos then
      return i + 2, nil
    end
    local erow = end_l + ctx.offset
    if erow >= ctx.from_row and row <= ctx.to_row then
      local inner = slice_lines(lines, lidx, i + 2, end_l, end_pos - 2)
      if inner ~= "" then
        ctx.spans[#ctx.spans + 1] = {
          kind = M.is_diagram(inner) and "tikz" or "latex",
          text = inner,
          start_row = row,
          start_col = i - 1,
          end_row = erow,
          end_col = end_pos,
          display = true,
        }
      end
    end
    if end_l == lidx then
      return end_pos + 1, nil
    end
    return end_pos + 1, end_l
  end

  local after_open = line:sub(i + 1, i + 1)
  if after_open == "" or after_open:match("%s") then
    return i + 1, nil
  end
  return scan_inline_dollar(line, i, row, ctx, "latex"), nil
end

---Scan lines for math, TikZ, Typst, and fenced latex/tikz/typst blocks.
---@param lines string[]
---@param opts? { line_offset?: integer, filetype?: string, from_row?: integer, to_row?: integer }
---@return LtxSpan[]
function M.find_spans(lines, opts)
  opts = opts or {}
  local offset = opts.line_offset or 0
  local ft = opts.filetype or ""
  local is_tex_ft = (ft == "tex" or ft == "plaintex" or ft == "latex" or ft == "tikz")
  local is_typst_ft = (ft == "typst")
  local ctx = {
    offset = offset,
    is_tex_ft = is_tex_ft,
    is_typst_ft = is_typst_ft,
    from_row = opts.from_row or 1,
    to_row = opts.to_row or (#lines + offset),
    spans = {},
  }

  local comment_depth = 0
  local n = #lines
  local lidx = 1
  local resume_col = 1
  while lidx <= n do
    local line = lines[lidx]
    local start_col = resume_col
    resume_col = 1
    if start_col == 1 and is_tex_ft and M.is_tex_comment(line) then
      lidx = lidx + 1
    elseif
      start_col == 1
      and is_typst_ft
      and comment_depth == 0
      and (
        line:match("^%s*#let%s+")
        or line:match("^%s*#import%s+")
        or line:match("^%s*#show%s+")
        or line:match("^%s*#set%s+math%.")
      )
    then
      lidx = M.typst_preamble_end_line(lines, lidx) + 1
    else
      local fence_marks, fence_info = nil, nil
      if start_col == 1 and comment_depth == 0 then
        local bm, bi = line:match("^%s*(```+)%s*(.*)$")
        if bm and not bi:find("`", 1, true) then
          fence_marks, fence_info = bm, bi
        elseif not is_tex_ft then
          fence_marks, fence_info = line:match("^%s*(~~~+)%s*(.*)$")
        end
      end
      if fence_marks then
        lidx = scan_fenced_block(lines, lidx, fence_marks, fence_info, ctx)
      else
        local i, len = start_col, #line
        local jumped_lidx = nil ---@type integer?
        local jumped_col = 1
        while i <= len do
          if is_typst_ft then
            if comment_depth > 0 then
              local o = line:find("/*", i, true)
              local c = line:find("*/", i, true)
              if o and (not c or o < c) then
                comment_depth = comment_depth + 1
                i = o + 2
              elseif c then
                comment_depth = comment_depth - 1
                i = c + 2
              else
                break
              end
              goto continue_char
            elseif line:sub(i, i + 1) == "/*" then
              comment_depth = 1
              i = i + 2
              goto continue_char
            elseif line:sub(i, i + 1) == "//" then
              break
            end
          end

          do
            local ch = line:sub(i, i)
            if ch == "`" and not is_tex_ft and not M.is_escaped(line, i) then
              local j = i
              while j <= len and line:sub(j, j) == "`" do
                j = j + 1
              end
              local ticks = line:sub(i, j - 1)
              local close = line:find(ticks, j, true)
              i = close and (close + #ticks) or j
            elseif ch == "%" and is_tex_ft and not M.is_escaped(line, i) then
              break
            elseif ch == "\\" and not is_typst_ft and not M.is_escaped(line, i) then
              local next_i, jl = scan_backslash_span(lines, lidx, i, ctx)
              if jl then
                jumped_lidx, jumped_col = jl, next_i
                break
              end
              i = next_i
            elseif ch == "$" and not M.is_escaped(line, i) then
              local next_i, jl
              if is_typst_ft then
                next_i, jl = scan_typst_dollar_span(lines, lidx, i, ctx)
              else
                next_i, jl = scan_dollar_span(lines, lidx, i, ctx)
              end
              if jl then
                jumped_lidx, jumped_col = jl, next_i
                break
              end
              i = next_i
            else
              i = i + 1
            end
          end

          ::continue_char::
        end
        if jumped_lidx then
          if jumped_col <= #(lines[jumped_lidx] or "") then
            lidx = jumped_lidx
            resume_col = jumped_col
          else
            lidx = jumped_lidx + 1
          end
        else
          lidx = lidx + 1
        end
      end
    end
  end
  return ctx.spans
end

return M
