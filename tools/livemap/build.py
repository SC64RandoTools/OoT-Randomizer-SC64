#!/usr/bin/env python3
"""Puts the live map together in a folder to copy to the web server.

    python3 tools/livemap/build.py OUT_DIR [--pack PACK.zip] [--override DIR] [--variant standard]

The pack (default: ~/PopTracker/packs/ootrando_overworldmap_hamsda_coavins.zip) is not part of this
repository: its scripts, item/location data and map pictures are copied out of the zip, with the
files from PopTracker's user-override folder for the pack (the SC64 bridge writes some there) on top.
The pack's pictures belong to its authors, so keep the site behind a password (see README.md).

OUT_DIR gets: the page, the pack bundle, push.php, an empty data/ folder and, the first time,
config.php with a new random key for the bridge (printed at the end).
"""
import argparse
import json
import os
import secrets
import shutil
import sys
import zipfile

HERE = os.path.dirname(os.path.abspath(__file__))
PACK_UID = 'ootrando_overworldmap_hamsda_coavins'
DEFAULT_PACK = os.path.expanduser(f'~/PopTracker/packs/{PACK_UID}.zip')
DEFAULT_OVERRIDE = os.path.expanduser(f'~/PopTracker/user-override/{PACK_UID}')
TEXT_DIRS = ('scripts/', 'items/', 'locations/', 'maps/')
PAGE_FILES = ('index.html', 'livemap.js', 'poptracker_shim.lua', 'push.php')
VENDOR_FILES = ('wasmoon.js', 'glue.wasm', 'LICENSE-wasmoon')


def strip_json_comments(text):
    """The pack's maps.json may have // comments; only maps.json is parsed here."""
    out, i, in_str = [], 0, False
    while i < len(text):
        c = text[i]
        if in_str:
            out.append(c)
            if c == '\\':
                out.append(text[i + 1])
                i += 1
            elif c == '"':
                in_str = False
        elif c == '"':
            in_str = True
            out.append(c)
        elif text.startswith('//', i):
            while i < len(text) and text[i] != '\n':
                i += 1
            continue
        else:
            out.append(c)
        i += 1
    return ''.join(out)


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('out')
    ap.add_argument('--pack', default=DEFAULT_PACK)
    ap.add_argument('--override', default=DEFAULT_OVERRIDE)
    ap.add_argument('--variant', default='standard')
    args = ap.parse_args()

    files = {}
    with zipfile.ZipFile(args.pack) as z:
        names = z.namelist()
        # packs are zipped either flat or inside one top folder
        prefix = ''
        if 'manifest.json' not in names:
            tops = {n.split('/', 1)[0] + '/' for n in names if '/' in n}
            prefix = next((t for t in tops if t + 'manifest.json' in names), '')
        for name in names:
            rel = name[len(prefix):]
            if rel.startswith(TEXT_DIRS) and rel.endswith(('.lua', '.json')):
                files[rel] = z.read(name).decode('utf-8-sig', errors='replace')
        if os.path.isdir(args.override):
            for root, _, fnames in os.walk(args.override):
                for fname in fnames:
                    path = os.path.join(root, fname)
                    rel = os.path.relpath(path, args.override).replace(os.sep, '/')
                    if rel.startswith(TEXT_DIRS) and rel.endswith(('.lua', '.json')):
                        with open(path, encoding='utf-8-sig', errors='replace') as f:
                            files[rel] = f.read()
        maps_file = 'maps/maps_entrance.json' if 'entrance' in args.variant else 'maps/maps.json'
        images = {m['img'] for m in json.loads(strip_json_comments(files[maps_file])) if m.get('img')}

        os.makedirs(os.path.join(args.out, 'pack'), exist_ok=True)
        with open(os.path.join(args.out, 'pack', 'bundle.json'), 'w', encoding='utf-8') as f:
            json.dump({'variant': args.variant, 'files': files}, f, ensure_ascii=False, separators=(',', ':'))
        for img in sorted(images):
            target = os.path.join(args.out, 'pack', img)
            os.makedirs(os.path.dirname(target), exist_ok=True)
            override_img = os.path.join(args.override, img)
            if os.path.isfile(override_img):
                shutil.copyfile(override_img, target)
            else:
                with open(target, 'wb') as f:
                    f.write(z.read(prefix + img))

    for name in PAGE_FILES:
        shutil.copyfile(os.path.join(HERE, name), os.path.join(args.out, name))
    os.makedirs(os.path.join(args.out, 'vendor'), exist_ok=True)
    for name in VENDOR_FILES:
        shutil.copyfile(os.path.join(HERE, 'vendor', name), os.path.join(args.out, 'vendor', name))
    os.makedirs(os.path.join(args.out, 'data'), exist_ok=True)

    config = os.path.join(args.out, 'config.php')
    if os.path.exists(config):
        print(f'{config} exists, the key stays the same')
    else:
        key = secrets.token_urlsafe(24)
        with open(config, 'w') as f:
            f.write(f"<?php\n// Key the SC64 bridge sends to push.php. Keep it secret.\nreturn ['key' => '{key}'];\n")
        os.chmod(config, 0o640)
        print(f'new key for the bridge: {key}')
    print(f'{len(files)} pack files, {len(images)} map pictures -> {args.out}')


if __name__ == '__main__':
    sys.exit(main())
