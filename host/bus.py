"""Connection to the CAN bus: the real LilyGo adapter over USB. (sim.py has the fake one.)"""
import struct
import time
from pathlib import Path

import meb
from meb import Frame

STATES = {0: "active", 1: "warning", 2: "error-passive", 3: "bus-off", 0xFF: "not running"}


class BusError(Exception):
    pass


class Bus:
    """Shared by the real and simulated adapters: logging and the balance guard."""
    log = None
    allow_balance = False        # only the balance test sets this

    def open_log(self, path):
        Path(path).parent.mkdir(parents=True, exist_ok=True)
        self.log = open(path, "w", newline="\n")
        self.log.write("Time Stamp,ID,Extended,Dir,Bus,LEN,D1,D2,D3,D4,D5,D6,D7,D8\n")

    def _log(self, f, direction):
        if self.log:
            d = [f"{x:02X}" for x in f.data] + ["00"] * (8 - len(f.data))
            self.log.write(f"{int(f.t * 1e6)},{f.id:08X},{str(bool(f.ext)).lower()},{direction},0,"
                           f"{len(f.data)},{','.join(d)},\n")

    def send(self, fid, data, ext):
        if meb.switches_on(fid, ext, data) and not self.allow_balance:
            raise BusError(f"refused: {fid:X} would switch balancing on")
        self._log(Frame(self.clock(), fid, ext, bytes(data)), "Tx")
        self._send(fid, bytes(data), ext)

    def all_off(self, cmus=range(8), repeat=3):
        for _ in range(repeat):
            for c in cmus:
                for fid, d in meb.balance_frames(c):
                    self.send(fid, d, True)
                self.poll(0.02)

    def reset(self):
        """Restart the CAN controller: clears counters' backlog and stuck frames."""
        self.set_bus(listen_only=True)
        self.set_bus(listen_only=False)

    def close(self):
        if self.log:
            self.log.close()
            self.log = None


class LilyGo(Bus):
    FIXED = {1: 4, 6: 10, 7: 6, 9: 2, 12: 1, 13: 15}
    USB_IDS = {0x1A86, 0x10C4, 0x0403}           # CH340/CH9102, CP210x, FTDI

    def __init__(self, port=None, bitrate=500000):
        import serial
        self.bitrate = bitrate
        port = port or self.find_port()
        self.port = port
        s = serial.Serial()
        s.port, s.baudrate, s.timeout = port, 1000000, 0
        s.dtr = s.rts = False                    # these reset the ESP32
        try:
            s.open()
        except serial.SerialException as e:
            raise BusError(f"cannot open {port}: {e}\n"
                           "Close SavvyCAN or any serial monitor; only one program can use the port.")
        try:
            s.set_buffer_size(rx_size=1 << 20)
        except Exception:
            pass
        self.s = s
        self.buf = bytearray()
        self.frames = []
        self.replies = {}
        self.ts_hi, self.ts_last = 0, None
        self.last_keepalive = 0.0
        self.offset = None                       # adapter seconds minus PC seconds
        self._handshake()

    @classmethod
    def find_port(cls):
        from serial.tools import list_ports
        ports = list(list_ports.comports())
        usb = [p for p in ports if p.vid in cls.USB_IDS]
        if len(usb) == 1:
            return usb[0].device
        listing = "\n".join(f"  {p.device}: {p.description}" for p in ports) or "  (none)"
        raise BusError(("Several USB serial ports" if usb else "No LilyGo found") +
                       f". Ports:\n{listing}\nPlug it in, or pick one with --port COMx.")

    def _handshake(self):
        end = time.monotonic() + 6
        while time.monotonic() < end:
            self.s.write(b"\xE7\xE7\xF1\x09")
            t = time.monotonic() + 0.5
            while time.monotonic() < t:
                self._read()
                if self.replies.pop(9, None) == b"\xDE\xAD":
                    before = time.monotonic()
                    r = self._ask(1)
                    self.offset = struct.unpack("<I", r)[0] / 1e6 - before
                    self.set_bus(False)
                    self.frames.clear()
                    return
        raise BusError(f"{self.port} opened, but nothing answered. Is the MEB adapter firmware flashed?")

    def _ask(self, op, timeout=1.5):
        self.replies.pop(op, None)
        end = time.monotonic() + timeout
        self.s.write(bytes([0xF1, op]))
        while time.monotonic() < end:
            self._read()
            if op in self.replies:
                return self.replies.pop(op)
        raise BusError(f"LilyGo stopped answering (command {op:#x})")

    def _read(self):
        import serial
        try:
            d = self.s.read(65536)
        except serial.SerialException as e:
            raise BusError(f"USB link lost: {e}")
        if not d:
            time.sleep(0.002)
            return
        self.buf += d
        b, i, n = self.buf, 0, len(self.buf)
        while i < n:
            if b[i] != 0xF1:
                i += 1
                continue
            if n - i < 2:
                break
            op = b[i + 1]
            if op == 0:
                if n - i < 11:
                    break
                ln = b[i + 10] & 0xF
                if ln > 8:
                    i += 1
                    continue
                if n - i < 11 + ln:
                    break
                ts, fid = struct.unpack_from("<II", b, i + 2)
                if self.ts_last is not None and ts < self.ts_last and self.ts_last - ts > 0x80000000:
                    self.ts_hi += 1 << 32
                self.ts_last = ts
                f = Frame((self.ts_hi + ts) / 1e6, fid & 0x1FFFFFFF, bool(fid >> 31),
                          bytes(b[i + 11:i + 11 + ln]))
                self.frames.append(f)
                self._log(f, "Rx")
                i += 11 + ln
            elif op in self.FIXED or op == 0x40:
                if op == 0x40:
                    if n - i < 3:
                        break
                    start, ln = i + 3, b[i + 2]
                else:
                    start, ln = i + 2, self.FIXED[op]
                if n < start + ln:
                    break
                self.replies[op] = bytes(b[start:start + ln])
                i = start + ln
            else:
                i += 1
        del self.buf[:i]

    # --- the interface the tests use ---
    def clock(self):
        return time.monotonic() + (self.offset or 0)

    def poll(self, seconds):
        """Frames received over the next `seconds`. Also keeps the LilyGo's balance
        safety stop from firing, so that only happens if this script really stops."""
        end = time.monotonic() + seconds
        while True:
            now = time.monotonic()
            if now - self.last_keepalive > 0.4:
                self.s.write(b"\xF1\x09")
                self.last_keepalive = now
            self._read()
            if time.monotonic() >= end:
                break
        out, self.frames = self.frames, []
        return out

    def _send(self, fid, data, ext):
        self.s.write(b"\xF1\x00" + struct.pack("<I", fid | (0x80000000 if ext else 0)) +
                     bytes([0, len(data)]) + data + b"\x00")

    def set_bus(self, listen_only):
        w = self.bitrate | 0xC0000000 | (0x20000000 if listen_only else 0)
        self.s.write(b"\xF1\x05" + struct.pack("<II", w, 0) + b"\x00")
        time.sleep(0.1)

    def status(self):
        r = self._ask(0x40)
        k = ("state", "listen_only", "tx_pending", "bitrate", "tec", "rec", "bus_errors", "rx_frames",
             "rx_drops", "tx_ok", "tx_fail", "tx_rejected", "safety_stops", "build")
        st = dict(zip(k, struct.unpack("<BBBIHHIIIIIIIH", r)))
        st["state_name"] = STATES.get(st["state"], f"?{st['state']}")
        return st

    def close(self):
        super().close()
        self.s.close()
