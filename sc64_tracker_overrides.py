"""Hides uninteresting checks in the PopTracker OoTR pack, live, using the seed's spoiler log.

Three kinds of checks can be hidden:
  - excluded ones ("disabled_locations"), unless they still hold a song (songs are shuffled among song
    locations only, so an excluded song location can hold one);
  - junk ones: those holding what the randomizer itself counts as junk (rupees, ammo, recovery hearts,
    ice traps). This uses the spoiler, so what is left in the tracker gives the seed away;
  - every check in a barren region (the spoiler's ":barren_regions": nothing there is needed to win),
    but songs, which warp songs make worth getting anyway.

How: install() writes, once per pack version, copies of the pack's location files into PopTracker's
user-override folder in which every section is only visible if the Lua function sc64_shown() says so,
plus a Lua script (scripts/sc64_bridge.lua, loaded from a copy of the pack's init.lua). The script
watches a memory block the bridge serves next to the game's RAM (VISIBILITY_ADDRESS) and gets from it
which sections to hide; visibility_block() builds that block. So a new seed, another spoiler log or a
changed checkbox shows in the tracker at once; only install() needs the pack reloaded, once.

The pack groups some checks into one section ("KF Midos Chests": 4 chests). If only some of a group are
hidden, the script lowers the section's count instead, and tells the pack's chest auto-tracking to count
the hidden chests as opened, so the group still clears when the other chests are opened.
"""
import io
import json
import os
import re
import struct
import zipfile

PACK_UID = 'ootrando_overworldmap_hamsda_coavins'
LOCATION_FILES = (
    'locations/overworld.json',
    'locations/dungeons.json',
    'locations/overworld_entrance.json',
    'locations/dungeons_entrance.json',
)
CHEST_TABLE = 'scripts/autotracking/auto_checks_table.lua'
INIT_SCRIPT = 'scripts/init.lua'
BRIDGE_SCRIPT = 'scripts/sc64_bridge.lua'
MARKER = '.sc64-bridge-generated'
# Where the bridge serves the block (as PopTracker asks for it: RAM address - 0x80000000), and its size.
VISIBILITY_ADDRESS = 0x00800000
VISIBILITY_SIZE = 0x1000
VISIBILITY_MAGIC = b'SC64'
# A second block: the pack's options (settings, tricks) for the seed, from its spoiler log.
SETTINGS_ADDRESS = 0x00801000
SETTINGS_SIZE = 0x2000
SETTINGS_MAGIC = b'SC6O'

SONGS = {
    'Zeldas Lullaby', 'Eponas Song', 'Sarias Song', 'Suns Song', 'Song of Time', 'Song of Storms',
    'Minuet of Forest', 'Bolero of Fire', 'Serenade of Water', 'Requiem of Spirit',
    'Nocturne of Shadow', 'Prelude of Light',
}
# Bit of each song in the quest items word of the save context (0xA4).
SONG_QUEST_BITS = {
    'Minuet of Forest': 6, 'Bolero of Fire': 7, 'Serenade of Water': 8, 'Requiem of Spirit': 9,
    'Nocturne of Shadow': 10, 'Prelude of Light': 11, 'Zeldas Lullaby': 12, 'Eponas Song': 13,
    'Sarias Song': 14, 'Suns Song': 15, 'Song of Time': 16, 'Song of Storms': 17,
}
# Song checks the randomizer marks only by giving the song there: nothing else in the save says the
# check is done, and the pack looks for the vanilla event flag (event word, bit) instead.
SONG_CHECK_EVENTS = {
    'Song from Royal Familys Tomb': (0x5, 0xA),
    # Ice Cavern Song at Entrance: the ROM gives the song at the entrance, so Sheik never sets the flag
    'Sheik in Ice Cavern': (0x5, 0x2),
}
# The file select icons, by index (Spoiler.HASH_ICONS): the spoiler log names them, the ROM numbers them.
HASH_ICONS = [
    'Deku Stick', 'Deku Nut', 'Bow', 'Slingshot', 'Fairy Ocarina', 'Bombchu', 'Longshot', 'Boomerang',
    'Lens of Truth', 'Beans', 'Megaton Hammer', 'Bottled Fish', 'Bottled Milk', 'Mask of Truth', 'SOLD OUT',
    'Cucco', 'Mushroom', 'Saw', 'Frog', 'Master Sword', 'Mirror Shield', 'Kokiri Tunic', 'Hover Boots',
    'Silver Gauntlets', 'Gold Scale', 'Stone of Agony', 'Skull Token', 'Heart Container', 'Boss Key',
    'Compass', 'Map', 'Big Magic',
]
# What the randomizer counts as junk (ItemPool.remove_junk_items, plus the single rupee).
JUNK = {
    'Arrows (5)', 'Arrows (10)', 'Arrows (30)', 'Bombs (5)', 'Bombs (10)', 'Bombs (20)',
    'Deku Nuts (5)', 'Deku Nuts (10)', 'Deku Seeds (30)', 'Deku Stick (1)', 'Ice Trap', 'Recovery Heart',
    'Rupee (1)', 'Rupees (5)', 'Rupees (20)', 'Rupees (50)', 'Rupees (200)',
}
# Randomizer location name -> name the pack uses, where they differ.
ALIASES = {
    'Graveyard Dampe Race Hookshot Chest': 'Graveyard Hookshot Chest',
}


def poptracker_home():
    if os.name == 'nt':
        return os.path.join(os.path.expanduser('~'), 'Documents', 'PopTracker')
    return os.path.join(os.path.expanduser('~'), 'PopTracker')


def override_dir():
    return os.path.join(poptracker_home(), 'user-override', PACK_UID)


# ------------------------------------------------------------------ spoiler log

def spoiler_path(rom_path):
    """OoT_X_Y.z64 -> OoT_X_Y_Spoiler.json; multiworld ROMs (OoT_X_Y_W2P1.z64, OoT_X_Y_P1.z64) share
    one log (OoT_X_Y_W2_Spoiler.json, OoT_X_Y_Spoiler.json)."""
    base = os.path.splitext(rom_path)[0]
    for candidate in (base, re.sub(r'(_W\d+)P\d+$', r'\1', base), re.sub(r'_P\d+$', '', base)):
        path = candidate + '_Spoiler.json'
        if os.path.isfile(path):
            return path
    return None


def _load_spoiler(path, file_hash, log):
    """The spoiler log at path, or None (and why, in the log) if unreadable or for another seed."""
    try:
        with open(path, encoding='utf-8-sig') as f:
            spoiler = json.load(f)
    except (OSError, ValueError) as e:
        log(f'cannot read {os.path.basename(path)}: {e}')
        return None
    if not isinstance(spoiler, dict) or 'locations' not in spoiler:
        log(f'{os.path.basename(path)} is not a spoiler log')
        return None
    if file_hash is not None:
        icons = [HASH_ICONS[i] if i < len(HASH_ICONS) else '?' for i in file_hash]
        if spoiler.get('file_hash') != icons:
            log(f'{os.path.basename(path)} is for another seed (its file select icons: '
                f'{", ".join(spoiler.get("file_hash") or [])}; this ROM: {", ".join(icons)})')
            return None
    log(f'spoiler log: {os.path.basename(path)}')
    return spoiler


def _item(entry):
    """Item name at a location. In a multiworld it may be for another player: junk is junk for anyone,
    and a song stays worth fetching whoever gets it."""
    return entry.get('item') if isinstance(entry, dict) else entry


def _area_key(name):
    return name.lower().removeprefix('the ').removesuffix(' mq')


# what the fork's settings exclude besides the spoiler's list (Settings.reset_distribution does the same)
DAMPE_CHAIN_LOCATIONS = ['Graveyard Dampe Gravedigging Tour', 'Graveyard Dampe Race Hookshot Chest',
                         'Graveyard Dampe Race Freestanding PoH']


def ice_cavern_locations(spoiler_locations):
    """The shuffled Ice Cavern locations but Sheik's song. Unshuffled ones (skulltulas without tokensanity,
    say) are not in the spoiler: excluding them changes nothing, so they stay visible."""
    return [name for name in spoiler_locations if name.startswith('Ice Cavern ')]


def location_area(name):
    """The area a location is in, from the randomizer's LocationList (as barren regions name them)."""
    try:
        import LocationList
    except ImportError:
        return None
    entry = LocationList.location_table.get(name)
    return entry[5][0] if entry and entry[5] else None


def checks_to_hide(spoiler, player=1, excluded=True, junk=False, barren=False):
    """(hide, keep): location names to hide, and excluded ones kept because they hold a song."""
    locations = spoiler.get('locations', {})
    settings = spoiler.get('settings', {})
    if f'World {player}' in locations:  # multiworld: one entry per world
        locations = locations[f'World {player}']
    if f'World {player}' in settings:
        settings = settings[f'World {player}']
    hide, keep = [], []
    if excluded:
        # the spoiler lists the exclusions chosen by hand; settings of this fork exclude more
        disabled = list(settings.get('disabled_locations') or [])
        if settings.get('exclude_dampe_chain'):
            disabled += DAMPE_CHAIN_LOCATIONS
        if settings.get('ice_cavern_song_at_entrance') and settings.get('shuffle_song_items') in ('vanilla', 'song'):
            disabled = [name for name in disabled if name != 'Sheik in Ice Cavern'] + ice_cavern_locations(locations)
        for name in dict.fromkeys(disabled):
            if _item(locations.get(name)) in SONGS:
                keep.append(name)
            else:
                hide.append(name)
    if junk:
        hide += [name for name, entry in locations.items()
                 if name not in hide and _item(entry) in JUNK]
    if barren:
        regions = spoiler.get(':barren_regions') or []
        if isinstance(regions, dict):  # multiworld: one list per world
            regions = regions.get(f'World {player}') or []
        empty = {_area_key(r) for r in regions}
        for name, entry in locations.items():
            area = location_area(name)
            # songs stay: not needed to win, but warp songs save a lot of walking
            if name not in hide and area and _area_key(area) in empty and _item(entry) not in SONGS:
                hide.append(name)
    return hide, keep


def chest_flag(name):
    """(scene, chest flag) of a vanilla-layout chest, from the randomizer's LocationList, or None."""
    try:
        import LocationList
    except ImportError:
        return None
    entry = LocationList.location_table.get(name)
    if not entry or entry[0] != 'Chest' or ' MQ ' in name or entry[1] is None or entry[2] is None:
        return None
    return entry[1], entry[2] & 0x1F


# ------------------------------------------------------------------ pack

def _pack_dirs():
    here = os.path.dirname(os.path.abspath(__file__))
    dirs = [os.path.join(poptracker_home(), 'packs')]
    exe_dir = os.environ.get('POPTRACKER_DIR')
    if exe_dir:
        dirs.append(os.path.join(exe_dir, 'packs'))
    dirs.append(os.path.join(here, 'packs'))
    return dirs


class Pack:
    """Read access to the OoTR pack, zipped or unpacked."""

    def __init__(self, path):
        self.path = path
        self._zip = zipfile.ZipFile(path) if os.path.isfile(path) else None
        self._prefix = ''
        if self._zip:
            manifests = [n for n in self._zip.namelist() if n.endswith('manifest.json')]
            top = min(manifests, key=len)
            self._prefix = top[:-len('manifest.json')]

    def read(self, name):
        if self._zip:
            try:
                return self._zip.read(self._prefix + name)
            except KeyError:
                return None
        try:
            with open(os.path.join(self.path, name), 'rb') as f:
                return f.read()
        except OSError:
            return None

    def uid(self):
        data = self.read('manifest.json')
        try:
            return json.loads(data.decode('utf-8-sig')).get('package_uid') if data else None
        except ValueError:
            return None


def find_pack():
    for folder in _pack_dirs():
        try:
            names = sorted(os.listdir(folder))
        except OSError:
            continue
        for name in names:
            path = os.path.join(folder, name)
            if not (os.path.isdir(path) or name.lower().endswith('.zip')):
                continue
            try:
                pack = Pack(path)
            except (zipfile.BadZipFile, OSError, ValueError):
                continue
            if pack.uid() == PACK_UID:
                return pack
    return None


def parse_jsonc(text):
    """JSON with // comments and trailing commas, as PopTracker accepts it."""
    out = io.StringIO()
    i, n, in_str = 0, len(text), False
    while i < n:
        c = text[i]
        if in_str:
            out.write(c)
            if c == '\\' and i + 1 < n:
                out.write(text[i + 1])
                i += 1
            elif c == '"':
                in_str = False
        elif c == '"':
            in_str = True
            out.write(c)
        elif text.startswith('//', i):
            while i < n and text[i] != '\n':
                i += 1
            continue
        elif text.startswith('/*', i):
            end = text.find('*/', i + 2)
            i = n if end < 0 else end + 2
            continue
        else:
            out.write(c)
        i += 1
    return json.loads(re.sub(r',(\s*[\]}])', r'\1', out.getvalue()))


CHEST_LINE = re.compile(r"^(\s*,?\s*\{type = )'chest'(, code = '@([^/']+)/([^']+)'\s*, flags = \{)([^}]*)(\}\})")
SCENE_LINE = re.compile(r'^scenes\[(0x[0-9A-Fa-f]+)\]')


def parse_chest_table(text):
    """{(scene, flag): (line index, location, section)} for the chest entries of auto_checks_table.lua."""
    table, scene = {}, None
    for i, line in enumerate(text.split('\n')):
        m = SCENE_LINE.match(line)
        if m:
            scene = int(m.group(1), 16)
            continue
        m = CHEST_LINE.match(line)
        if m and scene is not None:
            for flag in m.group(5).split(','):
                if flag.strip():
                    table[scene, int(flag, 16)] = (i, m.group(3), m.group(4))
    return table


class Locations:
    """One of the pack's location files, with an index of its locations and sections by name.
    Names are compared ignoring case: the pack's chest table does not always match its location files
    ("@DMT Chest/Blast Wall" is "Blast wall"), and PopTracker itself then finds no section."""

    def __init__(self, tree):
        self.tree = tree
        self.locations = {}  # name -> location
        self.sections = {}   # (location name, section name) -> (section, its code "@Location/Section")
        self.by_name = {}    # section name, and "location section" -> (location name, section name)

        def walk(nodes):
            for loc in nodes:
                lname = (loc.get('name') or '').lower()
                self.locations.setdefault(lname, loc)
                for sec in loc.get('sections', []):
                    if 'ref' in sec:  # a link to a section shown elsewhere too
                        continue
                    sname = (sec.get('name') or '').lower()
                    key = (lname, sname)
                    self.sections.setdefault(key, (sec, f'@{loc.get("name")}/{sec.get("name")}'))
                    self.by_name.setdefault(sname, key)
                    self.by_name.setdefault(f'{lname} {sname}', key)
                walk(loc.get('children', []))

        walk(tree)

    def first_section(self, name):
        """Key of the first section of a location: the check itself when the pack names a check as a
        location ("LW Skull Kid" also has "Sell Skull Mask", which is another check)."""
        loc = self.locations.get(name)
        for sec in (loc or {}).get('sections', []):
            if 'ref' not in sec:
                return (name, (sec.get('name') or '').lower())
        return None


def _load_locations(pack, log):
    files = {}
    for name in LOCATION_FILES:
        raw = pack.read(name)
        if raw is None:
            continue
        try:
            files[name] = Locations(parse_jsonc(raw.decode('utf-8-sig')))
        except ValueError as e:
            log(f'cannot parse {name} from the pack: {e}')
    return files


def _section_ids(files):
    """Section code (lower case) -> id, the same for every file and every run with this pack."""
    codes = sorted({code.lower() for locs in files.values() for _, code in locs.sections.values()})
    return {code: i + 1 for i, code in enumerate(codes)}


# ------------------------------------------------------------------ static overrides

def _with_rule(rules, rule):
    """Adds rule to every alternative of a visibility rule list (AND), or makes it the only one."""
    if not rules:
        return [rule]
    if isinstance(rules, str):
        rules = [rules]
    out = []
    for alt in rules:
        if isinstance(alt, list):
            out.append(alt + [rule])
        else:
            out.append(f'{alt},{rule}' if alt else rule)
    return out


def _lua_string(text):
    return '"' + text.replace('\\', '\\\\').replace('"', '\\"') + '"'


LUA_SCRIPT = r'''-- Written by the SC64 PopTracker bridge (sc64_tracker_overrides.py) from the pack; do not edit.
-- Hides the checks the bridge names in the memory block at SC64_ADDR (see visibility_block()).
-- Also switches the map to Link's age when it changes.

SC64_ADDR = 0x%(addr)08X
SC64_LEN = 0x%(size)X

local hidden = {}   -- section id -> {count = checks hidden, full = whole section hidden}
local masks = {}    -- section code (lower case) -> chest flags the auto-tracker counts as opened
local applied = {}  -- section code -> how much AvailableChestCount is lowered (saved with the state)
local rev = 0

local item = ScriptHost:CreateLuaItem()
item.Name = "SC64 bridge"
item.CanProvideCodeFunc = function(self, code) return false end
item.ProvidesCodeFunc = function(self, code) return 0 end
local settings_seed = nil  -- the seed whose options were set (saved with the state)
item.SaveFunc = function(self) return {applied = applied, settings_seed = settings_seed} end
item.LoadFunc = function(self, data)
  applied = {}
  if data and type(data.applied) == "table" then
    for code, n in pairs(data.applied) do applied[code] = n end
  end
  settings_seed = data and data.settings_seed or nil
  sc64_apply()
end

function sc64_shown(id)
  local h = hidden[tonumber(id)]
  return not (h and h.full)
end

function sc64_apply()
  local ok, err = pcall(function()
    Tracker.BulkUpdate = true
    for id, code in pairs(SC64_SECTIONS) do
      local want = hidden[id] and hidden[id].count or 0
      local have = applied[code] or 0
      if want ~= have then
        local section = Tracker:FindObjectForCode(code)
        if section and section.ChestCount then
          local n = section.AvailableChestCount - (want - have)
          if n < 0 then n = 0 elseif n > section.ChestCount then n = section.ChestCount end
          section.AvailableChestCount = n
        end
        if want ~= 0 then applied[code] = want else applied[code] = nil end
      end
    end
  end)
  Tracker.BulkUpdate = false
  if not ok then print("SC64 bridge: " .. tostring(err)) end
  rev = rev + 1
  item:Set("rev", rev)  -- a state change makes PopTracker evaluate the visibility rules again
end

local function u8(segment, offset) return segment:ReadUInt8(SC64_ADDR + offset) end

local function read_block(segment)
  hidden, masks = {}, {}
  if u8(segment, 0) == 0x53 and u8(segment, 1) == 0x43 and u8(segment, 2) == 0x36 and u8(segment, 3) == 0x34 then
    local n = u8(segment, 4) * 256 + u8(segment, 5)
    for i = 0, n - 1 do
      local o = 6 + i * 8
      local id = u8(segment, o) * 256 + u8(segment, o + 1)
      hidden[id] = {count = u8(segment, o + 2), full = u8(segment, o + 3) ~= 0}
      local mask = ((u8(segment, o + 4) * 256 + u8(segment, o + 5)) * 256 + u8(segment, o + 6)) * 256 + u8(segment, o + 7)
      if mask ~= 0 and SC64_SECTIONS[id] then masks[string.lower(SC64_SECTIONS[id])] = mask end
    end
  end
  sc64_apply()
end

if updateCheckFromDataAndFlags then
  local pack_update = updateCheckFromDataAndFlags
  function updateCheckFromDataAndFlags(data, code, flags, allowPartial)
    local mask = masks[string.lower(code)]
    if mask then data = data | mask end
    return pack_update(data, code, flags, allowPartial)
  end
end

ScriptHost:AddMemoryWatch("SC64 bridge: hidden checks", SC64_ADDR, SC64_LEN, read_block)

-- The pack's options (bridge, trials, shuffles, tricks, ...) as the seed's spoiler log has them, in the
-- block at SC64_SETTINGS_ADDR (see settings_block()). Set once per seed: changed by hand later, they stay.
SC64_SETTINGS_ADDR = 0x%(settings_addr)08X
SC64_SETTINGS_LEN = 0x%(settings_size)X

local function read_settings(segment)
  local function b(o) return segment:ReadUInt8(SC64_SETTINGS_ADDR + o) end
  if not (b(0) == 0x53 and b(1) == 0x43 and b(2) == 0x36 and b(3) == 0x4F) then return end
  local seed = ""
  for i = 4, 11 do seed = seed .. string.format("%%02x", b(i)) end
  if seed == settings_seed then return end
  local n, o, set = b(12) * 256 + b(13), 14, 0
  Tracker.BulkUpdate = true
  for _ = 1, n do
    local kind, value, len = b(o), b(o + 1), b(o + 2)
    local code = ""
    for i = 0, len - 1 do code = code .. string.char(b(o + 3 + i)) end
    o = o + 3 + len
    local ok = pcall(function()
      local obj = Tracker:FindObjectForCode(code)
      if not obj then return end
      if kind == 0 then obj.CurrentStage = value
      elseif kind == 1 then obj.AcquiredCount = value
      else obj.Active = value ~= 0 end
      set = set + 1
    end)
    if not ok then print("SC64 bridge: cannot set " .. code) end
  end
  Tracker.BulkUpdate = false
  settings_seed = seed
  rev = rev + 1
  item:Set("rev", rev)
  print("SC64 bridge: set " .. set .. " pack options from the spoiler log")
end
ScriptHost:AddMemoryWatch("SC64 bridge: pack options", SC64_SETTINGS_ADDR, SC64_SETTINGS_LEN, read_settings)

-- Shows the map for Link's age whenever it changes (the pack itself never switches tabs).
-- Save context: linkAge is an s32 at 0x8011A5D4 (0 = adult, 1 = child); "ZELDAZ" at 0x8011A5EC
-- marks a loaded file, so the all-zero memory before that does not count as adult.
local last_age = nil
local function update_age(segment)
  local valid = segment:ReadUInt8(0x8011A5EC) == 0x5A and segment:ReadUInt8(0x8011A5ED) == 0x45
    and segment:ReadUInt8(0x8011A5F1) == 0x5A
  if not valid then return end
  local age = segment:ReadUInt8(0x8011A5D7)
  if age ~= last_age then
    last_age = age
    local tab = age == 0 and "Adult" or "Child"
    local ok, err = pcall(function() Tracker:UiHint("ActivateTab", tab) end)
    print("SC64 bridge: Link is " .. (age == 0 and "adult" or "a child") .. ", showing tab " .. tab
      .. (ok and "" or (" failed: " .. tostring(err))))
  end
end
ScriptHost:AddMemoryWatch("SC64 bridge: Link's age", 0x8011A5D4, 0x1E, update_age)

-- Pack bug: with scrubs unshuffled, auto_events.lua marks "@LW Deku Scrub Near Bridge/Stick Upgrade", but
-- the section is called "Stick upgrade", so buying from that scrub is never marked. Same flag
-- (inf table byte 0x33, bit 2: save context 0xEF8 + 0x33), right name.
local function mark_bridge_scrub(segment)
  local valid = segment:ReadUInt8(0x8011A5EC) == 0x5A and segment:ReadUInt8(0x8011A5ED) == 0x45
    and segment:ReadUInt8(0x8011A5F1) == 0x5A
  if not valid then return end
  local ok, unshuffled = pcall(function() return has("setting_scrub_shuffle_no") end)
  if ok and not unshuffled then return end
  if (segment:ReadUInt8(0x8011B4FB) // 4) %% 2 == 0 then return end
  local location = Tracker:FindObjectForCode("@LW Deku Scrub Near Bridge/Stick upgrade")
  if location and not location.Owner.ModifiedByUser and location.AvailableChestCount > 0 then
    location.AvailableChestCount = 0
    print("SC64 bridge: marked LW Deku Scrub Near Bridge (pack names it differently)")
  end
end
ScriptHost:AddMemoryWatch("SC64 bridge: LW bridge scrub", 0x8011A5D0, 0xF2C, mark_bridge_scrub)

SC64_SECTIONS = {
%(sections)s
}
'''


def static_files(pack, log=print):
    """{path: text} of the overrides that make the pack's checks hideable; they depend on the pack only."""
    files = _load_locations(pack, log)
    init = pack.read(INIT_SCRIPT)
    if not files or init is None:
        return {}
    ids = _section_ids(files)
    out = {}
    names = {}
    for name, locs in files.items():
        for (sec, code) in locs.sections.values():
            rule = f'$sc64_shown|{ids[code.lower()]}'
            sec['visibility_rules'] = _with_rule(sec.get('visibility_rules'), rule)
            names.setdefault(ids[code.lower()], code)
        out[name] = json.dumps(locs.tree, indent=1, ensure_ascii=False)
    out[INIT_SCRIPT] = (init.decode('utf-8-sig').rstrip('\n')
                        + f'\n\n-- added by the SC64 PopTracker bridge\nScriptHost:LoadScript("{BRIDGE_SCRIPT}")\n')
    out[BRIDGE_SCRIPT] = LUA_SCRIPT % {
        'addr': 0x80000000 + VISIBILITY_ADDRESS,
        'size': VISIBILITY_SIZE,
        'settings_addr': 0x80000000 + SETTINGS_ADDRESS,
        'settings_size': SETTINGS_SIZE,
        'sections': '\n'.join(f'  [{i}] = {_lua_string(code)},' for i, code in sorted(names.items())),
    }
    return out


def _generated_files(folder):
    try:
        with open(os.path.join(folder, MARKER)) as f:
            return [line.strip() for line in f if line.strip()]
    except OSError:
        return []


def _read(path):
    try:
        with open(path, encoding='utf-8') as f:
            return f.read()
    except OSError:
        return None


def clear():
    """Removes the files this module wrote (and only those). Returns how many it removed."""
    folder = override_dir()
    removed = 0
    for name in _generated_files(folder):
        try:
            os.remove(os.path.join(folder, name))
            removed += 1
        except OSError:
            pass
    try:
        os.remove(os.path.join(folder, MARKER))
    except OSError:
        pass
    return removed


def install(log=print):
    """Writes the static overrides if they are missing or the pack changed. Returns True if it wrote any,
    in which case PopTracker has to reload the pack (once)."""
    pack = find_pack()
    if pack is None:
        log(f'OoTR PopTracker pack ({PACK_UID}) not found in {os.path.join(poptracker_home(), "packs")}; '
            'cannot hide checks')
        return False
    wanted = static_files(pack, log)
    if not wanted:
        log('the OoTR pack has no location files or init.lua; cannot hide checks')
        return False
    folder = override_dir()
    old = _generated_files(folder)
    if sorted(old) == sorted(wanted) and all(_read(os.path.join(folder, n)) == t for n, t in wanted.items()):
        return False
    for name in old:
        if name not in wanted:
            try:
                os.remove(os.path.join(folder, name))
            except OSError:
                pass
    for name, text in wanted.items():
        path = os.path.join(folder, name)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, 'w', encoding='utf-8') as f:
            f.write(text)
    with open(os.path.join(folder, MARKER), 'w') as f:
        f.write('\n'.join(wanted) + '\n')
    log('updated the PopTracker overrides: reload the pack in PopTracker once')
    return True


# ------------------------------------------------------------------ what to hide

def _candidate_sections(files, table, check):
    """(locations file, section key, chest flag or None) for each pack file that has a section for
    the randomizer location check, in file order."""
    name = ALIASES.get(check, check).lower()
    flag = chest_flag(check)
    key = None
    if flag in table:  # an auto-tracked chest: its section is the one the chest table names
        _, lname, sname = table[flag]
        key = (lname.lower(), sname.lower())
    for locs in files.values():
        k = key if key in locs.sections else None
        if k is None:  # not auto-tracked, or the table names a section the pack no longer has
            k = locs.first_section(name) if name in locs.locations else locs.by_name.get(name)
            flag_here = None
        else:
            flag_here = flag
        if k is not None:
            yield locs, k, flag_here

def empty_block():
    return VISIBILITY_MAGIC + bytes(2)


def hidden_sections(spoiler, pack, player=1, excluded=True, junk=False, barren=False, log=print):
    """{section id: (checks hidden, whole section hidden, chest flag mask)} for a spoiler log."""
    hide, keep = checks_to_hide(spoiler, player, excluded, junk, barren)
    if keep:
        log('excluded but holding a song, so still shown: ' + ', '.join(keep))
    files = _load_locations(pack, log)
    ids = _section_ids(files)
    table = parse_chest_table((pack.read(CHEST_TABLE) or b'').decode('utf-8-sig'))
    counts, masks, sections = {}, {}, {}

    def take(locs, key, flag=None):
        sec, code = locs.sections[key]
        if 'hosted_item' in sec:  # a boss: clearing it marks the dungeon done, keep it
            return False
        sid = ids[code.lower()]
        if sid in sections:  # the same section in another file (map / entrance variants)
            return True
        sections[sid] = sec
        return True

    missing = []
    for check in hide:
        found = None
        for locs, k, flag_here in _candidate_sections(files, table, check):
            if take(locs, k):
                found = (locs.sections[k], flag_here)
                break
        if found is None:
            missing.append(check)
            continue
        (sec, code), flag_here = found
        sid = ids[code.lower()]
        counts[sid] = counts.get(sid, 0) + 1
        if flag_here is not None:
            masks[sid] = masks.get(sid, 0) | (1 << flag_here[1])

    result = {}
    for sid, n in counts.items():
        total = sections[sid].get('item_count', 1)
        result[sid] = (min(n, total), n >= total, masks.get(sid, 0))
    what = ', '.join(w for w, on in (('excluded', excluded), ('junk', junk), ('in barren regions', barren)) if on)
    log(f'hiding {sum(counts.values())} checks in the tracker ({what})'
        + (f'; still shown (a boss, or not in the pack): {", ".join(missing)}' if missing else ''))
    return result


def section_items(spoiler, pack, player=1, log=print):
    """{"location/section" (pack names, lower case): [[check, item], ...]}: what the spoiler log puts
    at the checks of each pack section, for showing it on the live map. In a multiworld, an item for
    another player is "item (Pn)"."""
    locations = spoiler.get('locations', {})
    if f'World {player}' in locations:
        locations = locations[f'World {player}']
    files = _load_locations(pack, log)
    table = parse_chest_table((pack.read(CHEST_TABLE) or b'').decode('utf-8-sig'))
    out = {}
    section_of = {}
    unplaced = []
    for check, entry in locations.items():
        item = _item(entry)
        if not isinstance(item, str):
            continue
        if isinstance(entry, dict) and entry.get('player') not in (None, player):
            item = f'{item} (P{entry["player"]})'
        for locs, k, _ in _candidate_sections(files, table, check):
            _, code = locs.sections[k]
            section_of[check] = code[1:].lower()
            out.setdefault(section_of[check], []).append([check, item])
            break
        else:
            unplaced.append((check, item))
    # the pack has no checks for boss heart containers: show them with the boss
    # ("Deku Tree Queen Gohma Heart" with "Queen Gohma")
    for check, item in unplaced:
        boss = next((other for other in section_of if other != check and other in check), None)
        if boss is not None and check.endswith(' Heart'):
            out[section_of[boss]].append([check, item])
    return out


def song_check_events(spoiler, player=1):
    """[(event word, bit, quest bit)]: set the event flag once the save has the song at that check."""
    locations = spoiler.get('locations', {})
    if f'World {player}' in locations:
        locations = locations[f'World {player}']
    out = []
    for name, (word, bit) in SONG_CHECK_EVENTS.items():
        entry = locations.get(name)
        if isinstance(entry, dict) and entry.get('player') not in (None, player):
            continue  # a song for another player: this save never gets it
        quest = SONG_QUEST_BITS.get(_item(entry))
        if quest is not None:
            out.append((word, bit, quest))
    return out


def load_spoiler_for(rom_path, spoiler_file=None, file_hash=None, log=print):
    """The spoiler log chosen by hand, else the one next to the ROM; None if there is none for this seed."""
    spoiler = _load_spoiler(spoiler_file, file_hash, log) if spoiler_file else None
    if spoiler is None:
        auto = spoiler_path(rom_path)
        if auto:
            spoiler = _load_spoiler(auto, file_hash, log)
    return spoiler


def visibility_block(rom_path, player=1, excluded=True, junk=False, log=print, spoiler_file=None, file_hash=None,
                     barren=False):
    """The memory block for the Lua script: which sections to hide for the seed of rom_path.
    spoiler_file: a spoiler log chosen by hand (else the one next to the ROM); file_hash: the 5 file
    select icons of the seed (payload_identity), to refuse a spoiler log of another seed."""
    if not (excluded or junk or barren):
        return empty_block()
    spoiler = None
    if spoiler_file:
        spoiler = _load_spoiler(spoiler_file, file_hash, log)
        if spoiler is None:
            log('using the spoiler log next to the ROM instead, if there is one')
    if spoiler is None:
        auto = spoiler_path(rom_path)
        if auto:
            spoiler = _load_spoiler(auto, file_hash, log)
        else:
            log('no spoiler log next to the ROM (choose one in the window): the tracker shows all checks')
    if spoiler is None:
        return empty_block()
    pack = find_pack()
    if pack is None:
        return empty_block()
    sections = hidden_sections(spoiler, pack, player, excluded, junk, barren, log)
    entries = sorted(sections.items())
    room = (VISIBILITY_SIZE - 6) // 8
    if len(entries) > room:
        log(f'too many sections to hide ({len(entries)}); hiding the first {room}')
        entries = entries[:room]
    out = bytearray(VISIBILITY_MAGIC + struct.pack('>H', len(entries)))
    for sid, (count, full, mask) in entries:
        out += struct.pack('>HBBI', sid, min(count, 255), int(full), mask)
    return bytes(out)


# ------------------------------------------------------------------ pack options

def _on(value):
    return value not in (None, False, 'off', 'vanilla', [], '')


def _stage(value, stages):
    return stages.index(value) if value in stages else None


def _keys_out_of_dungeon(value):
    """The pack's "Shuffle ... Keys": keys anywhere, not just in their dungeon; None: the pack has no stage
    for it (keys removed, say)."""
    if value in ('vanilla', 'dungeon'):
        return 0
    if value in ('keysanity', 'any_dungeon', 'overworld', 'regional'):
        return 1
    return None


def pack_options(settings, trick_codes=()):
    """[(code, kind, value)]: the pack's options for the spoiler's settings. kind 0: progressive (stage),
    1: consumable (count), 2: toggle. Settings the spoiler leaves out, or the pack cannot show, are left
    as they are."""
    out = []

    def add(code, kind, value):
        if value is not None:
            out.append((code, kind, int(value)))

    g = settings.get
    forest = g('open_forest')
    add('setting_forest', 0, 2 if forest is True else 0 if forest is False else _stage(forest, ['closed', 'closed_deku', 'open']))
    add('setting_kak', 0, _stage(g('open_kakariko'), ['open', 'zelda', 'closed']))
    door = g('open_door_of_time')
    if door is not None:
        add('setting_door', 0, 0 if door in (False, 'closed') else 1)
    add('setting_fountain', 0, _stage(g('zora_fountain'), ['closed', 'adult', 'open']))
    add('setting_gerudo', 0, _stage(g('gerudo_fortress'), ['normal', 'fast', 'open']))
    bridge = g('bridge')
    add('setting_bridge', 0, _stage(bridge, ['open', 'vanilla', 'stones', 'medallions', 'dungeons', 'tokens']))
    amount = {'stones': 'bridge_stones', 'medallions': 'bridge_medallions', 'dungeons': 'bridge_rewards',
              'tokens': 'bridge_tokens'}.get(bridge)
    if amount and isinstance(g(amount), int):
        add('setting_bridge_amount', 1, g(amount))
    if isinstance(g('big_poe_count'), int):
        add('setting_poes_amount', 1, g('big_poe_count'))
    if isinstance(g('trials'), int) and not g('trials_random'):
        add('setting_trials', 1, g('trials'))
    add('setting_age', 0, _stage(g('starting_age'), ['child', 'adult']))
    add('setting_entrance_interiors', 0, _stage(g('shuffle_interior_entrances'), ['off', 'simple', 'all']))
    for code, key in (('setting_entrance_grottos', 'shuffle_grotto_entrances'),
                      ('setting_entrance_dungeons', 'shuffle_dungeon_entrances'),
                      ('setting_entrance_overworld', 'shuffle_overworld_entrances'),
                      ('setting_entrance_gv_river', 'shuffle_gerudo_valley_river_exit'),
                      ('setting_entrance_owl', 'owl_drops'),
                      ('setting_entrance_warpsong', 'warp_songs'),
                      ('setting_shopsanity', 'shopsanity'),
                      ('setting_scrub_shuffle', 'shuffle_scrubs'),
                      ('setting_cowsanity', 'shuffle_cows'),
                      ('setting_shuffle_sword1', 'shuffle_kokiri_sword'),
                      ('setting_shuffle_ocarinas', 'shuffle_ocarinas'),
                      ('setting_shuffle_card', 'shuffle_gerudo_card'),
                      ('setting_shuffle_beans', 'shuffle_beans'),
                      ('setting_shuffle_merchants', 'shuffle_expensive_merchants'),
                      ('setting_shuffle_frogs', 'shuffle_frog_song_rupees'),
                      ('setting_zelda', 'skip_child_zelda'),
                      ('setting_masks', 'complete_mask_quest'),
                      ('setting_plant_beans', 'plant_beans'),
                      ('setting_blue_fire_arrows', 'blue_fire_arrows'),
                      ('setting_skulltulas_sun', 'logic_no_night_tokens_without_suns_song')):
        if key in settings:
            add(code, 0, int(_on(g(key))))
    if 'mix_entrance_pools' in settings:
        add('setting_entrance_mixed', 0, 0 if not g('mix_entrance_pools') else None)
    chus = g('free_bombchu_drops', g('bombchus_in_logic'))
    if chus is not None:
        add('setting_logic_chus', 0, int(bool(chus)))
    # the Tokensanity item has no code of its own: its first stage's code finds it
    add('setting_tokens_off', 0, _stage(g('tokensanity'), ['off', 'dungeons', 'overworld', 'all']))
    if 'shuffle_child_trade' in settings or 'shuffle_weird_egg' in settings:
        egg = g('shuffle_weird_egg')
        if egg is None:
            egg = 'Weird Egg' in (g('shuffle_child_trade') or [])
        add('setting_shuffle_egg', 0, int(bool(egg)))
    add('setting_shuffle_smallkeys', 0, _keys_out_of_dungeon(g('shuffle_smallkeys')))
    add('setting_shuffle_hideoutkeys', 0, _keys_out_of_dungeon(g('shuffle_hideoutkeys')))
    add('setting_shuffle_bosskeys', 0, _keys_out_of_dungeon(g('shuffle_bosskeys')))
    add('setting_shuffle_ganon_bosskey', 0, _keys_out_of_dungeon(g('shuffle_ganon_bosskey')))
    add('setting_damage', 0, _stage(g('damage_multiplier'), ['half', 'normal', 'double', 'quadruple', 'ohko']))
    if 'allowed_tricks' in settings:
        allowed = set(g('allowed_tricks') or [])
        for code in trick_codes:
            add(code, 2, int(code in allowed))
    return out


def pack_trick_codes(pack):
    """The codes of the pack's trick toggles (items/tricks.json), which are the randomizer's trick names."""
    try:
        items = parse_jsonc((pack.read('items/tricks.json') or b'[]').decode('utf-8-sig'))
    except ValueError:
        return []
    return [c for c in ((it.get('codes') or '').split(',')[0].strip() for it in items) if c.startswith('logic_')]


def settings_block(spoiler, player=1, log=print):
    """The memory block with the pack's options for the seed of the spoiler log (empty without one)."""
    if not spoiler:
        return b''
    settings = spoiler.get('settings', {})
    if f'World {player}' in settings:
        settings = settings[f'World {player}']
    pack = find_pack()
    options = pack_options(settings, pack_trick_codes(pack) if pack else ())
    import hashlib
    seed = hashlib.sha1(f'{spoiler.get(":seed")}|{spoiler.get(":settings_string")}|{player}'.encode()).digest()[:8]
    out = bytearray(SETTINGS_MAGIC + seed + struct.pack('>H', 0))
    count = 0
    for code, kind, value in options:
        raw = code.encode('ascii')
        if len(out) + 3 + len(raw) > SETTINGS_SIZE:
            log('too many pack options for the block; the rest stay as they are')
            break
        out += bytes([kind, max(0, min(value, 255)), len(raw)]) + raw
        count += 1
    out[12:14] = struct.pack('>H', count)
    return bytes(out)


if __name__ == '__main__':
    import sys
    args = [a for a in sys.argv[1:] if not a.startswith('--')]
    if '--clear' in sys.argv:
        print(f'removed {clear()} files')
    elif '--install' in sys.argv:
        install()
    elif len(args) in (1, 2):
        block = visibility_block(args[0], junk='--junk' in sys.argv, barren='--barren' in sys.argv,
                                 spoiler_file=args[1] if len(args) == 2 else None)
        print(f'{len(block)} bytes')
    else:
        sys.exit(f'usage: {sys.argv[0]} --install | --clear | ROM.z64 [SPOILER.json] [--junk] [--barren]')
