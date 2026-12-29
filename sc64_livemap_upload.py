"""Uploads the bridge's RAM mirror to a live map server (tools/livemap), so others can follow along.

The live map runs the PopTracker pack's own scripts in the browser, so it needs the same memory
PopTracker reads: the save context, the start of the randomizer payload (settings, auto-tracker
context) and the bridge's extra blocks (hidden checks). An upload happens when that memory changed,
and every HEARTBEAT seconds anyway so the page can tell the bridge is still running.
With a spoiler log for the seed, the uploads also say what is at each check of the pack, so the
page can show it (for someone guiding the player). The spoiler log itself goes along only when the
server asks for it (it answers "need_spoiler" when it has none with this id), for the tracker's
spoiler navigator.
Uploads run on their own thread, so a slow server never holds up the bridge.
"""
import hashlib
import json
import threading
import time
import urllib.error
import urllib.request

import sc64_bridge_core as core
import sc64_tracker_overrides

CHECK_INTERVAL = 1.0
HEARTBEAT = 15.0
TIMEOUT = 10.0
# the payload's first bytes hold the settings the pack reads (up to 0x80400CBC) and the address of
# the auto-tracker context, which the pack then reads 0x11F bytes of
PAYLOAD_MIN = 0xCC0
AUTOTRACKER_CONTEXT_LEN = 0x11F
PAYLOAD_LIMIT = 0x10000


def payload_length(payload):
    length = PAYLOAD_MIN
    if len(payload) >= 0x10:
        ctx = int.from_bytes(payload[0xC:0x10], 'big') - 0x80000000 - core.PAYLOAD_RAM
        if 0 <= ctx < PAYLOAD_LIMIT:
            length = max(length, ctx + AUTOTRACKER_CONTEXT_LEN)
    return min(length, len(payload))


def snapshot(memory):
    regions = [[core.SAVE_CONTEXT, memory.read(core.SAVE_CONTEXT, core.SAVE_CONTEXT_SIZE).hex()]]
    regions.append([core.PAYLOAD_RAM, bytes(memory.payload[:payload_length(memory.payload)]).hex()])
    for address, data in sorted(memory.extra.items()):
        regions.append([address, bytes(data).hex()])
    return regions


class LiveMapUploader(core.BridgeExtension):
    def __init__(self, url, key):
        self.url = url.rstrip('/') + '/push.php' if not url.endswith('.php') else url
        self.key = key
        self.bridge = None
        self.last = None
        self.last_sent = 0.0
        self.next_check = 0.0
        self.pending = None
        self.cond = threading.Condition()
        self.stop_flag = False
        self.thread = None
        self.failing = False
        self.items = None       # {"location/section": [[check, item], ...]} from the spoiler log
        self.items_for = None   # (ROM, spoiler log, seed) the items are for
        self.spoiler = None     # the spoiler log, and an id for it
        self.spoiler_id = None
        self.spoiler_needed = False

    def started(self, bridge):
        self.bridge = bridge
        self.stop_flag = False
        self.thread = threading.Thread(target=self._worker, daemon=True)
        self.thread.start()
        bridge.log(f'live map: uploading to {self.url}')

    def tick(self, now):
        if now < self.next_check or self.bridge is None or self.bridge._memory is None:
            return
        self.next_check = now + CHECK_INTERVAL
        memory = self.bridge._memory
        items_for = (self.bridge.rom_path, self.bridge.spoiler_path, bytes(memory.payload[:0x40]))
        if items_for != self.items_for:
            self.items_for = items_for
            self.items = None
            self.spoiler = self.spoiler_id = None
            threading.Thread(target=self._load_items, args=(items_for, memory.payload), daemon=True).start()
        regions = snapshot(memory)
        if regions == self.last and now - self.last_sent < HEARTBEAT:
            return
        self.last = regions
        self.last_sent = now
        with self.cond:
            body = {'regions': regions}
            if self.items is not None:
                body['items'] = self.items
            if self.spoiler_id:
                body['spoiler_id'] = self.spoiler_id
                if self.spoiler_needed:
                    body['spoiler'] = self.spoiler
                    self.spoiler_needed = False
            self.pending = json.dumps(body).encode()
            self.cond.notify()

    def _load_items(self, items_for, payload):
        rom_path, spoiler_file, _ = items_for
        player, file_hash = core.payload_identity(payload)
        try:
            spoiler = sc64_tracker_overrides.load_spoiler_for(rom_path, spoiler_file, file_hash, log=lambda text: None)
            pack = sc64_tracker_overrides.find_pack() if spoiler else None
            items = sc64_tracker_overrides.section_items(spoiler, pack, player or 1, log=lambda text: None) \
                if pack else {}
        except Exception as e:  # never break the uploads over this
            self.bridge.log(f'live map: cannot read the items from the spoiler log: {e}')
            items, spoiler = {}, None
        if items_for == self.items_for:
            self.items = items
            if spoiler:
                text = json.dumps(spoiler, sort_keys=True, separators=(',', ':'))
                self.spoiler, self.spoiler_id = spoiler, hashlib.sha256(text.encode()).hexdigest()[:16]
                self.spoiler_needed = True
            self.last = None  # upload them with the next check
            if items:
                self.bridge.log(f'live map: showing the items of {sum(map(len, items.values()))} checks')

    def stopped(self):
        with self.cond:
            self.stop_flag = True
            self.cond.notify()

    def _worker(self):
        while True:
            with self.cond:
                while self.pending is None and not self.stop_flag:
                    self.cond.wait()
                if self.stop_flag:
                    return
                body, self.pending = self.pending, None
            self._send(body)

    def _send(self, body):
        request = urllib.request.Request(self.url, data=body, method='POST', headers={
            'Content-Type': 'application/json',
            'X-Livemap-Key': self.key,
            'User-Agent': 'sc64-poptracker-bridge',
        })
        try:
            with urllib.request.urlopen(request, timeout=TIMEOUT) as response:
                answer = response.read()
            try:
                answer = json.loads(answer)
            except ValueError:
                answer = None
            if isinstance(answer, dict) and answer.get('need_spoiler') and self.spoiler_id:
                self.spoiler_needed = True
                self.last = None  # send it with the next check
            if self.failing:
                self.bridge.log('live map: uploads work again')
            self.failing = False
        except urllib.error.HTTPError as e:
            self._failed(f'server answered {e.code}' + (' (wrong key?)' if e.code == 403 else ''))
        except (urllib.error.URLError, OSError) as e:
            self._failed(str(getattr(e, 'reason', e)))

    def _failed(self, why):
        if not self.failing:
            self.bridge.log(f'live map: upload failed: {why}; retrying')
        self.failing = True
        # make sure the next check sends again even if nothing changes
        self.last = None
        time.sleep(2.0)
