-- A small re-implementation of the parts of PopTracker's Lua API that the OoTR map tracker pack
-- (ootrando_overworldmap_hamsda_coavins) uses, so the pack's own scripts and logic run unchanged
-- in a browser (wasmoon). Behaviour follows PopTracker's sources (src/core/tracker.cpp,
-- jsonitem.cpp, luaitem.cpp, location.cpp, locationsection.cpp, scripthost.cpp, ui/trackerview.cpp).
--
-- The host (JavaScript) provides two globals before this file runs:
--   __host_read(path) -> file contents as a string, or nil (pack overrides already applied)
--   __host_log(text)

local host_read, host_log = __host_read, __host_log

print = function(...)
  local parts = {}
  for i = 1, select('#', ...) do parts[#parts + 1] = tostring((select(i, ...))) end
  host_log(table.concat(parts, '\t'))
end

-- ------------------------------------------------------------------ JSON (with // comments)

local json = {}
do
  local s, pos
  local escapes = { b = '\b', f = '\f', n = '\n', r = '\r', t = '\t' }

  local function skip()
    while true do
      local _, e = s:find('^[ \t\r\n]*', pos)
      pos = e + 1
      local two = s:sub(pos, pos + 1)
      if two == '//' then
        local nl = s:find('\n', pos, true)
        pos = nl and nl + 1 or #s + 1
      elseif two == '/*' then
        local close = s:find('*/', pos + 2, true)
        pos = close and close + 2 or #s + 1
      else
        return
      end
    end
  end

  local function str()
    local i = pos + 1
    local buf = {}
    while true do
      local j = s:find('["\\]', i)
      if not j then error('unterminated string') end
      buf[#buf + 1] = s:sub(i, j - 1)
      if s:sub(j, j) == '"' then
        pos = j + 1
        return table.concat(buf)
      end
      local esc = s:sub(j + 1, j + 1)
      if esc == 'u' then
        local cp = tonumber(s:sub(j + 2, j + 5), 16)
        i = j + 6
        if cp >= 0xD800 and cp <= 0xDBFF and s:sub(i, i + 1) == '\\u' then
          local lo = tonumber(s:sub(i + 2, i + 5), 16)
          cp = 0x10000 + ((cp - 0xD800) << 10) + (lo - 0xDC00)
          i = i + 6
        end
        buf[#buf + 1] = utf8.char(cp)
      else
        buf[#buf + 1] = escapes[esc] or esc
        i = j + 2
      end
    end
  end

  local parse
  parse = function()
    skip()
    local c = s:sub(pos, pos)
    if c == '{' then
      pos = pos + 1
      local t = {}
      while true do
        skip()
        if s:sub(pos, pos) == '}' then pos = pos + 1; return t end
        local k = str()
        skip()
        pos = pos + 1 -- ':'
        t[k] = parse()
        skip()
        local d = s:sub(pos, pos)
        pos = pos + 1
        if d == '}' then return t end
      end
    elseif c == '[' then
      pos = pos + 1
      local t = {}
      while true do
        skip()
        if s:sub(pos, pos) == ']' then pos = pos + 1; return t end
        t[#t + 1] = parse()
        skip()
        local d = s:sub(pos, pos)
        pos = pos + 1
        if d == ']' then return t end
      end
    elseif c == '"' then
      return str()
    elseif s:sub(pos, pos + 3) == 'true' then pos = pos + 4; return true
    elseif s:sub(pos, pos + 4) == 'false' then pos = pos + 5; return false
    elseif s:sub(pos, pos + 3) == 'null' then pos = pos + 4; return nil
    else
      local num = s:match('^-?%d+%.?%d*[eE]?[-+]?%d*', pos)
      if not num or num == '' then error('bad json at ' .. pos) end
      pos = pos + #num
      local n = tonumber(num)
      return math.tointeger(n) or n
    end
  end

  function json.decode(text)
    s, pos = text, 1
    if s:sub(1, 3) == '\239\187\191' then pos = 4 end -- UTF-8 BOM
    return parse()
  end

  local function enc(v, out)
    local t = type(v)
    if t == 'table' then
      if v[1] ~= nil or next(v) == nil and getmetatable(v) == json.array_mt then
        out[#out + 1] = '['
        for i, x in ipairs(v) do
          if i > 1 then out[#out + 1] = ',' end
          enc(x, out)
        end
        out[#out + 1] = ']'
      else
        out[#out + 1] = '{'
        local first = true
        for k, x in pairs(v) do
          if not first then out[#out + 1] = ',' end
          first = false
          enc(tostring(k), out)
          out[#out + 1] = ':'
          enc(x, out)
        end
        out[#out + 1] = '}'
      end
    elseif t == 'string' then
      out[#out + 1] = '"' .. v:gsub('[%c"\\]', function(ch)
        return string.format('\\u%04x', ch:byte())
      end) .. '"'
    elseif t == 'number' or t == 'boolean' then
      out[#out + 1] = tostring(v)
    else
      out[#out + 1] = 'null'
    end
  end
  json.array_mt = {}
  function json.encode(v)
    local out = {}
    enc(v, out)
    return table.concat(out)
  end
end

local function to_bool(v, default)
  if v == nil then return default end
  return v and true or false
end

local function commasplit(s, out)
  out = out or {}
  if type(s) ~= 'string' or s == '' then return out end
  -- like PopTracker's commasplit: trims spaces, keeps empty entries, ignores one trailing comma
  local parts = {}
  local start = 1
  while true do
    local comma = s:find(',', start, true)
    if not comma then
      local last = s:sub(start):match('^ *(.-) *$')
      if last ~= '' then parts[#parts + 1] = last end
      break
    end
    parts[#parts + 1] = s:sub(start, comma - 1):match('^ *(.-) *$')
    start = comma + 1
  end
  for _, p in ipairs(parts) do out[#out + 1] = p end
  return out
end

-- ------------------------------------------------------------------ accessibility levels

AccessibilityLevel = {
  None = 0, Partial = 1, Inspect = 3, SequenceBreak = 5, Normal = 6, Cleared = 7,
}
local NONE, INSPECT, SEQUENCE_BREAK, NORMAL, CLEARED = 0, 3, 5, 6, 7

-- ------------------------------------------------------------------ tracker state

local json_items = {}      -- JsonItem states, in load order
local lua_items = {}       -- LuaItem states
local locations = {}       -- Location states, in load order
local location_by_id = {}
local maps = {}            -- map definitions, in load order
local ui_hints = {}

local provider_cache = {}
local object_cache = {}
local accessibility_cache = {}
local visibility_cache = {}
local accessibility_stale, visibility_stale = true, true
local updating_cache = false
local lua_codes_stack = {}
local indirect_codes = {}
local state_serial = 0     -- bumped on every change, so the page knows when to redraw

local function invalidate()
  provider_cache = {}
  accessibility_stale = true
  visibility_stale = true
  state_serial = state_serial + 1
end

local function mark_indirect()
  if updating_cache then
    for _, code in ipairs(lua_codes_stack) do indirect_codes[code] = true end
  end
end

-- ------------------------------------------------------------------ JSON items

local JsonItemMT = {}

local function item_changed(it)
  invalidate()
  for _, fn in ipairs(it.listeners) do fn(it) end
end

local function item_set_state(it, state, stage)
  if state == nil or state < 0 then state = it.stage1 end
  if stage == nil or stage < 0 then stage = it.stage2 end
  if it.stage1 ~= state or it.stage2 ~= stage then
    it.stage1, it.stage2 = state, stage
    item_changed(it)
  end
end

local function stage_from_json(j)
  local st = {
    codes = commasplit(j.codes),
    inherit = to_bool(j.inherit_codes, true),
    img = j.img or '',
    name = j.name or '',
  }
  st.codeset = {}
  for _, c in ipairs(st.codes) do st.codeset[c:lower()] = true end
  return st
end

local function json_item_from_json(j)
  local it = {
    name = j.name or '',
    type = j.type or '',
    loop = to_bool(j.loop, false),
    allow_disabled = to_bool(j.allow_disabled, true),
    img = j.img or '',
    min_count = math.tointeger(j.min_quantity) or 0,
    stages = {},
    stage1 = 0,
    stage2 = 0,
    count = 0,
    overlay = '',
    overlay_color = '',
    listeners = {},
  }
  it.max_count = math.tointeger(j.max_quantity) or math.min(-1, it.min_count - 1)
  it.increment = math.tointeger(j.increment) or 1
  it.decrement = math.tointeger(j.decrement) or it.increment
  it.codes = commasplit(j.codes)
  it.codeset = {}
  for _, c in ipairs(it.codes) do it.codeset[c:lower()] = true end

  if it.type == 'toggle' or it.type == 'toggle_badged' then
    it.allow_disabled = true
  elseif it.type == 'progressive_toggle' then
    it.loop = true
    it.allow_disabled = true
  elseif it.type == 'static' then
    it.allow_disabled = false
    it.stage1 = 1
  end

  if type(j.stages) == 'table' then
    for _, v in ipairs(j.stages) do it.stages[#it.stages + 1] = stage_from_json(v) end
  end

  if it.type == 'composite_toggle' and type(j.images) == 'table' then
    it.left_code = j.item_left or ''
    it.right_code = j.item_right or ''
    for n = 0, 3 do
      for _, v in ipairs(j.images) do
        if to_bool(v.left, false) == ((n & 1) ~= 0) and to_bool(v.right, false) == ((n & 2) ~= 0) then
          local codes = (n == 3) and (it.left_code .. ',' .. it.right_code)
              or (n == 2) and it.right_code or it.left_code
          it.stages[#it.stages + 1] = stage_from_json({ codes = codes, inherit_codes = false, img = v.img })
          break
        end
      end
    end
    it.stage1 = 1
  end

  if it.type == 'toggle_badged' and type(j.base_item) == 'string' then
    it.base_item = j.base_item
  end
  if it.type == 'toggle' or it.type == 'toggle_badged' or it.type == 'progressive_toggle' then
    if to_bool(j.initial_active_state, false) then it.stage1 = 1 end
  end

  it.stage2 = math.max(0, math.min(math.tointeger(j.initial_stage_idx) or 0, #it.stages - 1))
  it.count = math.max(it.min_count, math.tointeger(j.initial_quantity) or 0)
  if it.max_count >= it.min_count and it.count > it.max_count then it.count = it.max_count end
  if it.type == 'consumable' and it.count > 0 then it.stage1 = 1 end

  -- PopTracker matches codes case-insensitively (JSONITEM_CI_QUIRK)
  it.allcodes = {}
  for c in pairs(it.codeset) do it.allcodes[c] = true end
  if it.type ~= 'composite_toggle' then
    for _, st in ipairs(it.stages) do
      for c in pairs(st.codeset) do it.allcodes[c] = true end
    end
  end

  it.object = setmetatable({ __item = it }, JsonItemMT)
  return it
end

-- code must be lower case
local function json_item_provides(it, code)
  if not it.allcodes[code] then return 0 end
  if it.type == 'composite_toggle' then
    if it.codeset[code] then
      return ((it.stage2 & 1) ~= 0 and 1 or 0) + ((it.stage2 & 2) ~= 0 and 1 or 0)
    end
    return 0
  end
  if #it.stages > it.stage2 then
    if it.allow_disabled and it.stage1 == 0 then return 0 end
    for i = it.stage2, 0, -1 do
      local st = it.stages[i + 1]
      if st.codeset[code] then return 1 end
      if not st.inherit then break end
    end
    return 0
  end
  if it.count ~= 0 then return it.count end
  return it.stage1 ~= 0 and 1 or 0
end

local function stage_image(it)
  local st = it.stages[it.stage2 + 1]
  return (st and st.img ~= '' and st.img) or it.img
end

JsonItemMT.__index = function(obj, key)
  local it = rawget(obj, '__item')
  if key == 'AcquiredCount' then return it.count
  elseif key == 'Active' then return it.stage1 ~= 0
  elseif key == 'CurrentStage' then
    if it.type == 'progressive' and it.allow_disabled then
      return it.stage1 ~= 0 and it.stage2 + 1 or 0
    end
    return it.stage2
  elseif key == 'MinCount' then return it.min_count
  elseif key == 'MaxCount' then return it.max_count
  elseif key == 'Owner' then return {}
  elseif key == 'Increment' then return it.increment
  elseif key == 'Decrement' then return it.decrement
  elseif key == 'Type' then return it.type
  elseif key == 'Name' then return it.name
  elseif key == 'Icon' then return stage_image(it)
  elseif key == 'IgnoreUserInput' then return false
  elseif key == 'BadgeText' then return it.overlay
  elseif key == 'BadgeTextColor' then return it.overlay_color
  elseif key == 'SetOverlay' then
    return function(self, text) it.overlay = tostring(text or '') end
  elseif key == 'SetOverlayBackground' or key == 'SetOverlayFontSize' or key == 'SetOverlayAlign' then
    return function() end
  end
  return nil
end

JsonItemMT.__newindex = function(obj, key, value)
  local it = rawget(obj, '__item')
  if key == 'AcquiredCount' then
    local val = math.tointeger(value) or math.floor(tonumber(value) or 0)
    if it.max_count >= it.min_count and val > it.max_count then val = it.max_count end
    if val < it.min_count then val = it.min_count end
    if val == it.count then return end
    it.count = val
    if it.type == 'consumable' then it.stage1 = (it.count > 0) and 1 or 0 end
    item_changed(it)
  elseif key == 'Active' then
    local val
    if math.type(value) == 'integer' then val = value > 0 else val = value and true or false end
    if it.type == 'progressive' and it.allow_disabled and not val then
      it.stage2 = 0
    elseif not it.allow_disabled then
      val = true
    end
    local v = val and 1 or 0
    if it.stage1 ~= v then
      it.stage1 = v
      item_changed(it)
    end
  elseif key == 'CurrentStage' then
    local val = math.tointeger(value) or math.floor(tonumber(value) or 0)
    if val < 0 then val = 0 end
    local en = it.stage1
    if it.type == 'progressive' and it.allow_disabled then
      if val == 0 then en = 0; val = 0 else en = 1; val = val - 1 end
    end
    if #it.stages > 0 and val >= #it.stages then val = #it.stages - 1 end
    if it.stage2 ~= val or it.stage1 ~= en then
      it.stage1, it.stage2 = en, val
      item_changed(it)
    end
  elseif key == 'MinCount' then
    it.min_count = value
    if it.min_count > it.count then it.count = it.min_count; item_changed(it) end
  elseif key == 'MaxCount' then
    it.max_count = value
    if it.max_count >= it.min_count and it.count > it.max_count then it.count = it.max_count; item_changed(it) end
  elseif key == 'BadgeText' then it.overlay = tostring(value or '')
  elseif key == 'BadgeTextColor' then it.overlay_color = tostring(value or '')
  elseif key == 'Icon' or key == 'IconMods' or key == 'IgnoreUserInput' or key == 'Name' then
    -- display only
  else
    print('Set JsonItem(' .. it.name .. ').' .. tostring(key) .. ' unknown')
  end
end

-- ------------------------------------------------------------------ Lua items

local LuaItemMT = {}
local lua_item_props = {
  Name = true, ItemState = true, Icon = true, IconMods = true, OnLeftClickFunc = true,
  OnRightClickFunc = true, OnMiddleClickFunc = true, CanProvideCodeFunc = true, ProvidesCodeFunc = true,
  AdvanceToCodeFunc = true, SaveFunc = true, LoadFunc = true, PropertyChangedFunc = true,
  PotentialIcon = true, BadgeText = true, BadgeTextColor = true, MaskInput = true,
}

local function lua_item_get(li, key)
  if type(li.props.ItemState) == 'table' then return li.props.ItemState[key] end
  return li.properties[key]
end

LuaItemMT.__index = function(obj, key)
  local li = rawget(obj, '__item')
  if lua_item_props[key] then return li.props[key] end
  if key == 'Owner' then return {} end
  if key == 'Type' then return 'custom' end
  if key == 'Get' then return function(self, k) return lua_item_get(li, k) end end
  if key == 'Set' then
    return function(self, k, value)
      if lua_item_get(li, k) == value then return end
      if type(li.props.ItemState) == 'table' then li.props.ItemState[k] = value else li.properties[k] = value end
      local fn = li.props.PropertyChangedFunc
      if fn then
        local ok, err = pcall(fn, obj, k, value)
        if not ok then print('Error calling Item:propertyChanged: ' .. tostring(err)) end
      end
      invalidate()
    end
  end
  return nil
end

LuaItemMT.__newindex = function(obj, key, value)
  local li = rawget(obj, '__item')
  if lua_item_props[key] then
    li.props[key] = value
    if key == 'Icon' or key == 'IconMods' or key == 'BadgeText' then return end
    invalidate()
  end
end

local function lua_item_can_provide(li, code)
  local fn = li.props.CanProvideCodeFunc
  if not fn then return false end
  local ok, res = pcall(fn, li.object, code)
  if not ok then print('Error calling Item:CanProvideCode: ' .. tostring(res)); return false end
  return res and true or false
end

local function lua_item_provides(li, code)
  local fn = li.props.ProvidesCodeFunc
  if not fn then return 0 end
  local ok, res = pcall(fn, li.object, code)
  if not ok then print('Error calling Item:ProvidesCode: ' .. tostring(res)); return 0 end
  if type(res) == 'boolean' then return res and 1 or 0 end
  if type(res) == 'number' then return math.floor(res) end
  return 0
end

-- ------------------------------------------------------------------ locations

local function parse_rule(v, rule)
  if type(v) == 'string' then
    commasplit(v, rule)
  elseif type(v) == 'table' then
    for _, part in ipairs(v) do
      if type(part) == 'string' then rule[#rule + 1] = part end
    end
  else
    return false
  end
  return true
end

local function copy_list(l)
  local out = {}
  for i, v in ipairs(l) do out[i] = v end
  return out
end

-- PopTracker combines a node's rules with its parent's: every parent rule AND every own rule
local function combine_rules(own, parent_rules)
  local rules = {}
  if type(own) == 'table' and #own > 0 then
    for _, v in ipairs(own) do
      local new_rule = {}
      if parse_rule(v, new_rule) then
        for _, old in ipairs(parent_rules) do
          local r = copy_list(old)
          for _, t in ipairs(new_rule) do r[#r + 1] = t end
          rules[#rules + 1] = r
        end
        if #parent_rules == 0 then rules[#rules + 1] = new_rule end
      end
    end
  elseif type(own) == 'string' and own ~= '' then
    for _, old in ipairs(parent_rules) do
      local r = copy_list(old)
      r[#r + 1] = own
      rules[#rules + 1] = r
    end
    if #parent_rules == 0 then rules[#rules + 1] = { own } end
  else
    rules = parent_rules
  end
  return rules
end

local SectionMT, LocationMT = {}, {}
local is_reachable_section, is_reachable_location -- defined below

local function section_from_json(j, parent_id, access_rules, visibility_rules)
  local sec = {
    parent_id = parent_id,
    name = j.name or '',
    short_name = j.short_name,
    clear_as_group = to_bool(j.clear_as_group, true),
    hosted = commasplit(j.hosted_item),
    ref = type(j.ref) == 'string' and j.ref or '',
    cleared = 0,
    capture = to_bool(j.capture_item, false),
  }
  sec.item_count = (#sec.hosted == 0 and sec.ref == '') and 1 or 0
  sec.item_count = math.tointeger(j.item_count) or sec.item_count
  sec.access_rules = combine_rules(j.access_rules, access_rules)
  sec.visibility_rules = combine_rules(j.visibility_rules, visibility_rules)
  sec.full_id = parent_id .. '/' .. sec.name
  sec.object = setmetatable({ __sec = sec }, SectionMT)
  return sec
end

local function map_location_from_json(j)
  local ml = {
    map = j.map or '',
    x = math.tointeger(j.x) or 0,
    y = math.tointeger(j.y) or 0,
    size = math.tointeger(j.size) or -1,
    border = math.tointeger(j.border_thickness) or -1,
    visibility_rules = {},
    invisibility_rules = {},
  }
  local function rules_from(v, out)
    if type(v) == 'table' then
      for _, r in ipairs(v) do
        local rule = {}
        if parse_rule(r, rule) then out[#out + 1] = rule end
      end
    elseif type(v) == 'string' then
      out[#out + 1] = { v }
    end
  end
  rules_from(j.restrict_visibility_rules, ml.visibility_rules)
  rules_from(j.force_invisibility_rules, ml.invisibility_rules)
  return ml
end

-- parent_lookup is the list of locations loaded by earlier AddLocations calls, as in PopTracker
local function locations_from_json(j, parent_lookup, prev_access, prev_visibility, parent_name, out)
  if type(j) ~= 'table' then return out end
  if j[1] ~= nil or next(j) == nil then
    for _, v in ipairs(j) do
      locations_from_json(v, parent_lookup, prev_access, prev_visibility, parent_name, out)
    end
    return out
  end
  local name = j.name or ''
  local parent = j.parent or ''
  local parent_loc
  if parent ~= '' then
    if parent:sub(1, 1) == '@' then parent = parent:sub(2) end
    for _, l in ipairs(parent_lookup) do
      if l.id == parent then parent_loc = l; break end
    end
    if not parent_loc then
      for _, l in ipairs(parent_lookup) do
        if #l.id > #parent and l.id:sub(-#parent) == parent then parent_loc = l; break end
      end
    end
    if not parent_loc then
      print('Location: did not find parent "' .. parent .. '" for "' .. name .. '"')
    end
  end
  local parent_access = parent_loc and parent_loc.access_rules or prev_access
  local parent_visibility = parent_loc and parent_loc.visibility_rules or prev_visibility
  local access_rules = combine_rules(j.access_rules, parent_access)
  local visibility_rules = combine_rules(j.visibility_rules, parent_visibility)

  local loc = {
    name = name,
    short_name = j.short_name,
    parent_name = parent_name,
    access_rules = access_rules,
    visibility_rules = visibility_rules,
    map_locations = {},
    sections = {},
  }
  loc.id = (parent_name == '') and name or (parent_name .. '/' .. name)
  if type(j.map_locations) == 'table' then
    for _, v in ipairs(j.map_locations) do loc.map_locations[#loc.map_locations + 1] = map_location_from_json(v) end
  end
  if type(j.sections) == 'table' then
    for _, v in ipairs(j.sections) do
      loc.sections[#loc.sections + 1] = section_from_json(v, loc.id, access_rules, visibility_rules)
    end
  end
  loc.object = setmetatable({ __loc = loc }, LocationMT)
  out[#out + 1] = loc

  if type(j.children) == 'table' then
    local full = (parent_name == '') and name or (parent_name .. '/' .. name)
    locations_from_json(j.children, parent_lookup, access_rules, visibility_rules, full, out)
  end
  return out
end

local blank_location = { id = '', name = '', sections = {}, map_locations = {}, access_rules = {}, visibility_rules = {} }

local function get_location(id, partial)
  local loc = location_by_id[id]
  if loc then return loc end
  if partial then
    if not id:find('/', 1, true) then
      for _, l in ipairs(locations) do
        if l.name == id then return l end
      end
    else
      local search = '/' .. id
      for _, l in ipairs(locations) do
        if #l.id > #search and l.id:sub(-#search) == search then return l end
      end
    end
  end
  return blank_location
end

local function get_section(full)
  local slash = full:match('^.*()/')
  if not slash then return nil end
  local loc = get_location(full:sub(1, slash - 1), true)
  local name = full:sub(slash + 1)
  for _, sec in ipairs(loc.sections) do
    if sec.name == name then return sec, loc end
  end
  return nil
end

local function real_section(sec)
  if sec.ref ~= '' then return get_section(sec.ref) or sec end
  return sec
end

-- ------------------------------------------------------------------ code lookups

local find_object
local provider_count

local function run_lua_code(code)
  local work = code
  if work:sub(1, 1) == '$' then work = work:sub(2) end
  local parts = {}
  for p in (work .. '|'):gmatch('(.-)|') do parts[#parts + 1] = p end
  local fn = _G[parts[1]]
  if type(fn) ~= 'function' then
    print('Missing Lua function for ' .. code)
    return 0
  end
  local ok, res = pcall(fn, table.unpack(parts, 2))
  if not ok then
    print('Error running ' .. code .. ':\n' .. tostring(res))
    return 0
  end
  if type(res) == 'number' then return math.floor(res) end
  if res == true then return 1 end
  if type(res) == 'string' then return math.floor(tonumber(res) or 0) end
  return 0
end

provider_count = function(code)
  local cached = provider_cache[code]
  if cached then return cached end
  local res = 0
  if code:sub(1, 1) == '$' then
    lua_codes_stack[#lua_codes_stack + 1] = code
    res = run_lua_code(code)
    if not indirect_codes[code] then provider_cache[code] = res end
    lua_codes_stack[#lua_codes_stack] = nil
    return res
  end
  local lower = code:lower()
  for _, it in ipairs(json_items) do res = res + json_item_provides(it, lower) end
  for _, li in ipairs(lua_items) do
    if lua_item_can_provide(li, code) then
      lua_codes_stack[#lua_codes_stack + 1] = code
      res = res + lua_item_provides(li, code)
      lua_codes_stack[#lua_codes_stack] = nil
    end
  end
  if not indirect_codes[code] then provider_cache[code] = res end
  return res
end

find_object = function(code)
  local cached = object_cache[code]
  if cached then
    if code:sub(1, 1) == '@' then mark_indirect() end
    return cached
  end
  if code:sub(1, 1) == '@' then
    local sec = get_section(code:sub(2))
    if sec then
      mark_indirect()
      object_cache[code] = sec.object
      return sec.object
    end
    local loc = get_location(code:sub(2), true)
    if loc.id ~= '' then
      mark_indirect()
      object_cache[code] = loc.object
      return loc.object
    end
  else
    local lower = code:lower()
    for _, it in ipairs(json_items) do
      if it.allcodes[lower] then object_cache[code] = it.object; return it.object end
    end
    for _, li in ipairs(lua_items) do
      if lua_item_can_provide(li, code) then object_cache[code] = li.object; return li.object end
    end
  end
  print('Did not find object for code "' .. code .. '".')
  return nil
end

local function item_exists(code)
  if code:sub(1, 1) == '@' then return false end
  local lower = code:lower()
  for _, it in ipairs(json_items) do
    if it.allcodes[lower] then return true end
  end
  for _, li in ipairs(lua_items) do
    if lua_item_can_provide(li, code) then return true end
  end
  return false
end

-- ------------------------------------------------------------------ rule resolution

local is_visible_location, is_visible_section

local function resolve_rules(rules, visibility, glitched_scoutable_as_glitched)
  local glitched_reachable, inspect_only_reachable = false, false
  if #rules == 0 then return NORMAL end
  for _, ruleset in ipairs(rules) do
    if #ruleset == 0 then return NORMAL end
    local reachable = NORMAL
    local inspect_only = false
    for _, rule in ipairs(ruleset) do
      if rule ~= '' then
        local s = rule
        if s:sub(1, 1) == '{' then
          inspect_only = true
          s = s:sub(2)
        end
        if inspect_only and s:sub(-1) == '}' then s = s:sub(1, -2) end
        local optional = false
        if #s > 1 and s:sub(1, 1) == '[' and s:sub(-1) == ']' then
          optional = true
          s = s:sub(2, -2)
        end
        if not (inspect_only and s == '') then
          local is_level = s:sub(1, 1) == '^'
          local is_ref = s:sub(1, 1) == '@'
          local count = 1
          local p = s:find(':', 1, true)
          if not is_level and not is_ref and p then
            count = math.tointeger(tonumber(s:sub(p + 1):match('^%-?%d+') or '0')) or 0
            s = s:sub(1, p - 1)
          end
          local bad = false
          if is_level then
            if #s < 3 or s:sub(2, 2) ~= '$' then
              print('Warning: invalid rule "' .. s .. '"')
              reachable = NONE
              bad = true
            else
              s = s:sub(2)
            end
          end
          if bad then break end
          if s:sub(1, 1) == '@' then
            local locid = s:sub(2)
            local loc = get_location(locid, true)
            local match = false
            local sub = NONE
            if loc.id ~= '' then
              if visibility then
                sub = is_visible_location(loc) and NORMAL or NONE
              else
                sub = is_reachable_location(loc)
              end
              match = true
            else
              local slash = locid:match('^.*()/')
              if slash then
                local subloc = get_location(locid:sub(1, slash - 1), true)
                local secname = locid:sub(slash + 1)
                for _, subsec in ipairs(subloc.sections) do
                  if subsec.name == secname then
                    if visibility then
                      sub = is_visible_section(subloc, subsec) and NORMAL or NONE
                    else
                      sub = is_reachable_section(subloc, subsec)
                    end
                    match = true
                    break
                  end
                end
              end
            end
            if match then
              if not inspect_only and sub == INSPECT then
                sub = NONE
              elseif optional and sub == NONE then
                sub = SEQUENCE_BREAK
              elseif sub == NONE then
                reachable = NONE
              end
              if sub == SEQUENCE_BREAK and reachable ~= NONE then reachable = SEQUENCE_BREAK end
            else
              print('Could not find location ' .. s .. ' for access rule!')
            end
            if reachable == NONE then break end
          else
            local n = provider_count(s)
            if is_level then
              local sub = n
              if not inspect_only and sub == INSPECT then
                inspect_only = true
              elseif optional and sub == NONE then
                sub = SEQUENCE_BREAK
              elseif sub == NONE then
                reachable = NONE
              end
              if sub == SEQUENCE_BREAK and reachable ~= NONE then reachable = SEQUENCE_BREAK end
              if reachable == NONE then break end
            elseif n < count then
              if optional then
                reachable = SEQUENCE_BREAK
              else
                reachable = NONE
                break
              end
            end
          end
        end
      end
    end
    if reachable == NORMAL and not inspect_only then return NORMAL end
    if reachable ~= NONE and inspect_only then inspect_only_reachable = true end
    if reachable == SEQUENCE_BREAK then glitched_reachable = true end
  end
  local glitched_scoutable = glitched_reachable and inspect_only_reachable
  if glitched_scoutable and not glitched_scoutable_as_glitched then return INSPECT end
  if glitched_reachable then return SEQUENCE_BREAK end
  if inspect_only_reachable then return INSPECT end
  return NONE
end

local function cache_accessibility()
  if not accessibility_stale then return end
  updating_cache = true
  accessibility_cache = {}
  accessibility_stale = false
  local done = false
  while not done do
    done = true
    for _, loc in ipairs(locations) do
      local old = accessibility_cache[loc.id]
      if old ~= NORMAL then
        local res = resolve_rules(loc.access_rules, false, false)
        if old ~= res then
          accessibility_cache[loc.id] = res
          done = false
        end
      end
      for _, sec in ipairs(loc.sections) do
        local id = loc.id .. '/' .. sec.name
        local old_s = accessibility_cache[id]
        if old_s ~= NORMAL then
          local res = resolve_rules(sec.access_rules, false, false)
          if old_s ~= res then
            accessibility_cache[id] = res
            done = false
          end
        end
      end
    end
  end
  updating_cache = false
end

local function cache_visibility()
  if not visibility_stale then return end
  updating_cache = true
  visibility_cache = {}
  visibility_stale = false
  local done = false
  while not done do
    done = true
    for _, loc in ipairs(locations) do
      if #loc.visibility_rules > 0 then
        local old = visibility_cache[loc.id]
        if old ~= true then
          local res = resolve_rules(loc.visibility_rules, true, false) ~= NONE
          if old ~= res then
            visibility_cache[loc.id] = res
            done = false
          end
        end
      end
      for _, sec in ipairs(loc.sections) do
        if #sec.visibility_rules > 0 then
          local id = loc.id .. '/' .. sec.name
          local old = visibility_cache[id]
          if old ~= true then
            local res = resolve_rules(sec.visibility_rules, true, false) ~= NONE
            if old ~= res then
              visibility_cache[id] = res
              done = false
            end
          end
        end
      end
    end
  end
  updating_cache = false
end

is_reachable_section = function(_, sec)
  cache_accessibility()
  local real = real_section(sec)
  return accessibility_cache[real.full_id] or NONE
end

is_reachable_location = function(loc)
  cache_accessibility()
  return accessibility_cache[loc.id] or NONE
end

is_visible_section = function(_, sec)
  local real = real_section(sec)
  if #real.visibility_rules == 0 then return true end
  cache_visibility()
  return visibility_cache[real.full_id] or false
end

is_visible_location = function(loc)
  if #loc.visibility_rules == 0 then return true end
  cache_visibility()
  return visibility_cache[loc.id] or false
end

local function is_visible_map_location(ml)
  if #ml.invisibility_rules > 0 and resolve_rules(ml.invisibility_rules, true, false) ~= NONE then
    return false
  end
  return resolve_rules(ml.visibility_rules, true, false) ~= NONE
end

SectionMT.__index = function(obj, key)
  local sec = rawget(obj, '__sec')
  if key == 'Owner' then return {} end
  if key == 'AvailableChestCount' then return sec.item_count - sec.cleared end
  if key == 'ChestCount' then return sec.item_count end
  if key == 'FullID' then return sec.full_id end
  if key == 'Name' then return sec.name end
  if key == 'Highlight' then return 0 end
  if key == 'AccessibilityLevel' then
    if sec.cleared >= sec.item_count then
      local done = true
      for _, hosted in ipairs(sec.hosted) do
        if provider_count(hosted) < 1 then done = false; break end
      end
      if done then return CLEARED end
    end
    return is_reachable_section(nil, sec)
  end
  return nil
end

SectionMT.__newindex = function(obj, key, value)
  local sec = rawget(obj, '__sec')
  if key == 'AvailableChestCount' then
    local val = math.tointeger(value) or math.floor(tonumber(value) or 0)
    local cleared = sec.item_count - val
    if cleared < 0 then cleared = 0 end
    if cleared > sec.item_count then cleared = sec.item_count end
    if cleared ~= sec.cleared then
      sec.cleared = cleared
      invalidate()
    end
  end
end

LocationMT.__index = function(obj, key)
  local loc = rawget(obj, '__loc')
  if key == 'Owner' then return {} end
  if key == 'AccessibilityLevel' then return is_reachable_location(loc) end
  if key == 'Name' then return loc.name end
  return nil
end
LocationMT.__newindex = function() end

-- ------------------------------------------------------------------ memory and auto-tracking

local memory = {}          -- { base = RAM address & 0x7FFFFFFF, data = string }
local memory_connected = false
local watches = {}

local function mem_byte(addr)
  addr = addr & 0x7FFFFFFF
  for _, region in ipairs(memory) do
    local off = addr - region.base
    if off >= 0 and off < #region.data then return region.data:byte(off + 1) end
  end
  return 0
end

local function mem_read(addr, len)
  local out = {}
  for i = 0, len - 1 do out[i + 1] = string.char(mem_byte(addr + i)) end
  return table.concat(out)
end

-- the host's cache is read in host (little endian) order, like PopTracker's readInt<>
local function mem_u16(addr) return mem_byte(addr) | (mem_byte(addr + 1) << 8) end
local function mem_u32(addr) return mem_u16(addr) | (mem_u16(addr + 2) << 16) end

AutoTracker = {}
function AutoTracker:ReadUInt8(addr) return mem_byte(addr) end
function AutoTracker:ReadUInt16(addr) return mem_u16(addr) end
function AutoTracker:ReadUInt24(addr) return mem_u32(addr) & 0xFFFFFF end
function AutoTracker:ReadUInt32(addr) return mem_u32(addr) end
function AutoTracker:ReadU8(seg, off) return mem_byte(seg + (off or 0)) end
function AutoTracker:ReadU16(seg, off) return mem_u16(seg + (off or 0)) end
function AutoTracker:ReadU24(seg, off) return mem_u32(seg + (off or 0)) & 0xFFFFFF end
function AutoTracker:ReadU32(seg, off) return mem_u32(seg + (off or 0)) end
function AutoTracker:GetConnectionState() return memory_connected and 3 or 0 end
function AutoTracker:ReadVariable() return nil end

-- ------------------------------------------------------------------ images (paths only)

ImageReference = {}
function ImageReference:FromPackRelativePath(p) return p end
function ImageReference:FromImageReference(ref, mods)
  if mods and mods ~= '' then return tostring(ref) .. ':' .. mods end
  return ref
end

-- ------------------------------------------------------------------ ScriptHost

ScriptHost = {}

function ScriptHost:LoadScript(path)
  local src = host_read(path)
  if not src then
    print('ScriptHost: could not read ' .. tostring(path))
    return false
  end
  local chunk, err = load(src, '@' .. path)
  if not chunk then
    print('ScriptHost: error loading ' .. path .. ': ' .. tostring(err))
    return false
  end
  local ok, res = pcall(chunk)
  if not ok then
    print('ScriptHost: error running ' .. path .. ': ' .. tostring(res))
    return false
  end
  return res == nil and true or res
end

function ScriptHost:AddMemoryWatch(name, addr, len, callback, interval)
  ScriptHost:RemoveMemoryWatch(name)
  if type(callback) ~= 'function' or not len or len < 1 then return nil end
  watches[#watches + 1] = { name = name, addr = addr, len = len, callback = callback, data = nil, dirty = false }
  return name
end

function ScriptHost:RemoveMemoryWatch(name)
  for i, w in ipairs(watches) do
    if w.name == name then table.remove(watches, i); return true end
  end
  return false
end

function ScriptHost:AddWatchForCode() return nil end
function ScriptHost:RemoveWatchForCode() return false end
function ScriptHost:AddVariableWatch() return nil end
function ScriptHost:AddOnFrameHandler() return nil end
function ScriptHost:AddOnLocationSectionChangedHandler() return nil end

function ScriptHost:CreateLuaItem()
  local li = { props = {}, properties = {} }
  li.object = setmetatable({ __item = li }, LuaItemMT)
  lua_items[#lua_items + 1] = li
  object_cache = {}
  return li.object
end

-- ------------------------------------------------------------------ Tracker

Tracker = { ActiveVariantUID = 'standard' }

function Tracker:AddItems(path)
  local src = host_read(path)
  if not src then print('Tracker: unable to read ' .. path); return false end
  local j = json.decode(src)
  provider_cache = {}
  object_cache = {}
  accessibility_stale, visibility_stale = true, true
  for _, v in ipairs(j) do
    if type(v) == 'table' then
      local it = json_item_from_json(v)
      json_items[#json_items + 1] = it
    end
  end
  -- link composite toggles with their parts (both directions)
  for _, it in ipairs(json_items) do
    if it.type == 'composite_toggle' and not it.linked then
      it.linked = true
      local function part(code)
        if code == nil or code == '' then return nil end
        local lower = code:lower()
        for _, other in ipairs(json_items) do
          if other ~= it and other.allcodes[lower] then return other end
        end
      end
      local left, right = part(it.left_code), part(it.right_code)
      local n = 0
      if left then
        if left.stage1 ~= 0 then n = n + 1 end
        left.listeners[#left.listeners + 1] = function(p)
          item_set_state(it, 1, p.stage1 ~= 0 and (it.stage2 | 1) or (it.stage2 & ~1))
        end
      end
      if right then
        if right.stage1 ~= 0 then n = n + 2 end
        right.listeners[#right.listeners + 1] = function(p)
          item_set_state(it, 1, p.stage1 ~= 0 and (it.stage2 | 2) or (it.stage2 & ~2))
        end
      end
      it.listeners[#it.listeners + 1] = function(c)
        if left then item_set_state(left, (c.stage2 & 1) ~= 0 and 1 or 0) end
        if right then item_set_state(right, (c.stage2 & 2) ~= 0 and 1 or 0) end
      end
      it.stage1, it.stage2 = 1, n
    end
  end
  return true
end

function Tracker:AddLocations(path)
  local src = host_read(path)
  if not src then print('Tracker: unable to read ' .. path); return false end
  local j = json.decode(src)
  provider_cache = {}
  object_cache = {}
  accessibility_stale, visibility_stale = true, true
  local lookup = copy_list(locations)
  local new = locations_from_json(j, lookup, {}, {}, '', {})
  for _, loc in ipairs(new) do
    if location_by_id[loc.id] then
      -- PopTracker renames duplicates to "id[n]"
      local n = 1
      while location_by_id[loc.id .. '[' .. n .. ']'] do n = n + 1 end
      loc.id = loc.id .. '[' .. n .. ']'
      for _, sec in ipairs(loc.sections) do sec.full_id = loc.id .. '/' .. sec.name end
    end
    locations[#locations + 1] = loc
    location_by_id[loc.id] = loc
  end
  return true
end

function Tracker:AddMaps(path)
  local src = host_read(path)
  if not src then print('Tracker: unable to read ' .. path); return false end
  for _, m in ipairs(json.decode(src)) do maps[#maps + 1] = m end
  return true
end

function Tracker:AddLayouts() return true end
function Tracker:FindObjectForCode(code) return find_object(code) end
function Tracker:ProviderCountForCode(code) return provider_count(code) end
function Tracker:UiHint(name, value) ui_hints[name] = value end
function Tracker:GetUiHint(name) return ui_hints[name] end
function Tracker:OpenLink() return false end

-- ------------------------------------------------------------------ host API

local function hex_to_bytes(hex)
  return (hex:gsub('..', function(h) return string.char(tonumber(h, 16)) end))
end

-- regions: JSON text [[address, "hex"], ...]; replaces the whole memory snapshot
function __set_memory(regions_json)
  local regions = json.decode(regions_json)
  memory = {}
  for _, r in ipairs(regions) do
    memory[#memory + 1] = { base = r[1] & 0x7FFFFFFF, data = hex_to_bytes(r[2]) }
  end
  memory_connected = #memory > 0
end

-- like ScriptHost's memory watch update: mark changed watches dirty, then run their callbacks
function __tick()
  if not memory_connected then return state_serial end
  for _, w in ipairs(watches) do
    local new = mem_read(w.addr, w.len)
    if w.data ~= new then
      w.data = new
      w.dirty = true
    end
  end
  local i = 1
  while i <= #watches do
    local w = watches[i]
    if w.dirty then
      local name = w.name
      local ok, res = pcall(w.callback, AutoTracker)
      if not ok then
        print('Memory Watch Callback for ' .. name .. ': ' .. tostring(res))
        res = true
      end
      if watches[i] and watches[i].name == name and res ~= false then watches[i].dirty = false end
      if not watches[i] or watches[i].name ~= name then i = i - 1 end
    end
    i = i + 1
  end
  return state_serial
end

-- like TrackerView::CalculateLocationState: bit 0 reachable, 1 unreachable, 2 sequence break,
-- 3 inspectable; 0 = all done; -1 = nothing to show
local function location_state(loc)
  local reachable, unreachable, glitched, checkable, visible = false, false, false, false, false
  for _, og in ipairs(loc.sections) do
    local sec = real_section(og)
    if is_visible_section(loc, sec) then
      local hosted = {}
      local skip = false
      if sec.cleared >= sec.item_count then
        for _, code in ipairs(sec.hosted) do
          if item_exists(code) then hosted[#hosted + 1] = code end
        end
        if sec.item_count < 1 and #hosted == 0 then skip = true end
      end
      if not skip then
        visible = true
        local done = false
        if sec.cleared >= sec.item_count then
          done = true
          for _, code in ipairs(hosted) do
            if provider_count(code) == 0 then done = false; break end
          end
        end
        if not done then
          local r = is_reachable_section(loc, sec)
          if r == NORMAL then reachable = true
          elseif r == NONE then unreachable = true
          elseif r == INSPECT then checkable = true
          else glitched = true end
        end
      end
    end
  end
  if not visible then return -1 end
  return (checkable and 8 or 0) | (glitched and 4 or 0) | (unreachable and 2 or 0) | (reachable and 1 or 0)
end

local function section_state(loc, sec)
  if not is_visible_section(loc, sec) then return nil end
  local real = real_section(sec)
  local done = real.cleared >= real.item_count
  if done then
    for _, code in ipairs(real.hosted) do
      if item_exists(code) and provider_count(code) == 0 then done = false; break end
    end
  end
  if done and real.item_count < 1 and #real.hosted == 0 then return nil end
  return {
    name = sec.name,
    short = sec.short_name,
    left = real.item_count - real.cleared,
    total = real.item_count,
    level = done and CLEARED or is_reachable_section(loc, real),
  }
end

-- everything the page draws, as JSON text
function __export()
  local out = { maps = maps, locations = {}, hints = ui_hints, serial = state_serial }
  for _, loc in ipairs(locations) do
    if #loc.map_locations > 0 then
      local entry = { id = loc.id, name = loc.short_name or loc.name, full = loc.name, pins = {}, sections = {} }
      local state = location_state(loc)
      for _, ml in ipairs(loc.map_locations) do
        if is_visible_map_location(ml) then
          entry.pins[#entry.pins + 1] = { map = ml.map, x = ml.x, y = ml.y, size = ml.size, border = ml.border }
        end
      end
      for _, sec in ipairs(loc.sections) do
        local s = section_state(loc, sec)
        if s then entry.sections[#entry.sections + 1] = s end
      end
      entry.state = state
      if state ~= -1 and #entry.pins > 0 then out.locations[#out.locations + 1] = entry end
    end
  end
  return json.encode(out)
end

-- items the page shows next to the map, as JSON text: code -> count
function __export_items(codes_json)
  local out = {}
  for _, code in ipairs(json.decode(codes_json)) do out[code] = provider_count(code) end
  return json.encode(out)
end

function __init(variant)
  Tracker.ActiveVariantUID = variant or 'standard'
  ScriptHost:LoadScript('scripts/init.lua')
end
