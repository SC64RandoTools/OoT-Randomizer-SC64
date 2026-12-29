"""Core of the SummerCart64 <-> PopTracker auto-tracking bridge, shared by the GUI and the command line.

The ROM talks the randomizer's EverDrive protocol over the SC64's USB link (see ASM/c/everdrive.c).
The bridge keeps a copy of the parts of N64 RAM that OoTR tracker packs read, and offers them to
PopTracker by acting as its "Lua" connector (the one BizHawk's connector.lua normally provides).

Where the data comes from:
  - save context (0x8011A5D0, 0x1450 bytes): sent by the ROM on file load and whenever the bridge
    asks for it (packet 0x10, every couple of seconds while in game);
  - randomizer payload (0x80400000 onwards: settings, auto-tracker context): read from the ROM file;
  - chests opened and collectibles (freestanding items) taken in the current scene: set from the
    ROM's "item sent" packets right away, since the game only copies the current scene's flags into
    the save context when the scene is left.
Everything else reads as zero.

Serial access uses pyserial when available (needed on Windows) and falls back to termios on Linux/macOS.
"""
import base64
import collections
import json
import os
import queue
import select
import socket
import struct
import sys
import threading
import time

import sc64_tracker_overrides

try:
    import serial
    import serial.tools.list_ports
except ImportError:
    serial = None

POPTRACKER_HOST = '127.0.0.1'
POPTRACKER_PORT = 43884
RECONNECT_INTERVAL = 3.0
SAVE_REQUEST_INTERVAL = 2.0
SAVE_REQUEST_AFTER_ITEM = 0.5
HELLO_INTERVAL = 1.5
# A ROM without packet 0x10 answers it with a protocol reset right away. A reset this soon after a
# save request is taken as that; later ones have other causes (and the bridge just connects again).
SAVE_REQUEST_RESET_WINDOW = 1.5
# branch ids (version.py's branch_identifier) of ROMs known to answer packet 0x10
SAVE_REQUEST_BRANCHES = (0x5C,)
# The SC64 keeps a packet for the N64 for 1 s and drops it (reporting a 'G' packet) if the N64 has not
# picked it up by then. A packet without a 'G' after this long has been delivered.
DELIVERY_TIMEOUT = 1.25

SC64_USB_VID = 0x0403
SC64_USB_PID = 0x6014

DATATYPE = 0x02            # raw binary, matches SC64_USB_DATATYPE in everdrive.c
PROTOCOL_VERSION = 1
HELLO_PACKET = b'cmdt' + bytes(12)
RESET_PACKET = bytes([0x01]) + bytes(15)
REQUEST_SAVE_PACKET = bytes([0x10]) + bytes(15)

SAVE_CONTEXT = 0x0011A5D0  # addresses as PopTracker sends them: RAM address - 0x80000000
SAVE_CONTEXT_SIZE = 0x1450
SCENE_FLAGS = SAVE_CONTEXT + 0x0D4
SCENE_FLAGS_SIZE = 0x1C
SCENE_COUNT = 101
QUEST_ITEMS = 0xA4         # offset of the quest items word in the save context
EVENT_FLAGS = 0xED4        # offset of the event flags (16-bit words)          # scene flag entries in the save context
# offset of the flag word in a scene's saved flags, by item-sent location type (OVR_* in get_items.h)
FOUND_FLAG_WORDS = {1: 0x00, 2: 0x0C}  # chest, collectible
PAYLOAD_RAM = 0x00400000
PAYLOAD_ROM = 0x03480000   # virtual ROM address of the randomizer payload
PAYLOAD_MAX = 0x00100000

# A few items for testing the receiving side of multiworld (ids as in ItemList.py's GetItemId)
TEST_ITEMS = (
    ('Piece of Heart', 0x003E),
    ('Red Rupee (20)', 0x004E),
    ('Purple Rupee (50)', 0x0055),
    ('Bombs (20)', 0x0067),
    ('Arrows (30)', 0x004B),
    ('Deku Nuts (10)', 0x0064),
)

MSG_READ_BLOCK = 0x0F
MSG_GET_EMULATOR_CORE_ID = 0xE3


class BridgeError(Exception):
    pass


# ---------------------------------------------------------------- ROM file

def yaz0_decode(src):
    if src[:4] != b'Yaz0':
        raise BridgeError('compressed file is not Yaz0')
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
    """Returns the randomizer payload as loaded at 0x80400000, read from a .z64 ROM file."""
    with open(rom_path, 'rb') as f:
        rom = f.read()
    if rom[:4] != b'\x80\x37\x12\x40':
        raise BridgeError(f'{os.path.basename(rom_path)} is not a .z64 (big-endian) ROM')
    # A compressed ROM moves files around, so find the payload through the file table (dmadata).
    dma = rom.find(bytes.fromhex('00000000000010600000000000000000'))
    if dma < 0:
        raise BridgeError('no file table found; is this an Ocarina of Time ROM?')
    offset = dma
    while offset + 16 <= len(rom):
        vstart, vend, pstart, pend = struct.unpack('>4I', rom[offset:offset + 16])
        offset += 16
        if vend == 0:
            break
        if vstart == PAYLOAD_ROM:
            data = rom[pstart:pstart + vend - vstart] if pend == 0 else yaz0_decode(rom[pstart:pend])
            return data[:PAYLOAD_MAX]
    raise BridgeError('no randomizer payload in this ROM; is it a randomized ROM?')


# Where the ROM keeps what its "OoTR" handshake reports (offsets into the payload, from
# data/generated/symbols.json): PLAYER_ID and CFG_FILE_SELECT_HASH (the 5 file select icons).
PAYLOAD_PLAYER_ID = 0x03480024 - PAYLOAD_ROM
PAYLOAD_FILE_HASH = 0x03480834 - PAYLOAD_ROM
MAX_ROMS_TO_SEARCH = 50


def payload_identity(payload):
    """(player id, file hash) of the seed a payload belongs to."""
    return payload[PAYLOAD_PLAYER_ID], bytes(payload[PAYLOAD_FILE_HASH:PAYLOAD_FILE_HASH + 5])


def hello_identity(hello):
    """(player id, file hash) the ROM on the console reports in its handshake."""
    return hello[10], bytes(hello[11:16])


def find_matching_rom(folder, identity, skip=None):
    """Looks for the ROM file of the seed the console runs, newest first. Returns (path, payload)."""
    try:
        names = [n for n in os.listdir(folder)
                 if n.lower().endswith('.z64') and not n.lower().endswith('_uncompressed.z64')]
    except OSError:
        return None, None
    paths = sorted((os.path.join(folder, n) for n in names), key=os.path.getmtime, reverse=True)
    for path in paths[:MAX_ROMS_TO_SEARCH]:
        if skip and os.path.abspath(path) == os.path.abspath(skip):
            continue
        try:
            payload = load_payload(path)
        except (BridgeError, OSError):
            continue
        if len(payload) > PAYLOAD_FILE_HASH + 5 and payload_identity(payload) == identity:
            return path, payload
    return None, None


# ---------------------------------------------------------------- serial transport

class PySerialTransport:
    def __init__(self, port):
        try:
            self.ser = serial.Serial(port, 115200, timeout=0, write_timeout=2)
        except serial.SerialException as e:
            raise BridgeError(f'cannot open {port}: {e}')

    def write(self, data):
        self.ser.write(data)

    def read_available(self):
        n = self.ser.in_waiting
        return self.ser.read(n) if n else b''

    def set_dtr(self, on):
        self.ser.dtr = on

    def dsr(self):
        return self.ser.dsr

    def purge(self):
        self.ser.reset_input_buffer()
        self.ser.reset_output_buffer()

    def close(self):
        self.ser.close()


class TermiosTransport:
    """Fallback for Linux/macOS when pyserial is not installed."""

    TIOCM_DTR = 0x002
    TIOCM_DSR = 0x100

    def __init__(self, port):
        import fcntl
        import termios
        self.fcntl, self.termios = fcntl, termios
        try:
            self.fd = os.open(port, os.O_RDWR | os.O_NOCTTY | os.O_NONBLOCK)
        except OSError as e:
            raise BridgeError(f'cannot open {port}: {e.strerror}')
        attrs = termios.tcgetattr(self.fd)
        attrs[0] = attrs[1] = attrs[3] = 0
        attrs[2] = termios.CS8 | termios.CREAD | termios.CLOCAL
        attrs[4] = attrs[5] = termios.B115200
        attrs[6][termios.VMIN] = 0
        attrs[6][termios.VTIME] = 0
        termios.tcsetattr(self.fd, termios.TCSANOW, attrs)

    def write(self, data):
        while data:
            try:
                n = os.write(self.fd, data)
                data = data[n:]
            except BlockingIOError:
                select.select([], [self.fd], [], 0.1)

    def read_available(self):
        try:
            return os.read(self.fd, 65536)
        except BlockingIOError:
            return b''

    def _bits(self):
        return struct.unpack('I', self.fcntl.ioctl(self.fd, self.termios.TIOCMGET, struct.pack('I', 0)))[0]

    def set_dtr(self, on):
        req = self.termios.TIOCMBIS if on else self.termios.TIOCMBIC
        self.fcntl.ioctl(self.fd, req, struct.pack('I', self.TIOCM_DTR))

    def dsr(self):
        return bool(self._bits() & self.TIOCM_DSR)

    def purge(self):
        self.termios.tcflush(self.fd, self.termios.TCIOFLUSH)

    def close(self):
        os.close(self.fd)


def open_transport(port):
    if serial is not None:
        return PySerialTransport(port)
    if os.name == 'posix':
        return TermiosTransport(port)
    raise BridgeError('pyserial is required on this system (pip install pyserial)')


def list_ports():
    """Returns [(device, description, is_sc64)], SC64s first."""
    found = []
    if serial is not None:
        for p in serial.tools.list_ports.comports():
            is_sc64 = (p.vid, p.pid) == (SC64_USB_VID, SC64_USB_PID) and 'SC64' in (p.product or '')
            found.append((p.device, p.product or p.description or '', is_sc64))
    elif os.name == 'posix':
        import glob
        for dev in sorted(glob.glob('/dev/ttyUSB*') + glob.glob('/dev/ttyACM*') + glob.glob('/dev/cu.usbserial*')):
            # sysfs: the tty's device links into the USB tree; the USB device (with 'product') is an ancestor
            product = ''
            path = os.path.realpath(f'/sys/class/tty/{os.path.basename(dev)}/device')
            for _ in range(4):
                try:
                    with open(os.path.join(path, 'product')) as f:
                        product = f.read().strip()
                    break
                except OSError:
                    path = os.path.dirname(path)
            found.append((dev, product, product == 'SC64'))
    found.sort(key=lambda p: not p[2])
    return found


class SC64Link:
    """SC64 USB framing: CMD packets out; CMP/ERR responses and PKT packets in."""

    def __init__(self, port):
        self.t = open_transport(port)
        self.buf = b''

    def close(self):
        self.t.close()

    def reset(self):
        """DTR high, wait for DSR high, purge, DTR low, wait for DSR low."""
        def wait_dsr(want, timeout=1.0):
            end = time.time() + timeout
            while time.time() < end:
                if self.t.dsr() == want:
                    return True
                time.sleep(0.005)
            return False
        self.t.set_dtr(True)
        ok = wait_dsr(True)
        self.t.purge()
        self.t.set_dtr(False)
        return wait_dsr(False) and ok

    def send_cmd(self, cmd, arg0=0, arg1=0, data=b''):
        self.t.write(b'CMD' + cmd.encode() + struct.pack('>II', arg0, arg1) + data)

    def send_to_n64(self, payload16):
        """USB_WRITE: hands a 16-byte packet to the N64, which must pick it up within 1 s."""
        self.send_cmd('U', DATATYPE, len(payload16), payload16)

    def poll(self):
        """Reads what is available; returns the list of complete (kind, id, payload) frames."""
        self.buf += self.t.read_available()
        frames = []
        while len(self.buf) >= 8:
            kind, pid = self.buf[:3], chr(self.buf[3])
            if kind not in (b'CMP', b'ERR', b'PKT'):
                self.buf = self.buf[1:]  # resync
                continue
            length = struct.unpack('>I', self.buf[4:8])[0]
            if len(self.buf) < 8 + length:
                break
            frames.append((kind.decode(), pid, self.buf[8:8 + length]))
            self.buf = self.buf[8 + length:]
        return frames

    def identify(self, timeout=1.0):
        self.send_cmd('v')
        end = time.time() + timeout
        while time.time() < end:
            for kind, pid, payload in self.poll():
                if kind == 'CMP' and pid == 'v':
                    return payload[:4] == b'SCv2'
            time.sleep(0.01)
        return False


class RomSender:
    """Hands packets to the ROM one at a time, so none get lost.

    The SC64 holds a packet for the N64 for 1 s; if the ROM has not picked it up by then (loading
    screens, pause menu, console off) it drops it and reports a 'G' packet, without saying which
    packet that was. With only one packet in flight the answer is always clear: the 'G' means
    "send it again", no 'G' within DELIVERY_TIMEOUT means it arrived.

    Packets queued with a key replace a queued packet with the same key, so periodic packets
    (handshake, save requests) never pile up while the ROM is not listening.
    """

    def __init__(self, link):
        self.link = link
        self.queue = collections.deque()  # (packet, key)
        self.in_flight = None
        self.sent_at = 0.0

    def put(self, packet, key=None):
        assert len(packet) == 16
        if key is not None:
            if self.in_flight is not None and self.in_flight[1] == key:
                return
            for i, (_, queued_key) in enumerate(self.queue):
                if queued_key == key:
                    self.queue[i] = (packet, key)
                    return
        self.queue.append((packet, key))

    def pending(self, key):
        return (self.in_flight is not None and self.in_flight[1] == key) or any(k == key for _, k in self.queue)

    def flushed(self):
        """The SC64 dropped the packet in flight: send it again first."""
        if self.in_flight is not None:
            self.queue.appendleft(self.in_flight)
            self.in_flight = None

    def clear(self):
        self.queue.clear()
        self.in_flight = None

    def tick(self, now):
        if self.in_flight is not None and now - self.sent_at >= DELIVERY_TIMEOUT:
            self.in_flight = None
        if self.in_flight is None and self.queue:
            self.in_flight = self.queue.popleft()
            self.link.send_to_n64(self.in_flight[0])
            self.sent_at = now


# ---------------------------------------------------------------- RAM mirror

class Memory:
    def __init__(self, payload):
        self.payload = payload
        self.save = bytearray(SAVE_CONTEXT_SIZE)
        self.in_game = False
        # (scene, word, flag) from item-sent packets this session: the game copies the current scene's
        # chest and collectible flags into the save context only when the scene is left
        self.found_flags = set()
        self.extra = {}              # address -> bytes served besides the game (the tracker's hidden checks)
        # (event word, bit, quest bit): song checks the ROM marks only by the song (the spoiler log
        # says which); the event flag the pack looks for is set once the save has that song
        self.song_events = []

    def clear_save(self):
        self.save = bytearray(SAVE_CONTEXT_SIZE)
        self.in_game = False
        self.found_flags.clear()

    def apply_found_flags(self):
        quest = int.from_bytes(self.save[QUEST_ITEMS:QUEST_ITEMS + 4], 'big')
        for word, bit, song in self.song_events:
            if quest >> song & 1:
                off = EVENT_FLAGS + 2 * word
                value = int.from_bytes(self.save[off:off + 2], 'big') | (1 << bit)
                self.save[off:off + 2] = value.to_bytes(2, 'big')
        for scene, word, flag in self.found_flags:
            off = SCENE_FLAGS - SAVE_CONTEXT + scene * SCENE_FLAGS_SIZE + word
            word = int.from_bytes(self.save[off:off + 4], 'big') | (1 << flag)
            self.save[off:off + 4] = word.to_bytes(4, 'big')

    def read(self, address, length):
        out = bytearray(length)
        blocks = [(SAVE_CONTEXT, self.save if self.in_game else None), (PAYLOAD_RAM, self.payload)]
        for base, data in blocks + list(self.extra.items()):
            if data is None:
                continue
            start = max(address, base)
            end = min(address + length, base + len(data))
            if start < end:
                out[start - address:end - address] = data[start - base:end - base]
        return bytes(out)


# ---------------------------------------------------------------- PopTracker side

class PopTrackerClient:
    """Client side of PopTracker's Lua connector: 4-byte big-endian length, then JSON."""

    def __init__(self, memory, bridge):
        self.memory = memory
        self.bridge = bridge
        self.sock = None
        self.buf = b''
        self.last_attempt = 0.0

    def connect_if_needed(self):
        if self.sock or time.time() - self.last_attempt < RECONNECT_INTERVAL:
            return
        self.last_attempt = time.time()
        try:
            self.sock = socket.create_connection((POPTRACKER_HOST, POPTRACKER_PORT), timeout=1)
            self.sock.setblocking(False)
            self.buf = b''
            self.bridge.status('poptracker', 'connected')
            self.bridge.log('connected to PopTracker')
        except OSError:
            self.sock = None

    def close(self, why=None):
        if self.sock:
            self.sock.close()
            self.sock = None
            self.bridge.status('poptracker', 'waiting')
            if why:
                self.bridge.log(f'PopTracker connection closed ({why}), retrying')

    def send(self, obj):
        body = json.dumps(obj).encode()
        try:
            self.sock.sendall(struct.pack('>I', len(body)) + body)
        except OSError as e:
            self.close(e)

    def poll(self):
        if not self.sock:
            return
        try:
            readable, _, _ = select.select([self.sock], [], [], 0)
            if not readable:
                return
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
                self.bridge.log(f'bad message from PopTracker: {e}')

    def handle(self, req):
        mtype = req.get('type')
        reply = {'type': mtype, 'message': '', 'stamp': int(time.time())}
        for key in ('id', 'address', 'value', 'domain'):
            if key in req:
                reply[key] = req[key]
        if mtype == MSG_READ_BLOCK:
            reply['block'] = base64.b64encode(self.memory.read(int(req['address']), int(req['value']))).decode()
        elif mtype == MSG_GET_EMULATOR_CORE_ID:
            reply['value'] = 0x010000
            reply['message'] = 'N64'
        self.send(reply)


# ---------------------------------------------------------------- packet text

def describe(data):
    if data[:4] == b'OoTR':
        major, minor, patch, branch, supp = data[5:10]
        return (f'ROM connected: randomizer {major}.{minor}.{patch} (branch {branch}, supplementary {supp}), '
                f'player {data[10]}, protocol v{data[4]}')
    if data[:1] == b'\x03':
        key = data[1:9]
        item = (data[9] << 8) | data[10]
        return f'item found: scene 0x{key[0]:02X}, type {key[1]}, flag 0x{int.from_bytes(key[4:8], "big"):X}, item 0x{item:04X}, player {data[11]}'
    return f'packet 0x{data[0]:02X} ({len(data)} bytes)'


# ---------------------------------------------------------------- bridge

class BridgeExtension:
    """Base for add-ons that use the bridge's link to the ROM. Methods run on the bridge thread;
    send packets with bridge.send_to_rom(). Packet layouts: see ASM/c/everdrive.c."""

    progressive_items = False  # ask the ROM to use MW_PROGRESSIVE_ITEMS_STATE (handshake byte 4)

    def started(self, bridge): pass
    def tick(self, now): pass
    def rom_connected(self, hello): pass  # the ROM's 16-byte "OoTR" handshake reply
    def rom_disconnected(self): pass
    def file_select(self, name): pass  # 8-byte file name, in the game's character encoding
    def save_loaded(self, save, first): pass  # complete save context; first is True on file load
    def item_found(self, key, kind, target_world): pass
    def item_received(self): pass  # the ROM gave the player an item sent with packet 0x02
    def rom_packet(self, data): pass  # any other packet
    def stopped(self): pass


class Bridge:
    """Runs the bridge loop in a background thread and reports through two callbacks.

    on_log(text, verbose) is called for log lines; on_status(key, value) for status changes, with keys
    'sc64' (disconnected/connected/error), 'rom' (waiting/connected), 'game' (none/file select/in game)
    and 'poptracker' (off/waiting/connected). Callbacks run on the bridge thread.
    """

    def __init__(self, rom_path, port, on_log=None, on_status=None, extensions=(), hide_excluded=False, hide_junk=False,
                 spoiler_path=None, hide_barren=False):
        self.rom_path = rom_path
        self.hide_excluded = hide_excluded
        self.hide_junk = hide_junk
        self.hide_barren = hide_barren
        self.spoiler_path = spoiler_path or None
        self._memory = None
        self._overrides_lock = threading.Lock()
        self.port = port
        self.extensions = list(extensions)
        self._sender = None
        self.on_log = on_log or (lambda text, verbose: None)
        self.on_status = on_status or (lambda key, value: None)
        self._stop = threading.Event()
        self._outgoing_items = queue.Queue()
        self.thread = None

    def log(self, text, verbose=False):
        self.on_log(text, verbose)

    def debug(self, text):
        self.log(text, verbose=True)

    def status(self, key, value):
        self.on_status(key, value)

    def start(self):
        self._stop.clear()
        self.thread = threading.Thread(target=self._run_safe, daemon=True)
        self.thread.start()

    def stop(self):
        self._stop.set()
        if self.thread and self.thread is not threading.current_thread():
            self.thread.join(timeout=3)

    def send_item(self, item_id):
        """Gives the player an item, the way a multiworld server would (packet 0x02). Thread-safe."""
        self._outgoing_items.put(item_id)

    def running(self):
        return self.thread is not None and self.thread.is_alive()

    def _run_safe(self):
        try:
            self.run()
        except BridgeError as e:
            self.log(f'error: {e}')
            self.status('sc64', 'error')
        except Exception as e:  # keep the GUI alive and tell the user
            self.log(f'unexpected error: {type(e).__name__}: {e}')
            self.status('sc64', 'error')
        finally:
            self.status('poptracker', 'off')
            self.status('rom', 'waiting')
            self.status('game', 'none')

    def run(self):
        memory = self._memory = Memory(load_payload(self.rom_path))
        self.log(f'loaded randomizer data from {os.path.basename(self.rom_path)}')
        self._update_overrides(memory, install=True)
        tracker = PopTrackerClient(memory, self)
        self.status('poptracker', 'waiting')

        link = SC64Link(self.port)
        try:
            if not link.reset():
                self.debug('no DSR response to the USB reset, continuing anyway')
            if not link.identify():
                raise BridgeError(f'no SummerCart64 answering on {self.port}')
            self.status('sc64', 'connected')
            self.log(f'SummerCart64 found on {self.port}; start the ROM on the console')
            self._loop(link, memory, tracker)
        finally:
            for ext in self.extensions:
                try:
                    ext.stopped()
                except Exception as e:
                    self.log(f'error while stopping {type(ext).__name__}: {e}')
            tracker.close()
            link.close()
            self.status('sc64', 'disconnected')

    def _check_rom(self, memory, hello):
        """Makes sure the ROM file matches the seed on the console, and finds the right one if not."""
        want = hello_identity(hello)
        if payload_identity(memory.payload) == want:
            return
        name = os.path.basename(self.rom_path)
        self.log(f'the console runs a different seed than {name}; looking for the right ROM file...')
        path, payload = find_matching_rom(os.path.dirname(os.path.abspath(self.rom_path)), want, skip=self.rom_path)
        if path is None:
            self.log(f'no ROM file for this seed (player {want[0]}) next to {name}; '
                     'the tracker may show wrong settings. Pick the right ROM and start again.')
            self.status('rom_file', 'mismatch')
            return
        memory.payload = payload
        self.rom_path = path
        self.log(f'switched to {os.path.basename(path)}')
        self.status('rom_file', path)
        self._update_overrides(memory)

    def set_spoiler(self, path):
        """Uses another spoiler log (None: the one next to the ROM) and updates the tracker. Thread-safe."""
        self.spoiler_path = path or None
        if self._memory is not None:
            self._update_overrides(self._memory)

    def set_hiding(self, excluded, junk, barren=False):
        """Changes which checks the tracker hides, at once. Thread-safe."""
        self.hide_excluded, self.hide_junk, self.hide_barren = excluded, junk, barren
        if self._memory is not None:
            self._update_overrides(self._memory)

    def _update_overrides(self, memory, install=False):
        """Tells the PopTracker pack which checks to hide (sc64_tracker_overrides.py): through a memory
        block its Lua script watches, so it changes live. install: first make sure the pack's overrides
        that let it hide checks are there."""
        with self._overrides_lock:
            try:
                if install and (self.hide_excluded or self.hide_junk or self.hide_barren):
                    sc64_tracker_overrides.install(log=self.log)
                player, file_hash = payload_identity(memory.payload)
                memory.extra[sc64_tracker_overrides.VISIBILITY_ADDRESS] = sc64_tracker_overrides.visibility_block(
                    self.rom_path, player or 1, excluded=self.hide_excluded, junk=self.hide_junk, log=self.log,
                    spoiler_file=self.spoiler_path, file_hash=file_hash, barren=self.hide_barren)
                spoiler = sc64_tracker_overrides.load_spoiler_for(self.rom_path, self.spoiler_path, file_hash,
                                                                  log=lambda text: None)
                memory.song_events = sc64_tracker_overrides.song_check_events(spoiler, player or 1) if spoiler else []
                # the pack's options (bridge, trials, shuffles, tricks) for this seed, set once by its Lua
                options = sc64_tracker_overrides.settings_block(spoiler, player or 1, log=self.log)
                if options:
                    memory.extra[sc64_tracker_overrides.SETTINGS_ADDRESS] = options
                else:
                    memory.extra.pop(sc64_tracker_overrides.SETTINGS_ADDRESS, None)
                memory.apply_found_flags()
            except OSError as e:
                self.log(f'cannot write the PopTracker overrides: {e}')

    def send_to_rom(self, packet, key=None):
        """Queues a 16-byte packet for the ROM. Call from the bridge thread (extensions do)."""
        self._sender.put(packet, key)

    def _loop(self, link, memory, tracker):
        state = 'init'
        next_save_request = None
        save_request_unsupported = False
        save_request_supported = False   # known from the ROM's handshake
        last_save_request = 0.0
        segments_seen = set()
        self._sender = sender = RomSender(link)
        for ext in self.extensions:
            ext.started(self)

        while not self._stop.is_set():
            now = time.time()
            tracker.connect_if_needed()
            tracker.poll()
            for ext in self.extensions:
                ext.tick(now)

            if state == 'init':
                sender.put(HELLO_PACKET, key='hello')
            elif memory.in_game and not save_request_unsupported:
                if next_save_request is None:
                    next_save_request = now + SAVE_REQUEST_INTERVAL
                elif now >= next_save_request:
                    sender.put(REQUEST_SAVE_PACKET, key='save')
                    last_save_request = now
                    self.debug('requested save')
                    segments_seen = set()
                    next_save_request = now + SAVE_REQUEST_INTERVAL

            try:
                item_id = self._outgoing_items.get_nowait()
            except queue.Empty:
                item_id = None
            if item_id is not None:
                if state == 'mw' and memory.in_game:
                    sender.put(bytes([0x02, item_id >> 8, item_id & 0xFF]) + bytes(13))
                    self.log(f'sent item 0x{item_id:04X} to the console')
                else:
                    self.log('cannot send an item now: load a file on the console first')

            sender.tick(now)
            frames = link.poll()
            if not frames:
                time.sleep(0.01)
                continue
            for kind, pid, payload in frames:
                if kind == 'PKT' and pid == 'U':
                    if payload[0] != DATATYPE:
                        continue
                    data = payload[4:4 + int.from_bytes(payload[1:4], 'big')]
                    if not data:
                        continue
                    if data[:4] == b'OoTR':
                        self.log(describe(data))
                        self._check_rom(memory, data)
                        save_request_supported = data[8] in SAVE_REQUEST_BRANCHES
                        if save_request_supported:
                            save_request_unsupported = False
                        sender.clear()
                        progressive = int(any(ext.progressive_items for ext in self.extensions))
                        sender.put(b'MW' + bytes([PROTOCOL_VERSION, 1, progressive]) + bytes(11), key='hello')
                        state = 'mw'
                        self.status('rom', 'connected')
                        for ext in self.extensions:
                            ext.rom_connected(data[:16])
                    elif data == RESET_PACKET:
                        if (state == 'mw' and memory.in_game and not save_request_supported
                                and not save_request_unsupported
                                and time.time() - last_save_request < SAVE_REQUEST_RESET_WINDOW):
                            # a ROM without packet 0x10 resets the protocol when it sees one
                            save_request_unsupported = True
                            self.log('this ROM cannot send its save on request; tracking updates on file load only')
                        else:
                            self.debug('the ROM reset the protocol; connecting again')
                        state = 'init'
                        sender.clear()
                        self.status('rom', 'waiting')
                        for ext in self.extensions:
                            ext.rom_disconnected()
                    elif data[0] == 0x00:
                        pass  # ping
                    elif data[0] == 0x01 and len(data) == 16:
                        if memory.in_game:
                            self.log('back at file select')
                        memory.clear_save()
                        next_save_request = None
                        self.status('game', 'file select')
                        for ext in self.extensions:
                            ext.file_select(bytes(data[1:9]))
                    elif data[0] == 0x02:
                        memory.save[0:200] = data[1:201]
                        segments_seen = {'state'}
                    elif data[0] == 0x06 and len(data) >= 2:
                        seg = data[1]
                        start = 200 + seg * 500
                        chunk = data[2:502]
                        memory.save[start:start + len(chunk)] = chunk[:max(0, SAVE_CONTEXT_SIZE - start)]
                        segments_seen.add(seg)
                        if seg == 9:
                            missing = [x for x in ['state'] + list(range(10)) if x not in segments_seen]
                            self.debug('save received' + (f', MISSING parts: {missing}' if missing else ''))
                            first = not memory.in_game
                            if first:
                                self.log('file loaded, tracking')
                                self.status('game', 'in game')
                            memory.in_game = True
                            memory.apply_found_flags()
                            if not missing:
                                for ext in self.extensions:
                                    ext.save_loaded(bytes(memory.save), first)
                    elif data[0] == 0x03:
                        self.log(describe(data))
                        scene, ltype, flag = data[1], data[2], int.from_bytes(data[5:9], 'big')
                        word = FOUND_FLAG_WORDS.get(ltype)
                        if word is not None and flag < 32 and scene < SCENE_COUNT:
                            memory.found_flags.add((scene, word, flag))
                            memory.apply_found_flags()
                        next_save_request = time.time() + SAVE_REQUEST_AFTER_ITEM
                        for ext in self.extensions:
                            ext.item_found(int.from_bytes(data[1:9], 'big'), int.from_bytes(data[9:11], 'big'), data[11])
                    elif data[0] == 0x04:
                        self.log('the console gave the received item to the player')
                        next_save_request = time.time() + SAVE_REQUEST_AFTER_ITEM
                        for ext in self.extensions:
                            ext.item_received()
                    else:
                        self.debug(describe(data))
                        for ext in self.extensions:
                            ext.rom_packet(bytes(data))
                elif kind == 'PKT' and pid == 'G':
                    self.debug('the console did not pick up a packet within 1 s, sending it again')
                    sender.flushed()
                elif kind == 'ERR':
                    self.log(f'SC64 refused command {pid!r}: {payload.hex()}')
                elif kind == 'PKT':
                    self.debug(f'SC64 packet {pid!r} ({len(payload)} bytes)')
