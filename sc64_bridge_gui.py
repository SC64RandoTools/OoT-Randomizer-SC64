#!/usr/bin/env python3
"""Window for the SummerCart64 <-> PopTracker auto-tracking bridge.

Pick the randomized ROM that is on the SD card, pick the SC64's serial port, press Start, and enable
the "Lua" auto-tracker in PopTracker. See sc64_bridge_core.py for how it works.
Close SC64Manager / sc64deployer while it runs: only one program can use the serial port.
"""
import json
import os
import queue
import sys
import time
import tkinter as tk
from tkinter import filedialog, messagebox, ttk
from tkinter.scrolledtext import ScrolledText

import sc64_bridge_core as core
import sc64_livemap_upload

APP_NAME = 'SC64 PopTracker Bridge'

STATUS_ROWS = (
    ('sc64', 'SummerCart64'),
    ('rom', 'Randomizer ROM'),
    ('game', 'Game'),
    ('poptracker', 'PopTracker'),
)
STATUS_TEXT = {
    'disconnected': ('not connected', '#888888'),
    'connected': ('connected', '#3cb043'),
    'error': ('error', '#d33c3c'),
    'waiting': ('waiting', '#e0a020'),
    'off': ('off', '#888888'),
    'wrong file': ('connected, but the ROM file is for another seed', '#d33c3c'),
    'none': ('-', '#888888'),
    'file select': ('file select', '#e0a020'),
    'in game': ('in game, tracking', '#3cb043'),
}


def settings_path():
    if os.name == 'nt':
        base = os.environ.get('APPDATA', os.path.expanduser('~'))
    else:
        base = os.environ.get('XDG_CONFIG_HOME', os.path.expanduser('~/.config'))
    return os.path.join(base, 'sc64-poptracker-bridge', 'settings.json')


def load_settings():
    try:
        with open(settings_path()) as f:
            return json.load(f)
    except (OSError, ValueError):
        return {}


def save_settings(data):
    path = settings_path()
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + '.tmp'
    with open(tmp, 'w') as f:
        json.dump(data, f, indent=2)
    os.replace(tmp, path)


class App:
    def __init__(self, root):
        self.root = root
        self.events = queue.Queue()
        self.bridge = None
        self.settings = load_settings()

        root.title(APP_NAME)
        root.minsize(560, 420)
        root.protocol('WM_DELETE_WINDOW', self.on_close)

        main = ttk.Frame(root, padding=10)
        main.pack(fill='both', expand=True)
        main.columnconfigure(1, weight=1)

        ttk.Label(main, text='Seed ROM:').grid(row=0, column=0, sticky='w', pady=2)
        self.rom_var = tk.StringVar(value=self.settings.get('rom', ''))
        ttk.Entry(main, textvariable=self.rom_var).grid(row=0, column=1, sticky='ew', padx=5)
        rom_buttons = ttk.Frame(main)
        rom_buttons.grid(row=0, column=2, sticky='ew')
        ttk.Button(rom_buttons, text='Browse...', command=self.browse_rom).pack(side='left', fill='x', expand=True)
        ttk.Button(rom_buttons, text='Newest', command=self.newest_rom).pack(side='left', fill='x', expand=True, padx=(5, 0))

        ttk.Label(main, text='Serial port:').grid(row=1, column=0, sticky='w', pady=2)
        port_row = ttk.Frame(main)
        port_row.grid(row=1, column=1, sticky='ew', padx=5)
        port_row.columnconfigure(0, weight=1)
        self.port_var = tk.StringVar()
        self.port_box = ttk.Combobox(port_row, textvariable=self.port_var)
        self.port_box.grid(row=0, column=0, sticky='ew')
        ttk.Button(port_row, text='Refresh', command=self.refresh_ports).grid(row=0, column=1, padx=(5, 0))
        self.start_button = ttk.Button(main, text='Start', command=self.toggle)
        self.start_button.grid(row=1, column=2, sticky='ew')

        status = ttk.LabelFrame(main, text='Status', padding=(10, 5))
        status.grid(row=2, column=0, columnspan=3, sticky='ew', pady=(10, 5))
        self.status_labels = {}
        for i, (key, title) in enumerate(STATUS_ROWS):
            dot = tk.Canvas(status, width=12, height=12, highlightthickness=0)
            dot.grid(row=i, column=0, padx=(0, 6), pady=1)
            dot.create_oval(1, 1, 11, 11, fill='#888888', outline='', tags='dot')
            ttk.Label(status, text=title + ':').grid(row=i, column=1, sticky='w')
            text = ttk.Label(status, text='-')
            text.grid(row=i, column=2, sticky='w', padx=(6, 0))
            self.status_labels[key] = (dot, text)
        self.set_status('sc64', 'disconnected')
        self.set_status('rom', 'none')
        self.set_status('game', 'none')
        self.set_status('poptracker', 'off')

        test = ttk.LabelFrame(main, text='Multiworld test: give yourself an item', padding=(10, 5))
        test.grid(row=3, column=0, columnspan=3, sticky='ew', pady=(0, 5))
        self.item_var = tk.StringVar(value=core.TEST_ITEMS[0][0])
        ttk.Combobox(test, textvariable=self.item_var, state='readonly',
                     values=[name for name, _ in core.TEST_ITEMS]).pack(side='left')
        ttk.Button(test, text='Send to console', command=self.send_test_item).pack(side='left', padx=5)
        ttk.Label(test, text='(changes your save, like a received multiworld item)', foreground='#666666').pack(side='left')

        log_head = ttk.Frame(main)
        log_head.grid(row=4, column=0, columnspan=3, sticky='ew')
        ttk.Label(log_head, text='Log').pack(side='left')
        ttk.Button(log_head, text='Copy', command=self.copy_log).pack(side='right')
        self.verbose_var = tk.BooleanVar(value=self.settings.get('verbose', False))
        ttk.Checkbutton(log_head, text='Show save transfers', variable=self.verbose_var).pack(side='right', padx=10)

        self.log_box = ScrolledText(main, height=12, state='disabled', wrap='word')
        self.log_box.grid(row=5, column=0, columnspan=3, sticky='nsew')
        main.rowconfigure(5, weight=1)

        tracker_opts = ttk.Frame(main)
        tracker_opts.grid(row=6, column=0, columnspan=3, sticky='ew', pady=(5, 0))
        ttk.Label(tracker_opts, text='Tracker:').pack(side='left')
        self.hide_excluded_var = tk.BooleanVar(value=self.settings.get('hide_excluded', True))
        ttk.Checkbutton(tracker_opts, text='Hide excluded checks', variable=self.hide_excluded_var,
                        command=self.save_hide_options).pack(side='left', padx=(10, 0))
        self.hide_junk_var = tk.BooleanVar(value=self.settings.get('hide_junk', False))
        ttk.Checkbutton(tracker_opts, text='Hide checks holding junk (spoils the seed)', variable=self.hide_junk_var,
                        command=self.save_hide_options).pack(side='left', padx=(10, 0))
        self.hide_barren_var = tk.BooleanVar(value=self.settings.get('hide_barren', False))
        ttk.Checkbutton(tracker_opts, text='Hide barren regions', variable=self.hide_barren_var,
                        command=self.save_hide_options).pack(side='left', padx=(10, 0))

        spoiler_row = ttk.Frame(main)
        spoiler_row.grid(row=7, column=0, columnspan=3, sticky='ew', pady=(2, 0))
        spoiler_row.columnconfigure(1, weight=1)
        ttk.Label(spoiler_row, text='Spoiler log:').grid(row=0, column=0, sticky='w')
        self.spoiler_var = tk.StringVar(value=self.settings.get('spoiler', ''))
        self.spoiler_label = ttk.Label(spoiler_row, foreground='#666666')
        self.spoiler_label.grid(row=0, column=1, sticky='ew', padx=5)
        ttk.Button(spoiler_row, text='Browse...', command=self.browse_spoiler).grid(row=0, column=2)
        ttk.Button(spoiler_row, text='Next to ROM', command=lambda: self.set_spoiler('')).grid(
            row=0, column=3, padx=(5, 0))
        self.show_spoiler()

        livemap_row = ttk.Frame(main)
        livemap_row.grid(row=8, column=0, columnspan=3, sticky='ew', pady=(2, 0))
        livemap_row.columnconfigure(2, weight=1)
        self.livemap_var = tk.BooleanVar(value=self.settings.get('livemap', False))
        ttk.Checkbutton(livemap_row, text='Live map:', variable=self.livemap_var).grid(row=0, column=0, sticky='w')
        ttk.Label(livemap_row, text='URL').grid(row=0, column=1, sticky='w', padx=(5, 0))
        self.livemap_url_var = tk.StringVar(value=self.settings.get('livemap_url', ''))
        ttk.Entry(livemap_row, textvariable=self.livemap_url_var).grid(row=0, column=2, sticky='ew', padx=5)
        ttk.Label(livemap_row, text='Key').grid(row=0, column=3, sticky='w')
        self.livemap_key_var = tk.StringVar(value=self.settings.get('livemap_key', ''))
        ttk.Entry(livemap_row, textvariable=self.livemap_key_var, show='*', width=18).grid(
            row=0, column=4, sticky='w', padx=(5, 0))

        bottom = ttk.Frame(main)
        bottom.grid(row=9, column=0, columnspan=3, sticky='ew', pady=(5, 0))
        hint = 'In PopTracker, load an OoTR pack and click "Lua" so it turns yellow (waiting) or green.'
        ttk.Label(bottom, text=hint, foreground='#666666').pack(side='left')
        self.autostart_var = tk.BooleanVar(value=self.settings.get('autostart', False))
        ttk.Checkbutton(bottom, text='Start when opened', variable=self.autostart_var,
                        command=self.save_autostart).pack(side='right')

        self.refresh_ports()
        if core.serial is None and os.name != 'posix':
            self.append_log('pyserial is not installed; run: pip install pyserial')
        self.root.after(100, self.drain_events)
        if self.autostart_var.get() and os.path.isfile(self.rom_var.get().strip()) and self.port_var.get():
            self.root.after(200, self.toggle)

    # ------------------------------------------------------------ helpers

    def browse_rom(self):
        start = os.path.dirname(self.rom_var.get()) or os.path.expanduser('~')
        path = filedialog.askopenfilename(
            title='Randomized ROM (the one on the SD card)', initialdir=start,
            filetypes=[('N64 ROM', '*.z64'), ('All files', '*')])
        if path:
            self.rom_var.set(path)

    def newest_rom(self):
        """Pick the ROM the randomizer made last: its window does not say what it called the file."""
        folder = os.path.dirname(self.rom_var.get().strip()) or os.path.expanduser('~')
        try:
            roms = [os.path.join(folder, name) for name in os.listdir(folder)
                    if name.lower().endswith('.z64') and not name.lower().endswith('_uncompressed.z64')]
        except OSError:
            roms = []
        if not roms:
            messagebox.showinfo(APP_NAME, f'No .z64 file in {folder}. Use Browse... once to pick the output folder.')
            return
        newest = max(roms, key=os.path.getmtime)
        self.rom_var.set(newest)
        self.append_log(f'newest ROM: {os.path.basename(newest)} '
                        f'(made {time.strftime("%H:%M", time.localtime(os.path.getmtime(newest)))})')

    def refresh_ports(self):
        ports = core.list_ports()
        self.port_box['values'] = [p[0] for p in ports]
        current = self.port_var.get()
        saved = self.settings.get('port')
        sc64 = next((p[0] for p in ports if p[2]), None)
        if current in self.port_box['values']:
            return
        self.port_var.set(sc64 or (saved if saved in self.port_box['values'] else '') or (ports[0][0] if ports else ''))

    def rom_file_changed(self, value):
        """The bridge checked the ROM file against the console: value is the right file, or 'mismatch'."""
        if value == 'mismatch':
            self.set_status('rom', 'wrong file')
            return
        self.rom_var.set(value)
        self.settings['rom'] = value
        try:
            save_settings(self.settings)
        except OSError:
            pass

    def save_autostart(self):
        self.settings['autostart'] = self.autostart_var.get()
        try:
            save_settings(self.settings)
        except OSError:
            pass

    def show_spoiler(self):
        path = self.spoiler_var.get()
        self.spoiler_label.configure(text=path if path else 'the one next to the ROM (same name + _Spoiler.json)')

    def browse_spoiler(self):
        start = os.path.dirname(self.spoiler_var.get() or self.rom_var.get()) or os.path.expanduser('~')
        path = filedialog.askopenfilename(
            title='Spoiler log of the seed (e.g. one someone sent you)', initialdir=start,
            filetypes=[('Spoiler log', '*_Spoiler.json *.json'), ('All files', '*')])
        if path:
            self.set_spoiler(path)

    def set_spoiler(self, path):
        """Uses a spoiler log from anywhere ('' = the one next to the ROM); applies it at once if running."""
        self.spoiler_var.set(path)
        self.show_spoiler()
        self.settings['spoiler'] = path
        try:
            save_settings(self.settings)
        except OSError:
            pass
        if self.bridge and self.bridge.running():
            self.bridge.set_spoiler(path or None)
        elif path:
            self.append_log(f'spoiler log {os.path.basename(path)} is used when you press Start')

    def save_hide_options(self):
        self.settings['hide_excluded'] = self.hide_excluded_var.get()
        self.settings['hide_junk'] = self.hide_junk_var.get()
        self.settings['hide_barren'] = self.hide_barren_var.get()
        try:
            save_settings(self.settings)
        except OSError:
            pass
        if self.bridge and self.bridge.running():
            self.bridge.set_hiding(self.hide_excluded_var.get(), self.hide_junk_var.get(), self.hide_barren_var.get())

    def set_status(self, key, value):
        if key not in self.status_labels:
            return
        text, color = STATUS_TEXT.get(value, (value, '#888888'))
        dot, label = self.status_labels[key]
        dot.itemconfigure('dot', fill=color)
        label.configure(text=text)

    def append_log(self, text):
        self.log_box.configure(state='normal')
        self.log_box.insert('end', f'[{time.strftime("%H:%M:%S")}] {text}\n')
        lines = int(self.log_box.index('end-1c').split('.')[0])
        if lines > 2000:
            self.log_box.delete('1.0', f'{lines - 2000}.0')
        self.log_box.see('end')
        self.log_box.configure(state='disabled')

    def send_test_item(self):
        if not (self.bridge and self.bridge.running()):
            messagebox.showinfo(APP_NAME, 'Start the bridge and load a file on the console first.')
            return
        item_id = dict(core.TEST_ITEMS)[self.item_var.get()]
        self.bridge.send_item(item_id)

    def copy_log(self):
        self.root.clipboard_clear()
        self.root.clipboard_append(self.log_box.get('1.0', 'end-1c'))

    # ------------------------------------------------------------ bridge control

    def toggle(self):
        if self.bridge and self.bridge.running():
            self.bridge.stop()
            return
        rom, port = self.rom_var.get().strip(), self.port_var.get().strip()
        if not rom or not os.path.isfile(rom):
            messagebox.showerror(APP_NAME, 'Choose the randomized ROM file first (the same one as on the SD card).')
            return
        if not port:
            messagebox.showerror(APP_NAME, 'No serial port selected. Is the SummerCart64 plugged in?')
            return
        livemap_url, livemap_key = self.livemap_url_var.get().strip(), self.livemap_key_var.get().strip()
        extensions = []
        if self.livemap_var.get():
            if not livemap_url.startswith(('https://', 'http://')) or not livemap_key:
                messagebox.showerror(APP_NAME, 'For the live map, enter its address (https://...) and key, '
                                               'or untick "Live map".')
                return
            extensions.append(sc64_livemap_upload.LiveMapUploader(livemap_url, livemap_key))
        self.settings.update(rom=rom, port=port, verbose=self.verbose_var.get(), livemap=self.livemap_var.get(),
                             livemap_url=livemap_url, livemap_key=livemap_key)
        try:
            save_settings(self.settings)
        except OSError:
            pass
        self.bridge = core.Bridge(
            rom, port,
            on_log=lambda text, verbose: self.events.put(('log', text, verbose)),
            on_status=lambda key, value: self.events.put(('status', key, value)),
            hide_excluded=self.hide_excluded_var.get(), hide_junk=self.hide_junk_var.get(),
            spoiler_path=self.spoiler_var.get() or None, hide_barren=self.hide_barren_var.get(),
            extensions=extensions)
        self.bridge.start()
        self.start_button.configure(text='Stop')

    def drain_events(self):
        try:
            while True:
                event = self.events.get_nowait()
                if event[0] == 'log':
                    _, text, verbose = event
                    if self.verbose_var.get() or not verbose:
                        self.append_log(text)
                else:
                    _, key, value = event
                    if key == 'rom_file':
                        self.rom_file_changed(value)
                    else:
                        self.set_status(key, value)
        except queue.Empty:
            pass
        if self.bridge and not self.bridge.running() and self.start_button['text'] == 'Stop':
            self.start_button.configure(text='Start')
        self.root.after(100, self.drain_events)

    def on_close(self):
        if self.bridge:
            self.bridge.stop()
        self.settings['verbose'] = self.verbose_var.get()
        self.settings['autostart'] = self.autostart_var.get()
        try:
            save_settings(self.settings)
        except OSError:
            pass
        self.root.destroy()


def main():
    root = tk.Tk()
    App(root)
    root.mainloop()


if __name__ == '__main__':
    main()
