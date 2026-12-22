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
  local parts = { lines[start_l]:sub(start_col1) }
  for m = start_l + 1, end_l - 1 do
    parts[#parts + 1] = lines[m]
  end
  parts[#parts + 1] = lines[end_l]:sub(1, end_col1)
  return vim.trim(table.concat(parts, "\n"))
end

---@param lines string[]
---@param start_l integer
---@param max_l integer
---@param search_from integer
---@param token string
---@param reject_next_dollar? boolean
---@return integer? end_l, integer? end_pos
local function find_closing_token(lines, start_l, max_l, search_from, token, reject_next_dollar)
  local end_l = start_l
  local tlen = #token
  while end_l <= max_l do
    local cur = lines[end_l]
    local k = cur:find(token, search_from, true)
    while k and (M.is_escaped(cur, k) or (reject_next_dollar and cur:sub(k + tlen, k + tlen) == "$")) do
      k = cur:find(token, k + 1, true)
    end
    if k then
      return end_l, k + tlen - 1
    end
    end_l = end_l + 1
    search_from = 1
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
---@return integer next_i, integer? jumped_to
local function scan_backslash_span(lines, lidx, i, ctx)
  local line = lines[lidx]
  local row = lidx + ctx.offset
  local next_ch = line:sub(i + 1, i + 1)
  local env = line:match("^\\begin%{([%w%*]+)%}", i)
  if env and MATH_ENVS[env] then
    local end_l, end_pos = find_closing_token(lines, lidx, #lines, i + #env + 8, "\\end{" .. env .. "}")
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
    return i, end_l + 1
  end

  if next_ch == "[" or next_ch == "(" then
    local is_disp = (next_ch == "[")
    local end_l, end_pos = find_closing_token(lines, lidx, is_disp and #lines or lidx, i + 2, is_disp and "\\]" or "\\)")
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
    return i, end_l + 1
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

---@param lines string[]
---@param lidx integer
---@param i integer
---@param ctx table
---@return integer next_i, integer? jumped_to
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
    local end_l, end_pos = find_closing_token(lines, lidx, #lines, i + 2, "$$", true)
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
    return i, end_l + 1
  end

  -- Single-line inline $...$ (Pandoc/GitHub-style rules matching ltx)
  local after_open = line:sub(i + 1, i + 1)
  if after_open == "" or after_open:match("%s") or (not ctx.is_tex_ft and is_currency_token(line:sub(i + 1))) then
    return i + 1, nil
  end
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
    if row >= ctx.from_row and row <= ctx.to_row then
      local inner = line:sub(i + 1, found - 1)
      if inner:match("%S") and (ctx.is_tex_ft or not inner:match("^%s*%d+%s*$")) then
        ctx.spans[#ctx.spans + 1] = {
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
    return found + 1, nil
  end
  return i + 1, nil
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
  local ctx = {
    offset = offset,
    is_tex_ft = is_tex_ft,
    from_row = opts.from_row or 1,
    to_row = opts.to_row or (#lines + offset),
    spans = {},
  }

  local n = #lines
  local lidx = 1
  while lidx <= n do
    local line = lines[lidx]
    if is_tex_ft and M.is_tex_comment(line) then
      lidx = lidx + 1
    else
      local fence_marks, fence_info = line:match("^%s*(```+)%s*(.*)$")
      if not fence_marks then
        fence_marks, fence_info = line:match("^%s*(~~~+)%s*(.*)$")
      end
      if fence_marks then
        lidx = scan_fenced_block(lines, lidx, fence_marks, fence_info, ctx)
      else
        local i, len = 1, #line
        local jumped_to = nil ---@type integer?
        while i <= len do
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
          elseif ch == "\\" and not M.is_escaped(line, i) then
            i, jumped_to = scan_backslash_span(lines, lidx, i, ctx)
            if jumped_to then
              break
            end
          elseif ch == "$" and not M.is_escaped(line, i) then
            i, jumped_to = scan_dollar_span(lines, lidx, i, ctx)
            if jumped_to then
              break
            end
          else
            i = i + 1
          end
        end
        lidx = jumped_to or (lidx + 1)
      end
    end
  end
  return ctx.spans
end

return M
