local bit = require("bit")
local env = require("ltx.display.env")

local M = {}

local PLACEHOLDER = vim.fn.nr2char(0x10EEEE)
local CHUNK_SIZE = 4096
local MAX_CACHED_IMAGES = 256
-- Keep image IDs in the upper half of the 14-bit per-process slot (0x2000..0x3FFF)
-- so they never collide with snacks.image (which starts at 31 in 0x0000..0x1FFF).
local IMG_SLOT_MIN = 0x2000
local IMG_SLOT_MAX = 0x3FFF

-- Official Kitty Unicode placeholder row/column diacritics (297 entries).
-- stylua: ignore
local DIACRITICS = vim.split("0305,030D,030E,0310,0312,033D,033E,033F,0346,034A,034B,034C,0350,0351,0352,0357,035B,0363,0364,0365,0366,0367,0368,0369,036A,036B,036C,036D,036E,036F,0483,0484,0485,0486,0487,0592,0593,0594,0595,0597,0598,0599,059C,059D,059E,059F,05A0,05A1,05A8,05A9,05AB,05AC,05AF,05C4,0610,0611,0612,0613,0614,0615,0616,0617,0657,0658,0659,065A,065B,065D,065E,06D6,06D7,06D8,06D9,06DA,06DB,06DC,06DF,06E0,06E1,06E2,06E4,06E7,06E8,06EB,06EC,0730,0732,0733,0735,0736,073A,073D,073F,0740,0741,0743,0745,0747,0749,074A,07EB,07EC,07ED,07EE,07EF,07F0,07F1,07F3,0816,0817,0818,0819,081B,081C,081D,081E,081F,0820,0821,0822,0823,0825,0826,0827,0829,082A,082B,082C,082D,0951,0953,0954,0F82,0F83,0F86,0F87,135D,135E,135F,17DD,193A,1A17,1A75,1A76,1A77,1A78,1A79,1A7A,1A7B,1A7C,1B6B,1B6D,1B6E,1B6F,1B70,1B71,1B72,1B73,1CD0,1CD1,1CD2,1CDA,1CDB,1CE0,1DC0,1DC1,1DC3,1DC4,1DC5,1DC6,1DC7,1DC8,1DC9,1DCB,1DCC,1DD1,1DD2,1DD3,1DD4,1DD5,1DD6,1DD7,1DD8,1DD9,1DDA,1DDB,1DDC,1DDD,1DDE,1DDF,1DE0,1DE1,1DE2,1DE3,1DE4,1DE5,1DE6,1DFE,20D0,20D1,20D4,20D5,20D6,20D7,20DB,20DC,20E1,20E7,20E9,20F0,2CEF,2CF0,2CF1,2DE0,2DE1,2DE2,2DE3,2DE4,2DE5,2DE6,2DE7,2DE8,2DE9,2DEA,2DEB,2DEC,2DED,2DEE,2DEF,2DF0,2DF1,2DF2,2DF3,2DF4,2DF5,2DF6,2DF7,2DF8,2DF9,2DFA,2DFB,2DFC,2DFD,2DFE,2DFF,A66F,A67C,A67D,A6F0,A6F1,A8E0,A8E1,A8E2,A8E3,A8E4,A8E5,A8E6,A8E7,A8E8,A8E9,A8EA,A8EB,A8EC,A8ED,A8EE,A8EF,A8F0,A8F1,AAB0,AAB2,AAB3,AAB7,AAB8,AABE,AABF,AAC1,FE20,FE21,FE22,FE23,FE24,FE25,FE26,10A0F,10A38,1D185,1D186,1D187,1D188,1D189,1D1AA,1D1AB,1D1AC,1D1AD,1D242,1D243,1D244", ",", { plain = true })
M.MAX_GRID = #DIACRITICS

local diacritic_chars = setmetatable({}, {
  __index = function(t, k)
    local hex = DIACRITICS[k]
    if not hex then
      return ""
    end
    local ch = vim.fn.nr2char(tonumber(hex, 16))
    t[k] = ch
    return ch
  end,
})

---@class LtxCachedImage
---@field key string
---@field id integer
---@field px_w integer
---@field px_h integer
---@field vplaced? boolean
---@field last_used integer
---@field placements table<integer, boolean>

local nvim_id = nil ---@type integer?
local img_slot = IMG_SLOT_MIN - 1
local use_seq = 0
local images = {} ---@type table<string, LtxCachedImage>
local used_ids = {} ---@type table<integer, boolean>

---@param data string
function M.write_raw(data)
  if not env.has_ui() then
    return
  end
  if env.get().tmux then
    data = "\27Ptmux;" .. data:gsub("\27", "\27\27") .. "\27\\"
  end
  vim.api.nvim_ui_send(data)
end

---@param params table<string, string|number>
---@param payload? string
function M.kitty_cmd(params, payload)
  local parts = {} ---@type string[]
  for k, v in pairs(params) do
    parts[#parts + 1] = ("%s=%s"):format(k, tostring(v))
  end
  local body = table.concat(parts, ",")
  if payload and payload ~= "" then
    body = body .. ";" .. payload
  end
  M.write_raw("\27_G" .. body .. "\27\\")
end

---@param cols integer
---@param rows integer
---@return string[]
function M.build_grid(cols, rows)
  local r_max = math.max(1, math.min(M.MAX_GRID, rows))
  local c_max = math.max(1, math.min(M.MAX_GRID, cols))
  local grid = {} ---@type string[]
  for r = 1, r_max do
    local rd = diacritic_chars[r]
    local line = {} ---@type string[]
    for c = 1, c_max do
      line[#line + 1] = PLACEHOLDER
      line[#line + 1] = rd
      line[#line + 1] = diacritic_chars[c]
    end
    grid[r] = table.concat(line)
  end
  return grid
end

---@param img_id integer
---@return string hl_name
function M.set_image_hl(img_id)
  local hl = "LtxImage" .. img_id
  vim.api.nvim_set_hl(0, hl, {
    fg = img_id,
    sp = 1,
    bg = "NONE",
    nocombine = true,
  })
  return hl
end

function M.refresh_highlights()
  for _, img in pairs(images) do
    if img.vplaced and next(img.placements) then
      M.set_image_hl(img.id)
    end
  end
end

---@return integer
local function alloc_img_id()
  if not nvim_id then
    local pid = vim.fn.getpid()
    nvim_id = bit.band(bit.bxor(pid, bit.rshift(pid, 5), bit.rshift(pid, 10)), 0x3FF)
  end
  local range = IMG_SLOT_MAX - IMG_SLOT_MIN + 1
  for _ = 1, range do
    img_slot = img_slot + 1
    if img_slot > IMG_SLOT_MAX then
      img_slot = IMG_SLOT_MIN
    end
    local cand = bit.bor(bit.lshift(nvim_id, 14), img_slot)
    if not used_ids[cand] then
      return cand
    end
  end
  return bit.bor(bit.lshift(nvim_id, 14), img_slot)
end

local function evict_if_needed()
  local count = vim.tbl_count(images)
  if count < MAX_CACHED_IMAGES then
    return
  end
  local list = {} ---@type LtxCachedImage[]
  for _, img in pairs(images) do
    if not next(img.placements) then
      list[#list + 1] = img
    end
  end
  table.sort(list, function(a, b)
    return a.last_used < b.last_used
  end)
  local target = math.floor(MAX_CACHED_IMAGES * 0.75)
  for _, img in ipairs(list) do
    M.kitty_cmd({ a = "d", d = "I", i = img.id, q = 2 })
    images[img.key] = nil
    used_ids[img.id] = nil
    count = count - 1
    if count < target then
      break
    end
  end
end

---@param path string
---@param id integer
---@param vcols? integer
---@param vrows? integer
---@return boolean ok, boolean vplaced, string? err
local function send_remote_file(path, id, vcols, vrows)
  local fd, oerr = io.open(path, "rb")
  if not fd then
    return false, false, oerr
  end
  local raw = fd:read("*a")
  fd:close()
  local b64 = vim.base64.encode(raw)
  local offset = 1
  while offset <= #b64 do
    local chunk = b64:sub(offset, offset + CHUNK_SIZE - 1)
    local first = offset == 1
    offset = offset + CHUNK_SIZE
    local more = offset <= #b64 and 1 or 0
    if first then
      M.kitty_cmd({ a = "t", t = "d", f = 100, i = id, q = 2, m = more }, chunk)
    else
      M.kitty_cmd({ q = 2, m = more }, chunk)
    end
  end
  if vcols and vrows then
    M.kitty_cmd({ a = "p", U = 1, i = id, p = 1, C = 1, c = vcols, r = vrows, q = 2 })
    return true, true, nil
  end
  return true, false, nil
end

---@param path string
---@param st uv.fs_stat.result
---@param px_w integer
---@param px_h integer
---@param vcols? integer
---@param vrows? integer
---@return LtxCachedImage?, string?
function M.transmit(path, st, px_w, px_h, vcols, vrows)
  local mtime_s = (st.mtime and st.mtime.sec) or 0
  local mtime_ns = (st.mtime and st.mtime.nsec) or 0
  -- Key virtual-placeholder images by (cols, rows) so each image ID has at most one virtual placement.
  local size_tag = (vcols and vrows) and (":%dx%d"):format(vcols, vrows) or ""
  local key = ("%s:%d:%d:%d%s"):format(path, mtime_s, mtime_ns, st.size or 0, size_tag)
  local existing = images[key]
  if existing then
    use_seq = use_seq + 1
    existing.last_used = use_seq
    if vcols and vrows and not existing.vplaced then
      M.kitty_cmd({ a = "p", U = 1, i = existing.id, p = 1, C = 1, c = vcols, r = vrows, q = 2 })
      existing.vplaced = true
    end
    return existing, nil
  end

  evict_if_needed()
  local id = alloc_img_id()
  local vplaced = false

  if env.get().remote then
    local ok, vp, err = send_remote_file(path, id, vcols, vrows)
    if not ok then
      return nil, err
    end
    vplaced = vp
  elseif vcols and vrows then
    M.kitty_cmd(
      { a = "T", U = 1, C = 1, t = "f", f = 100, i = id, p = 1, c = vcols, r = vrows, q = 2 },
      vim.base64.encode(path)
    )
    vplaced = true
  else
    M.kitty_cmd({ a = "t", t = "f", f = 100, i = id, q = 2 }, vim.base64.encode(path))
  end

  use_seq = use_seq + 1
  local entry = {
    key = key,
    id = id,
    px_w = px_w,
    px_h = px_h,
    vplaced = vplaced,
    last_used = use_seq,
    placements = {},
  }
  images[key] = entry
  used_ids[id] = true
  return entry, nil
end

---@param img_key string
---@param img_id integer
---@param pid integer
---@param placeholders boolean
function M.release_placement(img_key, img_id, pid, placeholders)
  local cached = images[img_key]
  if cached then
    cached.placements[pid] = nil
    if cached.vplaced then
      if not next(cached.placements) then
        M.kitty_cmd({ a = "d", d = "i", i = img_id, p = 1, q = 2 })
        cached.vplaced = false
      end
    else
      M.kitty_cmd({ a = "d", d = "i", i = img_id, p = pid, q = 2 })
    end
  else
    M.kitty_cmd({ a = "d", d = "i", i = img_id, p = placeholders and 1 or pid, q = 2 })
  end
end

function M.clear_all_images()
  for key, img in pairs(images) do
    M.kitty_cmd({ a = "d", d = "I", i = img.id, q = 2 })
    images[key] = nil
    used_ids[img.id] = nil
  end
end

return M
