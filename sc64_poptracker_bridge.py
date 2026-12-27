#!/usr/bin/env python3
"""Auto-tracking for the randomizer on a real N64 with a SummerCart64, through PopTracker.

The ROM talks the randomizer's EverDrive protocol over the SC64's USB link (see ASM/c/everdrive.c).
This bridge keeps a copy of the parts of N64 RAM that OoTR tracker packs read, and offers them to
PopTracker by acting as its "Lua" connector (the one BizHawk's connector.lua normally provides).

    python3 sc64_poptracker_bridge.py <randomized ROM> [/dev/ttyUSB0]

Where the data comes from:
  - save context (0x8011A5D0, 0x1450 bytes): sent by the ROM on file load and whenever the bridge
    asks for it (packet 0x10, every couple of seconds while in game);
  - randomizer payload (0x80400000 onwards: settings, auto-tracker context): read from the ROM file,
    where it is stored uncompressed at 0x03480000;
  - chests opened in the current scene: set from the ROM's "item sent" packets right away, since the
    game only copies the current scene's flags into the save context when the scene is left.
Everything else reads as zero.

Needs only the standard library. Close SC64Manager / sc64deployer first (one program per port).
"""
import base64
import json
import os
import select
import socket
import struct
import sys
import time

from sc64_usb_monitor import (
    DEFAULT_PORT, DATATYPE, PROTOCOL_VERSION, RESET_PACKET,
    Reader, describe, open_port, reset_link, send_cmd, send_to_n64,
)

POPTRACKER_HOST = '127.0.0.1'
POPTRACKER_PORT = 43884
RECONNECT_INTERVAL = 3.0
SAVE_REQUEST_INTERVAL = 2.0
SAVE_REQUEST_AFTER_ITEM = 0.5

SAVE_CONTEXT = 0x0011A5D0          # addresses here are as PopTracker sends them: RAM address - 0x80000000
SAVE_CONTEXT_SIZE = 0x1450
SCENE_FLAGS = SAVE_CONTEXT + 0x0D4
SCENE_FLAGS_SIZE = 0x1C
PAYLOAD_RAM = 0x00400000
PAYLOAD_ROM = 0x03480000
PAYLOAD_MAX = 0x00100000

REQUEST_SAVE_PACKET = bytes([0x10]) + bytes(15)

MSG_READ_BLOCK = 0x0F
MSG_GET_EMULATOR_CORE_ID = 0xE3


def log(text):
    print(f'[{time.strftime("%H:%M:%S")}] {text}')


class Memory:
    def __init__(self, payload):
        self.payload = payload
        self.save = bytearray(SAVE_CONTEXT_SIZE)
        self.in_game = False
        self.opened_chests = set()   # (scene, flag) seen in item-sent packets this session

    def clear_save(self):
        self.save = bytearray(SAVE_CONTEXT_SIZE)
        self.in_game = False
        self.opened_chests.clear()

    def apply_chests(self):
        for scene, flag in self.opened_chests:
            off = SCENE_FLAGS - SAVE_CONTEXT + scene * SCENE_FLAGS_SIZE  # chest flags are the first word
            word = int.from_bytes(self.save[off:off + 4], 'big') | (1 << flag)
            self.save[off:off + 4] = word.to_bytes(4, 'big')

    def read(self, address, length):
        out = bytearray(length)
        for base, data in ((SAVE_CONTEXT, self.save if self.in_game else None), (PAYLOAD_RAM, self.payload)):
            if data is None:
                continue
            start = max(address, base)
            end = min(address + length, base + len(data))
            if start < end:
                out[start - address:end - address] = data[start - base:end - base]
        return bytes(out)


def yaz0_decode(src):
    if src[:4] != b'Yaz0':
        sys.exit('compressed file is not Yaz0')
    size = struct.unpack('>I', src[4:8])[0]
    out = bytearray()
    pos = 16
    while len(out) < size:
        header = src[pos]
        pos += 1
        for _ in range(8):
            if len(out) >= size:
                break
            if header & 0x80:
                out.append(src[pos])
                pos += 1
            else:
                b1, b2 = src[pos], src[pos + 1]
                pos += 2
                dist = ((b1 & 0x0F) << 8 | b2) + 1
                count = b1 >> 4
                if count == 0:
                    count = src[pos] + 0x12
                    pos += 1
                else:
                    count += 2
                for _ in range(count):
                    out.append(out[-dist])
            header <<= 1
    return bytes(out)


def load_payload(rom_path):
    with open(rom_path, 'rb') as f:
        rom = f.read()
    if rom[:4] != b'\x80\x37\x12\x40':
        sys.exit(f'{rom_path} is not a .z64 (big-endian) ROM')
    # The payload's virtual ROM address is fixed, but a compressed ROM moves files around,
    # so look up where it is stored through the file table (dmadata). The payload is never compressed.
    dma = rom.find(bytes.fromhex('00000000000010600000000000000000'))
    if dma < 0:
        sys.exit(f'{rom_path}: no file table found, is this an Ocarina of Time ROM?')
    offset = dma
    while offset + 16 <= len(rom):
        vstart, vend, pstart, pend = struct.unpack('>4I', rom[offset:offset + 16])
        offset += 16
        if vend == 0:
            break
        if vstart == PAYLOAD_ROM:
            data = rom[pstart:pstart + vend - vstart] if pend == 0 else yaz0_decode(rom[pstart:pend])
            return data[:PAYLOAD_MAX]
    sys.exit(f'{rom_path} has no randomizer payload (no file at 0x{PAYLOAD_ROM:X}); is it a randomized ROM?')


class PopTracker:
    """Client side of PopTracker's Lua connector: 4-byte big-endian length, then JSON."""

    def __init__(self, memory):
        self.memory = memory
        self.sock = None
        self.buf = b''
        self.last_attempt = 0.0

    def fileno(self):
        return self.sock.fileno()

    def connect_if_needed(self):
        if self.sock or time.time() - self.last_attempt < RECONNECT_INTERVAL:
            return
        self.last_attempt = time.time()
        try:
            self.sock = socket.create_connection((POPTRACKER_HOST, POPTRACKER_PORT), timeout=1)
            self.sock.setblocking(False)
            self.buf = b''
            log('connected to PopTracker')
        except OSError:
            self.sock = None

    def close(self, why):
        if self.sock:
            self.sock.close()
            self.sock = None
            log(f'PopTracker connection closed ({why}), retrying')

    def send(self, obj):
        body = json.dumps(obj).encode()
        try:
            self.sock.sendall(struct.pack('>I', len(body)) + body)
        except OSError as e:
            self.close(e)

    def on_readable(self):
        try:
            chunk = self.sock.recv(65536)
        except BlockingIOError:
            return
        except OSError as e:
            self.close(e)
            return
        if not chunk:
            self.close('closed by PopTracker')
            return
        self.buf += chunk
        while self.sock and len(self.buf) >= 4:
            length = struct.unpack('>I', self.buf[:4])[0]
            if len(self.buf) < 4 + length:
                break
            body, self.buf = self.buf[4:4 + length], self.buf[4 + length:]
            try:
                self.handle(json.loads(body))
            except (ValueError, KeyError, TypeError) as e:
                log(f'bad message from PopTracker: {e}')

    def handle(self, req):
        mtype = req.get('type')
        reply = {'type': mtype, 'message': '', 'stamp': int(time.time())}
        for key in ('id', 'address', 'value', 'domain'):
            if key in req:
                reply[key] = req[key]
        if mtype == MSG_READ_BLOCK:
            address, length = int(req['address']), int(req['value'])
            reply['block'] = base64.b64encode(self.memory.read(address, length)).decode()
        elif mtype == MSG_GET_EMULATOR_CORE_ID:
            reply['value'] = 0x010000
            reply['message'] = 'N64'
        self.send(reply)


def main():
    sys.stdout.reconfigure(line_buffering=True)
    if len(sys.argv) < 2:
        sys.exit(__doc__)
    rom_path = sys.argv[1]
    port = sys.argv[2] if len(sys.argv) > 2 else DEFAULT_PORT

    memory = Memory(load_payload(rom_path))
    tracker = PopTracker(memory)

    fd = open_port(port)
    reader = Reader(fd)
    reset_link(fd)
    send_cmd(fd, 'v')
    p = reader.packet(1.0)
    if not p or p[0] != 'CMP' or p[2][:4] != b'SCv2':
        sys.exit(f'no SC64 answering on {port} (got {p!r})')
    log(f'SC64 found on {port}; waiting for the ROM and for PopTracker (Lua connector)')

    state = 'init'
    last_hello = 0.0
    last_ping = time.time()
    next_save_request = None
    save_request_unsupported = False

    while True:
        now = time.time()
        tracker.connect_if_needed()

        if state == 'init' and now - last_hello > 1.5:
            send_to_n64(fd, b'cmdt' + bytes(12))
            last_hello = now
        if state == 'mw':
            if now - last_ping > 5:
                send_to_n64(fd, bytes(16))
                last_ping = now
            if memory.in_game and not save_request_unsupported:
                if next_save_request is None:
                    next_save_request = now + SAVE_REQUEST_INTERVAL
                elif now >= next_save_request:
                    send_to_n64(fd, REQUEST_SAVE_PACKET)
                    next_save_request = now + SAVE_REQUEST_INTERVAL

        watch = [fd] + ([tracker] if tracker.sock else [])
        readable, _, _ = select.select(watch, [], [], 0.05)
        if tracker in readable:
            tracker.on_readable()
        if fd not in readable:
            continue
        reader._fill(0)
        while True:
            p = reader.packet(0)
            if p is None:
                break
            kind, pid, payload = p
            if kind == 'PKT' and pid == 'U':
                if payload[0] != DATATYPE:
                    continue
                length = int.from_bytes(payload[1:4], 'big')
                data = payload[4:4 + length]
                if data[:4] == b'OoTR':
                    log(describe(data))
                    send_to_n64(fd, b'MW' + bytes([PROTOCOL_VERSION, 1, 0]) + bytes(11))
                    state = 'mw'
                elif data == RESET_PACKET:
                    if state == 'mw' and memory.in_game and next_save_request is not None:
                        # an older ROM without packet 0x10 resets the protocol when it sees one
                        save_request_unsupported = True
                        log('this ROM does not support save requests; tracking updates on file load only')
                    state = 'init'
                    last_hello = 0.0
                elif data[0] == 0x00:
                    pass  # ping
                elif data[0] == 0x01 and len(data) == 16:
                    if memory.in_game:
                        log('back at file select')
                    memory.clear_save()
                    next_save_request = None
                elif data[0] == 0x02:
                    if not memory.in_game:
                        log('file loaded, tracking')
                    memory.save[0:200] = data[1:201]
                elif data[0] == 0x06 and len(data) >= 2:
                    seg = data[1]
                    start = 200 + seg * 500
                    chunk = data[2:502]
                    memory.save[start:start + len(chunk)] = chunk[:max(0, SAVE_CONTEXT_SIZE - start)]
                    if seg == 9:
                        memory.in_game = True
                        memory.apply_chests()
                elif data[0] == 0x03:
                    scene, ltype, flag = data[1], data[2], int.from_bytes(data[5:9], 'big')
                    log(describe(data))
                    if ltype == 1 and flag < 32:
                        memory.opened_chests.add((scene, flag))
                        memory.apply_chests()
                    next_save_request = time.time() + SAVE_REQUEST_AFTER_ITEM
            elif kind == 'PKT' and pid == 'G' and state == 'mw':
                log('N64 did not pick up a packet within 1 s')


if __name__ == '__main__':
    try:
        main()
    except KeyboardInterrupt:
        pass
