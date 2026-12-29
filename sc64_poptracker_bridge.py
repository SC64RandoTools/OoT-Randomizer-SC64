#!/usr/bin/env python3
"""Auto-tracking for the randomizer on a real N64 with a SummerCart64, through PopTracker (command line).

    python3 sc64_poptracker_bridge.py [-v] [--livemap URL KEY] <randomized ROM> [serial port]

Without a port, the first SummerCart64 found is used. -v also logs every save transfer.
--livemap also uploads the tracker data to a live map server (tools/livemap/README.md).
For a window instead, run sc64_bridge_gui.py. See sc64_bridge_core.py for how it works.
Close SC64Manager / sc64deployer first: only one program can use the serial port.
"""
import sys
import time

import sc64_bridge_core as core
import sc64_livemap_upload


def main():
    sys.stdout.reconfigure(line_buffering=True)
    args = sys.argv[1:]
    extensions = []
    if '--livemap' in args:
        i = args.index('--livemap')
        if len(args) < i + 3:
            sys.exit('--livemap needs the address and the key')
        extensions.append(sc64_livemap_upload.LiveMapUploader(args[i + 1], args[i + 2]))
        del args[i:i + 3]
    verbose = any(a in ('-v', '--verbose') for a in args)
    args = [a for a in args if a not in ('-v', '--verbose')]
    if not args:
        sys.exit(__doc__)
    rom_path = args[0]
    if len(args) > 1:
        port = args[1]
    else:
        sc64s = [p for p in core.list_ports() if p[2]]
        if not sc64s:
            sys.exit('no SummerCart64 found; plug it in or give the serial port')
        port = sc64s[0][0]

    def on_log(text, is_verbose):
        if verbose or not is_verbose:
            print(f'[{time.strftime("%H:%M:%S")}] {text}')

    bridge = core.Bridge(rom_path, port, on_log=on_log, extensions=extensions)
    bridge.start()
    try:
        while bridge.running():
            time.sleep(0.2)
    except KeyboardInterrupt:
        bridge.stop()


if __name__ == '__main__':
    main()
