"""Checks the bench tests themselves, with no hardware:  python -m unittest test_offline

Each fault in sim.py must be caught by the right test with the right message.
"""
import contextlib
import io
import random
import struct
import unittest

import bus as busmod
import meb
import meb_test
import read_bms
from canbridge import Canbridge, MEB_BUS
from meb import Frame
from sim import FAULTS, SimBus


def run(test, fault="good", *args):
    """(exit code, output, the simulated bus)"""
    b = SimBus(fault)
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        code = meb_test.main([test, *args], bus=b)
    return code, out.getvalue(), b


class Faults(unittest.TestCase):
    def expect(self, code, text, test, fault="good", *args):
        got, out, b = run(test, fault, *args)
        self.assertIn(text, out)
        self.assertEqual(got, code, out)
        if test != "balance":
            self.assertFalse(b.ever_on, "switched balancing on outside the balance test")
            self.assertFalse(any(meb.switches_on(i, e, d) for _, i, e, d in b.sent))
        return out

    METER = ["--meter", "44.186", "44.210", "44.234", "44.258"]

    def test_good_board(self):
        out = self.expect(0, "PASS  bridge", "auto", "good", *self.METER)
        self.assertIn("48 cells read", out)
        self.assertIn("agree on all 52 values", out)
        self.assertNotIn("FAIL", out)
        self.assertNotIn("WARN", out)

    def test_good_board_at_second_address(self):
        self.expect(0, "4 CMUs found (numbers 5, 6, 7, 8)", "auto", "second", *self.METER)

    # waking
    def test_wakes_on_balance_frames(self):
        out = self.expect(0, "canbridge needs no change", "auto", "wake-off")
        self.assertIn("keeps talking", out)

    def test_needs_balance_frames_to_stay_awake(self):
        out = self.expect(0, "goes quiet when they stop", "auto", "wake-keep")
        self.assertIn("48 cells read", out)

    def test_wakes_only_on_0ba(self):
        self.expect(1, "IT NEEDS CHANGING", "auto", "wake-0ba")

    def test_silent_but_acking(self):
        self.expect(1, "Something IS acknowledging", "auto", "silent")

    def test_nothing_connected(self):
        self.expect(1, "not being acknowledged", "auto", "nobody")

    def test_garbled_bus(self):
        self.expect(1, "CAN-H/L aren't swapped", "listen", "noise")

    # decoding
    def test_ids_the_canbridge_ignores(self):
        self.expect(1, "IDs the canbridge ignores: 1B0", "auto", "wrong-ids")

    def test_no_temperatures(self):
        self.expect(1, "No temperatures in the range", "auto", "no-temps")

    def test_module_missing(self):
        self.expect(1, "Expected 4 CMUs, found 3", "auto", "three")

    def test_eight_cell_modules(self):
        self.expect(1, "look like 8-cell modules", "decode", "8s")
        self.expect(1, "never went alive", "bridge", "8s")

    def test_bad_cell(self):
        self.expect(1, "CMU 3 cell 7 reads 1800 mV", "decode", "bad-cell")

    def test_too_slow(self):
        self.expect(1, "the canbridge allows 3000", "decode", "slow")

    def test_meter(self):
        self.expect(1, "differ from the meter", "decode", "good", "--meter", "44.2", "44.2", "43.5", "44.2")
        self.expect(1, "3 meter readings for 4", "decode", "good", "--meter", "44.2", "44.2", "44.2")

    def test_meter_wrong_order(self):
        b = {(0, i): 3500 for i in range(12)}
        FAULTS["_low"] = dict(bad=b)
        try:
            self.expect(0, "different order", "decode", "_low", "--meter", "44.21", "42.0", "44.23", "44.26")
        finally:
            del FAULTS["_low"]

    # running the canbridge
    def test_flicker(self):
        self.expect(1, "dropped out", "bridge", "flicker")

    def test_dropout(self):
        out = self.expect(0, "Recovered", "dropout", "dropout")
        self.assertIn("It stopped sending to Zombie", out)

    def test_startup_clean(self):
        out = self.expect(0, "No false temperature", "startup", "startup")
        self.assertRegex(out, r"real readings: [1-9]\d* cells")

    def test_startup_false_temperature(self):
        out = self.expect(1, "accepted a false temperature", "startup", "startup-87")
        self.assertIn("told 0 A discharge", out)

    def test_startup_false_voltage(self):
        self.expect(1, "accepted a false cell voltage", "startup", "startup-cells")

    # balancing
    def test_balance_needs_yes(self):
        code, _, b = run("balance")
        self.assertEqual(code, 2)
        self.assertEqual(b.sent, [])

    def check_off(self, b):
        self.assertFalse(any(b.on.values()), "a cell was left bleeding")

    def test_balance_good(self):
        for cell, want in (("2:5", (1, 4)), ("4:12", (3, 11)), ("1:1", (0, 0)), ("3:9", (2, 8))):
            _, out, b = run("balance", "good", "--yes", "--cell", cell)
            self.assertIn("The right cell bled", out)
            self.assertEqual([k for k in b.on if b.on[k]], [])
            on = {(i, d) for _, i, e, d in b.sent if meb.switches_on(i, e, d)}
            self.assertEqual(on, {f for f in meb.balance_frames(want[0], [want[1]]) if 8 in f[1]})

    def test_balance_second_board(self):
        code, out, b = run("balance", "second", "--yes", "--cell", "7:3")
        self.assertIn("The right cell bled", out)
        self.assertEqual(code, 0)
        self.check_off(b)

    def test_balance_wrong_cell(self):
        code, out, b = run("balance", "bal-wrong", "--yes")
        self.assertIn("The WRONG cell moved", out)
        self.assertEqual(code, 1)
        self.check_off(b)

    def test_balance_nothing_happens(self):
        code, out, b = run("balance", "bal-none", "--yes")
        self.assertIn("No clear sign", out)
        self.assertEqual(code, 1)
        self.check_off(b)

    def test_balance_status_only(self):
        code, out, b = run("balance", "bal-blind", "--yes")
        self.assertIn("status changed", out)
        self.assertEqual(code, 0)

    def test_balance_bus_lost(self):
        code, out, b = run("balance", "bal-lost", "--yes")
        self.assertIn("Lost the board", out)
        self.assertIn("NOT ACKNOWLEDGED", out)
        self.assertEqual(code, 1)

    def test_balance_refuses(self):
        for cell in ("3:7", "6:1", "1:13", "x"):     # 1.8 V cell, absent CMU, no such cell, nonsense
            code, out, b = run("balance", "bad-cell", "--yes", "--cell", cell)
            self.assertEqual(code, 1, out)
            self.assertFalse(b.ever_on, cell)

    def test_guard(self):
        with self.assertRaises(busmod.BusError):
            SimBus().send(*meb.balance_frames(0, [0])[0], True)


class Reader(unittest.TestCase):
    """The plug-in-and-read screen."""

    def read(self, fault):
        b = SimBus(fault)
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            bad, lines = read_bms.session(b, once=True, real_time=False)
        self.assertFalse(b.ever_on)
        return bad, "\n".join(lines), b

    def test_good_only_listens(self):
        for fault in ("good", "second"):
            bad, text, b = self.read(fault)
            self.assertEqual(bad, [])
            self.assertIn("DATA OK: 1 board, 4 modules, 48 cells, 4 temperatures", text)
            self.assertIn("canbridge code reads the same", text)
            self.assertIn("44.18 V", text)
            self.assertEqual(b.sent, [])

    def test_two_boards(self):
        bad, text, _ = self.read("two")
        self.assertEqual(bad, [])
        self.assertIn("BOARD 1C0: modules 1-4, 12-cell type, 0Z1140F BE1d", text)
        self.assertIn("BOARD 1D0: modules 5-8, 12-cell", text)
        self.assertIn("DATA OK: 2 boards, 8 modules, 96 cells, 8 temperatures", text)

    def test_two_boards_module_missing(self):
        o = meb_test.Observer()
        o.feed(f for f in SimBus("two").poll(3) if meb.cmu_of(f) != 6)
        self.assertIn("Board 1D0: nothing from module 7", read_bms.judge(o)[0])

    def test_other_boards(self):
        for fault, board, count, cant in (
                ("12s-1b0", "1B0: modules 9-12, 12-cell", "1 board, 4 modules, 48 cells, 4 temp", "address 1B0"),
                ("8s-marked", "1C0: modules 1-4, 8-cell", "1 board, 4 modules, 32 cells, 4 temp", "8-cell"),
                ("8s-short", "1C0: modules 1-4, 8-cell", "1 board, 4 modules, 32 cells, 4 temp", "8-cell"),
                ("8s-pack", "1B0: modules 9-12, 8-cell", "3 boards, 12 modules, 96 cells, 12 temp", "address 1B0, 8-cell"),
                ("single", "1B0: module 9, 12-cell", "1 board, 1 module, 12 cells, 1 temperature", "address 1B0"),
                ("12s-pack", "1B0: module 9, 12-cell", "3 boards, 9 modules, 108 cells, 9 temp", "address 1B0")):
            bad, text, b = self.read(fault)
            self.assertEqual(bad, [], fault)
            self.assertIn("BOARD " + board, text)
            self.assertIn("DATA OK: " + count, text)
            self.assertIn(f"can't use this board yet ({cant})", text)
            self.assertNotIn("reads the same", text)
            self.assertEqual("WARNING: use this board only on 8-cell" in text, fault.startswith("8s"))
            self.assertEqual(b.sent, [])

    def test_missing_module_on_other_boards(self):
        o = meb_test.Observer()
        o.feed(f for f in SimBus("8s-pack").poll(3) if meb.cmu_of(f) != -2)
        self.assertEqual(read_bms.judge(o)[0], ["Board 1B0: nothing from module 11"])

    def test_dead_cell_on_eight_cell_board(self):
        o = meb_test.Observer()
        o.feed(f for f in SimBus("8s-short").poll(3) if f.id != 0x1C5)
        self.assertEqual(read_bms.judge(o)[0], ["Module 2: no reading from cell 5, 6, 7, 8"])

    def test_real_eight_cell_frames(self):
        o = meb_test.Observer()       # from the 2026-12-07 bench log
        o.feed([Frame(0, 0x1C1, False, bytes.fromhex("c4f8ffffffffffff")),
                Frame(0, 0x1C2, False, bytes.fromhex("9cd8fffddffffdff")),
                Frame(0, 0x1C0, False, bytes.fromhex("2df8ffffffffffff"))])
        self.assertEqual(read_bms.board_lines(o)[0], "  BOARD 1C0: module 1, 8-cell type")

    def test_bare_board(self):
        bad, text, _ = self.read("bare")
        self.assertEqual(bad, ["Modules 1-4: no cell voltages. Normal if no modules are plugged in"])
        self.assertIn("BOARD 1C0: modules 1-4, 12-cell type", text)
        self.assertNotIn("reads the same", text)
        bad, text, _ = self.read("8s-bare")       # also what an 8-cell board on 12-cell modules shows
        self.assertIn("SWITCH OFF", bad[1])

    def test_only_status_frames_is_not_ok(self):
        o = meb_test.Observer()                   # the first moment after a real board powers up
        o.feed([Frame(0, 0x16A95471, True, bytes(8)), Frame(0, 0x1B3, False, bytes(8))])
        self.assertEqual(read_bms.judge(o)[0], ["No data from the BMS board"])

    def test_board_names(self):
        n = read_bms.Names()
        def say(*hexes):                          # real frames, from the board at 0x1B0
            n.feed(Frame(0, 0x1A555460, True, bytes.fromhex(h)) for h in hexes)
        say("0000000000000000", "0134304245f30000", "82313030306b0000", "8342453162ba0000")
        self.assertEqual(n.get(-1), "")
        say("80305a3131930000")
        self.assertEqual(n.get(-1), "0Z1140BE BE1b")
        say("00305a3131c30000")                   # swapped for another board
        self.assertEqual(n.get(-1), "")
        say("0134304b20680000", "8342453565a00000")
        self.assertEqual(n.get(-1), "0Z1140K BE5e")
        n.keep([0])
        self.assertEqual(n.get(-1), "")

    def test_wakes_board(self):
        for fault in ("wake-off", "wake-keep"):
            bad, text, _ = self.read(fault)
            self.assertIn("DATA OK", text, fault)

    def test_problems(self):
        for fault, want in (("three", "nothing from module 4"), ("clash", "same address"), ("bad-cell", "Module 3 cell 7: 1.800 V"), ("8s", "no reading"),
                            ("no-temps", "no temperature"), ("wrong-ids", "Modules 1-4: no cell voltages"),
                            ("nobody", "Nothing is answering"), ("silent", "The board is answering")):
            bad, text, _ = self.read(fault)
            self.assertTrue(bad, fault)
            self.assertIn(want, text, fault)
            self.assertNotIn("DATA OK", text, fault)


class AgainstCanbridge(unittest.TestCase):
    """The Python protocol code against the real C code."""

    def test_random_frames_decode_the_same(self):
        rnd = random.Random(1)
        for _ in range(300):
            o = meb_test.Observer()
            for fid in range(0x1C0, 0x1E0):
                o.feed([Frame(0, fid, False, rnd.randbytes(8))])
            for fid in range(meb.T_FIRST, meb.T_LAST + 1):
                o.feed([Frame(0, fid, True, rnd.randbytes(8))])
            n, bad = meb_test.c_vs_python(o)
            self.assertEqual((n, bad), (96 + 8, []))

    def canbridge_commands(self, cells):
        """One full round of the real canbridge's balance commands."""
        cb = Canbridge()
        for c in range(8):
            for g in range(3):
                d = meb.encode_cells([cells.get((c, g * 4 + i), 3800) - 1000 for i in range(4)])
                cb.rx(Frame(0, 0x1C0 + c * 4 + g, False, d), 1000)
            cb.rx(Frame(0, meb.T_FIRST + c, True, meb.encode_temp(20)), 1000)
        got = {}
        for k in range(8):
            for b, fid, ext, d in cb.task(1000 + k, balance=True):
                if b == MEB_BUS:
                    self.assertTrue(ext)
                    got[fid] = d
        return got

    def test_balance_commands_match(self):
        on = {(0, 0), (1, 7), (2, 8), (4, 3), (5, 11), (7, 5)}
        got = self.canbridge_commands({k: 3900 for k in on})
        want = dict(f for c in range(8) for f in meb.balance_frames(c, [i for k, i in on if k == c]))
        self.assertEqual(got, want)

    def test_canbridge_needs_both_boards(self):
        cb = Canbridge()
        for f in SimBus().poll(1):
            cb.rx(f, 1000)
        self.assertFalse(cb.alive(1000))


class FakeSerial:
    """Stands in for the COM port; answers like firmware/main/main.c."""

    def __init__(self, *_):
        self.rx = bytearray(b"ets Jun  8 2016\xF1\x55boot noise")
        self.tx = bytearray()
        self.dtr = self.rts = None

    def open(self):
        self.reset_lines = (self.dtr, self.rts)

    def close(self): pass
    def set_buffer_size(self, **_): pass

    def read(self, n):
        n = min(n, 7)                           # dribble, to exercise split messages
        d, self.rx = bytes(self.rx[:n]), self.rx[n:]
        return d

    def write(self, d):
        self.tx += d
        if d.endswith(b"\xF1\x09"):
            self.rx += b"\xF1\x09\xDE\xAD"
        elif d == b"\xF1\x01":
            self.rx += b"\xF1\x01" + struct.pack("<I", 0xFFFFFF00)
        elif d == b"\xF1\x40":
            body = struct.pack("<BBBIHHIIIIIIIH", 2, 0, 3, 500000, 128, 1, 5, 6, 7, 8, 9, 10, 11, 1)
            self.rx += b"\xF1\x40" + bytes([len(body)]) + body


class Protocol(unittest.TestCase):
    def setUp(self):
        import serial
        self.real, serial.Serial = serial.Serial, FakeSerial
        self.addCleanup(setattr, serial, "Serial", self.real)
        self.b = busmod.LilyGo("COMx")

    def test_opens_without_resetting_the_board(self):
        self.assertEqual(self.b.s.reset_lines, (False, False))

    def test_frames(self):
        s = self.b.s
        # data full of 0xF1, and the 32-bit microsecond clock wrapping between frames
        s.rx += b"\xF1\x00" + struct.pack("<II", 0xFFFFFFF0, 0x1C0) + b"\x08" + b"\xF1" * 8
        s.rx += b"\xF1\x00" + struct.pack("<II", 0x10, 0x9A5555F4) + b"\x08" + bytes(range(8))
        s.rx += b"\xF1\x00" + struct.pack("<II", 0x20, 0x123) + b"\x00"
        f = self.b.poll(0.2)
        self.assertEqual([(x.id, x.ext, x.data) for x in f],
                         [(0x1C0, False, b"\xF1" * 8), (0x1A5555F4, True, bytes(range(8))), (0x123, False, b"")])
        self.assertAlmostEqual(f[1].t - f[0].t, 0x20 / 1e6)

    def test_status(self):
        st = self.b.status()
        self.assertEqual((st["state_name"], st["tx_pending"], st["bus_errors"], st["tx_ok"], st["safety_stops"], st["build"]),
                         ("error-passive", 3, 5, 8, 11, 1))

    def test_send(self):
        self.b.s.tx.clear()
        self.b.send(0x1A555412, bytes(8), True)
        self.assertEqual(bytes(self.b.s.tx), b"\xF1\x00" + struct.pack("<I", 0x9A555412) + b"\x00\x08" + bytes(9))


if __name__ == "__main__":
    unittest.main()
