"""Hides uninteresting checks in the PopTracker OoTR pack, using the seed's spoiler log.

Two kinds of checks can be hidden:
  - excluded ones ("disabled_locations"), unless they still hold a song (songs are shuffled among song
    locations only, so an excluded song location can hold one);
  - junk ones: those holding what the randomizer itself counts as junk (rupees, ammo, recovery hearts,
    ice traps). This uses the spoiler, so what is left in the tracker gives the seed away.

The ROM knows neither, but the spoiler log next to it does. From it this module writes copies of the
pack's location files (and of its auto-tracking chest table), with those checks taken out, into
PopTracker's user-override folder. PopTracker reads overrides when it loads the pack, so reload the pack
afterwards. The copies are made from the pack itself every time, so a pack update leaves nothing stale.

The pack groups some checks into one section ("KF Midos Chests": 4 chests). If only some of a group are
hidden, the section's count goes down instead, and the chest table stops counting the hidden chests'
flags, so the group still clears when the other chests are opened.
"""
import io
import json
import os
import re
import zipfile

PACK_UID = 'ootrando_overworldmap_hamsda_coavins'
LOCATION_FILES = (
    'locations/overworld.json',
    'locations/dungeons.json',
    'locations/overworld_entrance.json',
    'locations/dungeons_entrance.json',
)
CHEST_TABLE = 'scripts/autotracking/auto_checks_table.lua'
MARKER = '.sc64-bridge-generated'
# An item code no pack defines: a rule asking for it is never met, so the section is never shown.
HIDDEN_RULE = 'sc64_bridge_excluded'

SONGS = {
    'Zeldas Lullaby', 'Eponas Song', 'Sarias Song', 'Suns Song', 'Song of Time', 'Song of Storms',
    'Minuet of Forest', 'Bolero of Fire', 'Serenade of Water', 'Requiem of Spirit',
    'Nocturne of Shadow', 'Prelude of Light',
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


def checks_to_hide(spoiler, player=1, excluded=True, junk=False):
    """(hide, keep): location names to hide, and excluded ones kept because they hold a song."""
    locations = spoiler.get('locations', {})
    settings = spoiler.get('settings', {})
    if f'World {player}' in locations:  # multiworld: one entry per world
        locations = locations[f'World {player}']
    if f'World {player}' in settings:
        settings = settings[f'World {player}']
    hide, keep = [], []
    if excluded:
        for name in settings.get('disabled_locations') or []:
            if _item(locations.get(name)) in SONGS:
                keep.append(name)
            else:
                hide.append(name)
    if junk:
        hide += [name for name, entry in locations.items()
                 if name not in hide and _item(entry) in JUNK]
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


def _hide(node):
    node['visibility_rules'] = [HIDDEN_RULE]
    node.pop('force_invisibility_rules', None)


class Locations:
    """One of the pack's location files, with an index of its locations and sections by name.
    Names are compared ignoring case, as PopTracker does ("@DMT Chest/Blast Wall" is "Blast wall")."""

    def __init__(self, tree):
        self.tree = tree
        self.locations = {}  # name -> location
        self.sections = {}   # (location name, section name) -> section
        self.by_name = {}    # section name, and "location section" -> (location name, section name)
        self.changed = False

        def walk(nodes):
            for loc in nodes:
                lname = (loc.get('name') or '').lower()
                self.locations.setdefault(lname, loc)
                for sec in loc.get('sections', []):
                    sname = (sec.get('name') or '').lower()
                    key = (lname, sname)
                    self.sections.setdefault(key, sec)
                    self.by_name.setdefault(sname, key)
                    self.by_name.setdefault(f'{lname} {sname}', key)
                walk(loc.get('children', []))

        walk(tree)

    def take_one(self, key):
        """Takes one check out of a section: hides it, or lowers its count if it holds more."""
        sec = self.sections[key]
        if 'hosted_item' in sec:  # a boss: clearing it marks the dungeon done, keep it
            return False
        count = sec.get('item_count', 1)
        if count > 1:
            sec['item_count'] = count - 1
        else:
            _hide(sec)
        self.changed = True
        return True

    def take_location(self, name):
        """Takes out a check the pack names as a location: its first section is the check itself
        ("LW Skull Kid" also has "Sell Skull Mask", which is another check)."""
        loc = self.locations[name.lower()]
        sections = loc.get('sections', [])
        if not sections:
            return False
        if not self.take_one((name.lower(), (sections[0].get('name') or '').lower())):
            return False
        if len(sections) == 1 and sections[0].get('visibility_rules') == [HIDDEN_RULE]:
            _hide(loc)
        return True


# ------------------------------------------------------------------ override files

def _generated_files(folder):
    try:
        with open(os.path.join(folder, MARKER)) as f:
            return [line.strip() for line in f if line.strip()]
    except OSError:
        return []


def clear():
    """Removes the files this module wrote earlier (and only those). Returns how many it removed."""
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


def apply(rom_path, player=1, excluded=True, junk=False, log=print, spoiler_file=None, file_hash=None):
    """Writes the overrides for the seed of rom_path, or clears them if nothing is to be hidden.
    spoiler_file: a spoiler log chosen by hand (else the one next to the ROM); file_hash: the 5 file
    select icons of the seed (payload_identity), to refuse a spoiler log of another seed.
    Returns True if the overrides changed, so PopTracker has to reload the pack."""
    folder = override_dir()
    before = {name: _read(os.path.join(folder, name)) for name in _generated_files(folder)}

    def done(written):
        changed = before != written
        if changed:
            log('reload the pack in PopTracker so it picks this up')
        return changed

    if not (excluded or junk):
        clear()
        return done({})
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
        clear()
        return done({})
    hide, keep = checks_to_hide(spoiler, player, excluded, junk)
    if keep:
        log('excluded but holding a song, so still shown: ' + ', '.join(keep))
    if not hide:
        clear()
        return done({})

    pack = find_pack()
    if pack is None:
        log(f'OoTR PopTracker pack ({PACK_UID}) not found in {os.path.join(poptracker_home(), "packs")}; '
            'cannot hide checks')
        return False

    files = {}
    for name in LOCATION_FILES:
        raw = pack.read(name)
        if raw is None:
            continue
        try:
            files[name] = Locations(parse_jsonc(raw.decode('utf-8-sig')))
        except ValueError as e:
            log(f'cannot parse {name} from the pack: {e}')
    table_text = (pack.read(CHEST_TABLE) or b'').decode('utf-8-sig')
    table = parse_chest_table(table_text)
    table_lines = table_text.split('\n')
    dropped = {}  # table line -> flags taken out of it

    hidden, missing = 0, []
    for check in hide:
        name = ALIASES.get(check, check).lower()
        hit = False
        flag = chest_flag(check)
        if flag in table:
            # an auto-tracked chest: its section is the one the chest table names
            line, lname, sname = table[flag]
            key = (lname.lower(), sname.lower())
            for locs in files.values():
                if key in locs.sections:
                    hit = locs.take_one(key) or hit
            if hit:
                dropped.setdefault(line, set()).add(flag[1])
        if not hit:  # not auto-tracked, or the table names a section the pack no longer has
            for locs in files.values():
                if name in locs.locations:
                    hit = locs.take_location(name) or hit
                elif name in locs.by_name:
                    hit = locs.take_one(locs.by_name[name]) or hit
        if hit:
            hidden += 1
        else:
            missing.append(check)

    written = {name: json.dumps(locs.tree, indent=1, ensure_ascii=False)
               for name, locs in files.items() if locs.changed}
    for line, flags in dropped.items():
        m = CHEST_LINE.match(table_lines[line])
        rest = [f for f in m.group(5).split(',') if f.strip() and int(f, 16) not in flags]
        if rest:
            table_lines[line] = CHEST_LINE.sub(lambda m: m.group(1) + "'chest'" + m.group(2) + ', '.join(
                x.strip() for x in rest) + m.group(6), table_lines[line])
        else:  # every chest of the section is hidden: stop tracking it at all
            table_lines[line] = CHEST_LINE.sub(lambda m: m.group(1) + "'hidden_chest'" + m.group(2)
                                               + m.group(5) + m.group(6), table_lines[line])
    if dropped:
        written[CHEST_TABLE] = '\n'.join(table_lines)

    clear()
    os.makedirs(folder, exist_ok=True)
    for name, text in written.items():
        path = os.path.join(folder, name)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, 'w', encoding='utf-8') as f:
            f.write(text)
    if written:
        with open(os.path.join(folder, MARKER), 'w') as f:
            f.write('\n'.join(written) + '\n')

    what = ' and '.join(w for w, on in (('excluded', excluded), ('junk', junk)) if on)
    log(f'hiding {hidden} {what} checks in the tracker'
        + (f'; still shown (a boss, or not in the pack): {", ".join(missing)}' if missing else ''))
    return done(written)


def _read(path):
    try:
        with open(path, encoding='utf-8') as f:
            return f.read()
    except OSError:
        return None


if __name__ == '__main__':
    import sys
    args = [a for a in sys.argv[1:] if not a.startswith('--')]
    if '--clear' in sys.argv:
        print(f'removed {clear()} files')
    elif len(args) in (1, 2):
        apply(args[0], junk='--junk' in sys.argv, spoiler_file=args[1] if len(args) == 2 else None)
    else:
        sys.exit(f'usage: {sys.argv[0]} ROM.z64 [SPOILER.json] [--junk] | --clear')
