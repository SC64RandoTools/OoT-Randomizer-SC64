"""Hides the checks a seed excludes ("disabled_locations") in the PopTracker OoTR pack.

The ROM does not know which locations were excluded, but the spoiler log next to it does. From it this
module writes copies of the pack's location files, with those checks made invisible, into PopTracker's
user-override folder. PopTracker reads overrides when it loads the pack, so reload the pack afterwards.
The copies are made from the pack itself every time, so a pack update cannot leave stale data behind.

Excluded locations that still hold a song (songs are shuffled among song locations only) stay visible.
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
MARKER = '.sc64-bridge-generated'
# An item code no pack defines: a rule asking for it is never met, so the section is never shown.
HIDDEN_RULE = 'sc64_bridge_excluded'

SONGS = {
    'Zeldas Lullaby', 'Eponas Song', 'Sarias Song', 'Suns Song', 'Song of Time', 'Song of Storms',
    'Minuet of Forest', 'Bolero of Fire', 'Serenade of Water', 'Requiem of Spirit',
    'Nocturne of Shadow', 'Prelude of Light',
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
    """OoT_X_Y.z64 -> OoT_X_Y_Spoiler.json; multiworld ROMs (OoT_X_Y_P2.z64) share one log."""
    base = os.path.splitext(rom_path)[0]
    for candidate in (base, re.sub(r'_P\d+$', '', base)):
        path = candidate + '_Spoiler.json'
        if os.path.isfile(path):
            return path
    return None


def excluded_checks(spoiler, player=1):
    """(hide, keep): excluded location names to hide, and those kept because they hold a song."""
    disabled = spoiler.get('settings', {}).get('disabled_locations') or []
    locations = spoiler.get('locations', {})
    if f'World {player}' in locations:
        locations = locations[f'World {player}']
    hide, keep = [], []
    for name in disabled:
        item = locations.get(name)
        if isinstance(item, dict):
            item = item.get('item')
        (keep if item in SONGS else hide).append(name)
    return hide, keep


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


def _hide(node):
    node['visibility_rules'] = [HIDDEN_RULE]
    node.pop('force_invisibility_rules', None)


def hide_in(tree, names):
    """Makes every location or section called one of names invisible. Returns the names it found."""
    found = set()

    def walk(nodes):
        for loc in nodes:
            if loc.get('name') in names:
                found.add(loc['name'])
                _hide(loc)
                for section in loc.get('sections', []):
                    _hide(section)
            for section in loc.get('sections', []):
                if section.get('name') in names:
                    found.add(section['name'])
                    _hide(section)
            walk(loc.get('children', []))

    walk(tree)
    return found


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


def apply(rom_path, player=1, log=print):
    """Writes the overrides for the seed of rom_path, or clears them if it excludes nothing.
    Returns True if the overrides changed, so PopTracker has to reload the pack."""
    folder = override_dir()
    before = {name: _read(os.path.join(folder, name)) for name in _generated_files(folder)}

    spoiler_file = spoiler_path(rom_path)
    if not spoiler_file:
        clear()
        log('no spoiler log next to the ROM: the tracker shows all checks')
        return bool(before)
    try:
        with open(spoiler_file, encoding='utf-8-sig') as f:
            hide, keep = excluded_checks(json.load(f), player)
    except (OSError, ValueError) as e:
        clear()
        log(f'cannot read {os.path.basename(spoiler_file)}: {e}')
        return bool(before)
    if keep:
        log('excluded but holding a song, so still shown: ' + ', '.join(keep))
    if not hide:
        clear()
        return bool(before)

    pack = find_pack()
    if pack is None:
        log(f'OoTR PopTracker pack ({PACK_UID}) not found in {os.path.join(poptracker_home(), "packs")}; '
            'cannot hide excluded checks')
        return False

    names = {ALIASES.get(n, n) for n in hide}
    written, found = {}, set()
    for name in LOCATION_FILES:
        raw = pack.read(name)
        if raw is None:
            continue
        try:
            tree = parse_jsonc(raw.decode('utf-8-sig'))
        except ValueError as e:
            log(f'cannot parse {name} from the pack: {e}')
            continue
        hit = hide_in(tree, names)
        if hit:
            found |= hit
            written[name] = json.dumps(tree, indent=1, ensure_ascii=False)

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

    missing = sorted(n for n in names if n not in found)
    log(f'hiding {len(found)} excluded checks in the tracker'
        + (f' (not in the pack: {", ".join(missing)})' if missing else ''))
    changed = before != {name: text for name, text in written.items()}
    if changed:
        log('reload the pack in PopTracker so it picks this up')
    return changed


def _read(path):
    try:
        with open(path, encoding='utf-8') as f:
            return f.read()
    except OSError:
        return None


if __name__ == '__main__':
    import sys
    if len(sys.argv) < 2:
        sys.exit(f'usage: {sys.argv[0]} ROM.z64 | --clear')
    if sys.argv[1] == '--clear':
        print(f'removed {clear()} files')
    else:
        apply(sys.argv[1])
