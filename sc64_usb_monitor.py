#!/usr/bin/env python3
"""Talks the randomizer's EverDrive protocol to a SummerCart64 over USB and prints what the ROM sends.

Usage: python3 sc64_usb_monitor.py [/dev/ttyUSB0]

Needs only the standard library (termios). Close SC64Manager / sc64deployer first:
only one program can hold the serial port.
"""
import fcntl
import os
import select
import struct
import sys
import termios
import time

DEFAULT_PORT = '/dev/ttyUSB0'
DATATYPE = 0x02  # raw binary, matches SC64_USB_DATATYPE in everdrive.c
PROTOCOL_VERSION = 1
RESET_PACKET = bytes([0x01]) + bytes(15)  # a file-select state packet never has an all-zero name

TIOCM_DTR = 0x002
TIOCM_DSR = 0x100


def open_port(path):
    fd = os.open(path, os.O_RDWR | os.O_NOCTTY)
    attrs = termios.tcgetattr(fd)
    attrs[0] = 0                                  # iflag
    attrs[1] = 0                                  # oflag
    attrs[2] = termios.CS8 | termios.CREAD | termios.CLOCAL
    attrs[3] = 0                                  # lflag
    attrs[4] = attrs[5] = termios.B115200          # ignored by the FT232H FIFO, but must be set
    attrs[6][termios.VMIN] = 0
    attrs[6][termios.VTIME] = 0
    termios.tcsetattr(fd, termios.TCSANOW, attrs)
    return fd


def modem_bits(fd):
    return struct.unpack('I', fcntl.ioctl(fd, termios.TIOCMGET, struct.pack('I', 0)))[0]


def set_dtr(fd, on):
    fcntl.ioctl(fd, termios.TIOCMBIS if on else termios.TIOCMBIC, struct.pack('I', TIOCM_DTR))


def wait_dsr(fd, want, timeout=1.0):
    end = time.time() + timeout
    while time.time() < end:
        if bool(modem_bits(fd) & TIOCM_DSR) == want:
            return True
        time.sleep(0.005)
    return False


def reset_link(fd):
    """SC64 USB reset handshake: DTR high, wait DSR high, purge, DTR low, wait DSR low."""
    set_dtr(fd, True)
    ok = wait_dsr(fd, True)
    termios.tcflush(fd, termios.TCIOFLUSH)
    set_dtr(fd, False)
    ok = wait_dsr(fd, False) and ok
    if not ok:
        print('warning: no DSR response to the reset handshake, continuing anyway')


class Reader:
    def __init__(self, fd):
        self.fd = fd
        self.buf = b''

    def _fill(self, timeout):
        r, _, _ = select.select([self.fd], [], [], timeout)
        if r:
            chunk = os.read(self.fd, 65536)
            if chunk:
                self.buf += chunk
                return True
        return False

    def packet(self, timeout=0.1):
        """Returns (kind, id, payload) for one CMP/ERR/PKT frame, or None on timeout."""
        end = time.time() + timeout
        while True:
            if len(self.buf) >= 8:
                kind, pid, length = self.buf[:3], chr(self.buf[3]), struct.unpack('>I', self.buf[4:8])[0]
                if kind not in (b'CMP', b'ERR', b'PKT'):
                    # resync: drop a byte
                    self.buf = self.buf[1:]
                    continue
                if len(self.buf) >= 8 + length:
                    payload = self.buf[8:8 + length]
                    self.buf = self.buf[8 + length:]
                    return kind.decode(), pid, payload
            left = end - time.time()
            if left <= 0 or not self._fill(left):
                if time.time() >= end:
                    return None


def send_cmd(fd, cmd, arg0=0, arg1=0, data=b''):
    os.write(fd, b'CMD' + cmd.encode() + struct.pack('>II', arg0, arg1) + data)


def send_to_n64(fd, payload16):
    """USB_WRITE ('U'): hands a 16-byte packet to the N64, which must pick it up within 1 s."""
    assert len(payload16) == 16
    send_cmd(fd, 'U', DATATYPE, len(payload16), payload16)


def describe(data):
    if not data:
        return 'empty'
    t = data[0]
    if data[:4] == b'OoTR':
        major, minor, patch, branch, supp = data[5:10]
        return (f'handshake reply: protocol v{data[4]}, rando {major}.{minor}.{patch} '
                f'(branch {branch}, supplementary {supp}), player {data[10]}, hash {data[11:16].hex()}')
    if t == 0x00 and len(data) == 16:
        return 'ping'
    if data == RESET_PACKET:
        return 'protocol reset'
    if t == 0x01 and len(data) == 16:
        name = bytes(data[1:9])
        return f'state: file select, file name bytes {name.hex()}'
    if t == 0x02:
        return f'state: in game, first {len(data) - 1} bytes of the save context'
    if t == 0x03:
        key = data[1:9].hex()
        item = (data[9] << 8) | data[10]
        return f'item sent: location key {key}, item 0x{item:04x}, player {data[11]}'
    if t == 0x04:
        return 'item received acknowledged'
    if t == 0x06:
        return f'save data segment {data[1]} ({len(data) - 2} bytes)'
    if len(data) == 19:
        return f'dungeon info: {data.hex()}'
    return f'unknown packet type 0x{t:02x}, {len(data)} bytes: {data[:32].hex()}'


def main():
    sys.stdout.reconfigure(line_buffering=True)
    PORT = sys.argv[1] if len(sys.argv) > 1 else DEFAULT_PORT
    fd = open_port(PORT)
    reader = Reader(fd)
    reset_link(fd)

    send_cmd(fd, 'v')
    p = reader.packet(1.0)
    if not p or p[0] != 'CMP' or p[2][:4] != b'SCv2':
        sys.exit(f'no SC64 answering on {PORT} (got {p!r})')
    print(f'SC64 found on {PORT}')

    state = 'init'
    last_hello = 0.0
    last_ping = time.time()
    print('waiting for the ROM (boot the randomized game on the console)...')
    while True:
        now = time.time()
        if state == 'init' and now - last_hello > 1.5:
            send_to_n64(fd, b'cmdt' + bytes(12))
            last_hello = now
        if state == 'mw' and now - last_ping > 5:
            send_to_n64(fd, bytes(16))  # ping
            last_ping = now

        p = reader.packet(0.1)
        if p is None:
            continue
        kind, pid, payload = p
        if kind == 'PKT' and pid == 'U':
            datatype = payload[0]
            length = int.from_bytes(payload[1:4], 'big')
            data = payload[4:4 + length]
            print(f'[{time.strftime("%H:%M:%S")}] {describe(data)}')
            if data[:4] == b'OoTR':
                # MW handshake: protocol version, send own items = 1 (needed for tracking), progressive items off
                send_to_n64(fd, b'MW' + bytes([PROTOCOL_VERSION, 1, 0]) + bytes(11))
                state = 'mw'
                print('  -> multiworld mode enabled, own items will be reported')
            elif data == RESET_PACKET:
                state = 'init'
                last_hello = 0.0
                print('  -> ROM reset the protocol, handshaking again')
            if datatype != DATATYPE:
                print(f'  (note: datatype 0x{datatype:02x})')
        elif kind == 'PKT' and pid == 'G':
            # Expected while no randomized ROM is running; only worth reporting once connected.
            if state == 'mw':
                print(f'[{time.strftime("%H:%M:%S")}] N64 did not pick up a packet within 1 s (data flushed)')
        elif kind == 'PKT':
            print(f'[{time.strftime("%H:%M:%S")}] SC64 packet {pid!r}, {len(payload)} bytes')
        elif kind == 'ERR':
            print(f'SC64 error for command {pid!r}: {payload.hex()}')


if __name__ == '__main__':
    try:
        main()
    except KeyboardInterrupt:
        pass
