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
        local nl = head:find("\n", e + 1, true)
        local eq = head:find("=", e + 1, true)
        if eq and nl and eq > nl then
          eq = nil
        end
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
      local nxt = head:find("[\\%\n]", i + 1)
      i = nxt or (n + 1)
    end
  end
  return table.concat(out, "\n")
end

local uv = vim.uv or vim.loop

---Read upward from a buffer's directory for a shared preamble file (e.g. `preamble.tex` / `preamble.typ`),
---falling back to `~/.config/ltx/<filename>`. Returns (path, content).
---@param buf integer
---@param filename string
---@return string?, string
local function read_shared_preamble(buf, filename)
  local name = vim.api.nvim_buf_get_name(buf)
  local norm_self = name ~= "" and vim.fs.normalize(name) or ""
  local home = vim.fs.normalize("~")
  if name ~= "" then
    local dir = vim.fs.dirname(name)
    for _ = 1, 12 do
      if not dir or dir == "" then
        break
      end
      local cand = vim.fs.normalize(dir .. "/" .. filename)
      if cand ~= norm_self and vim.fn.filereadable(cand) == 1 then
        local ok, lines = pcall(vim.fn.readfile, cand)
        if ok and type(lines) == "table" and #lines > 0 then
          return cand, table.concat(lines, "\n")
        end
      end
      if vim.fs.normalize(dir) == home then
        break
      end
      local parent = vim.fs.dirname(dir)
      if parent == dir then
        break
      end
      dir = parent
    end
  end
  local cfg_cand = vim.fs.normalize(home .. "/.config/ltx/" .. filename)
  if cfg_cand ~= norm_self and vim.fn.filereadable(cfg_cand) == 1 then
    local ok, lines = pcall(vim.fn.readfile, cfg_cand)
    if ok and type(lines) == "table" and #lines > 0 then
      return cfg_cand, table.concat(lines, "\n")
    end
  end
  return nil, ""
end

---@param line string
---@param depth integer
---@return integer
local function update_typst_comment_depth(line, depth)
  local i, len = 1, #line
  while i <= len do
    local o = line:find("/*", i, true)
    local c = line:find("*/", i, true)
    if o and (not c or o < c) then
      depth = depth + 1
      i = o + 2
    elseif c then
      depth = math.max(0, depth - 1)
      i = c + 2
    else
      break
    end
  end
  return depth
end

---Extract `#let`, `#import`, `#show`, and `#set math.` definitions from a `.typ` buffer.
---@param lines string[]
---@return string
function M.extract_typst_preamble(lines)
  local out = {} ---@type string[]
  local comment_depth = 0
  local n = #lines
  local i = 1
  while i <= n do
    local line = lines[i]
    local trimmed = vim.trim(line)
    if comment_depth > 0 then
      comment_depth = update_typst_comment_depth(line, comment_depth)
      i = i + 1
    elseif trimmed:sub(1, 2) == "/*" then
      comment_depth = update_typst_comment_depth(line, 0)
      i = i + 1
    elseif trimmed:sub(1, 2) == "//" or trimmed == "" then
      i = i + 1
    else
      local fm, fi = line:match("^%s*(```+)%s*(.*)$")
      if fm and not fi:find("`", 1, true) then
        local flen = #fm
        i = i + 1
        while i <= n do
          local cm = lines[i]:match("^%s*(`+)%s*$")
          if cm and #cm >= flen then
            i = i + 1
            break
          end
          i = i + 1
        end
      elseif
        trimmed:match("^#let%s+")
        or trimmed:match("^#import%s+")
        or trimmed:match("^#show%s+")
        or trimmed:match("^#set%s+math%.")
      then
        local end_l = spans.typst_preamble_end_line(lines, i, n)
        local chunk = {} ---@type string[]
        for k = i, end_l do
          chunk[#chunk + 1] = lines[k]
        end
        out[#out + 1] = table.concat(chunk, "\n")
        i = end_l + 1
      else
        i = i + 1
      end
    end
  end
  return table.concat(out, "\n")
end

---@param buf integer
---@return string
function M.typst_preamble_for_buf(buf)
  if not vim.api.nvim_buf_is_valid(buf) then
    return ""
  end
  local tick = vim.api.nvim_buf_get_changedtick(buf)
  local shared_path, shared = read_shared_preamble(buf, "preamble.typ")
  local shared_sig = ""
  if shared_path then
    local st = uv.fs_stat(shared_path)
    shared_sig = shared_path .. ":" .. tostring(st and st.mtime and st.mtime.sec or 0) .. ":" .. tostring(st and st.mtime and st.mtime.nsec or 0)
  end
  local cache_sig = tostring(tick) .. "|" .. shared_sig
  if vim.b[buf].ltx_typst_preamble_sig == cache_sig and type(vim.b[buf].ltx_typst_preamble_val) == "string" then
    return vim.b[buf].ltx_typst_preamble_val
  end

  local parts = {} ---@type string[]
  if shared ~= "" then
    parts[#parts + 1] = shared
  end
  if vim.bo[buf].filetype == "typst" then
    local all = vim.api.nvim_buf_get_lines(buf, 0, -1, false)
    local local_pre = M.extract_typst_preamble(all)
    if local_pre ~= "" then
      parts[#parts + 1] = local_pre
    end
  end
  local combined = table.concat(parts, "\n")
  vim.b[buf].ltx_typst_preamble_sig = cache_sig
  vim.b[buf].ltx_typst_preamble_val = combined
  return combined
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
