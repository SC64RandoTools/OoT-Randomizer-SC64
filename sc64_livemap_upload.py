"""Uploads the bridge's RAM mirror to a live map server (tools/livemap), so others can follow along.

The live map runs the PopTracker pack's own scripts in the browser, so it needs the same memory
PopTracker reads: the save context, the start of the randomizer payload (settings, auto-tracker
context) and the bridge's extra blocks (hidden checks). An upload happens when that memory changed,
and every HEARTBEAT seconds anyway so the page can tell the bridge is still running.
Uploads run on their own thread, so a slow server never holds up the bridge.
"""
import json
import threading
import time
import urllib.error
import urllib.request

import sc64_bridge_core as core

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
        regions = snapshot(self.bridge._memory)
        if regions == self.last and now - self.last_sent < HEARTBEAT:
            return
        self.last = regions
        self.last_sent = now
        with self.cond:
            self.pending = json.dumps({'regions': regions}).encode()
            self.cond.notify()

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
                response.read()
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
