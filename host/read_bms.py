"""Plug in and read: live data from any VW MEB slave boards, with a verdict.

Started by "Read BMS.bat". Waits for the LilyGo, waits for the board, then shows
its readings until the window is closed. It only listens; if the board is silent
it also sends the canbridge's "balancing off" message, which may wake it.

    python read_bms.py [--port COM3] [--once] [--sim [fault]]
"""
import argparse
import os
import sys
import time
from collections import namedtuple

import meb
from bus import BusError, LilyGo
from meb_test import LOGS, Observer, c_vs_python

WINDOW = 3.0              # judge the last 3 s of data: the canbridge's own timeout
LOW_MV, HIGH_MV = 2500, 4250
CLASH_RATE = 13           # a board sends each voltage ID 10 times a second


NOT_FITTED = 0xFFD        # what a board sends for a cell it has no input for

# block: the canbridge's CMU number // 4. modules: CMUs with cell inputs. missing: CMUs
# not heard. cells: which cells (0-11) each module has.
Board = namedtuple("Board", "block modules missing cells")


def number(c):
    """Module number for a CMU. 0x1C0 is 1-4 and 0x1D0 is 5-8, as in the canbridge. 0x1B0
    is shown as 9-12: it carries the ninth module of a 9-module pack."""
    return c + 1 if 0 <= c < 8 else c + 13 if c < 0 else c + 5


def boards(o):
    """The boards heard, in module order. The three kinds seen on 2026-12-07 were
    12-cell x 4, 8-cell x 4 and 12-cell x 1. An 8-cell board either marks cells 9-12
    as not fitted or doesn't send them."""
    fitted = {}
    for f in o.frames():
        if meb.is_voltage(f):
            have = fitted.setdefault(meb.cmu_of(f), set())
            have |= {(f.id & 3) * 4 + i for i, r in enumerate(meb.raw_cells(f)) if r != NOT_FITTED}
    heard = set(fitted) | set(o.temps)
    out = []
    for block in sorted({c // 4 for c in heard}, key=lambda b: number(b * 4)):
        mine = range(block * 4, block * 4 + 4)
        out.append(Board(block,
                         [c for c in mine if c in heard and fitted.get(c) != set()],
                         [c for c in mine if c not in heard],
                         sorted(set().union(*(fitted.get(c, set()) for c in mine)))))
    return out


def address(b):
    return f"{meb.V_FIRST + b.block * 16:X}"


def span(b):
    m = [number(c) for c in b.modules]
    if not m:
        return f"Board {address(b)}"
    return f"Module {m[0]}" if len(m) == 1 else f"Modules {m[0]}-{m[-1]}"


def eight_cell(b):
    return len(b.cells) == 8


def canbridge_reads(b):
    return b.block in (0, 1) and not eight_cell(b)


class Names:
    """The part number and type code a board broadcasts, four letters at a time, one
    piece a second. That is slower than WINDOW, so it is kept separately."""
    FIRST = 0x1A555460         # the board at 0x1B0; 4 higher for each address after it

    def __init__(self):
        self.parts = {}        # block -> {piece number: text}

    def feed(self, frames):
        for f in frames:
            block = (f.id - self.FIRST) // 4 - 1
            if not f.ext or f.id not in range(self.FIRST, self.FIRST + 16, 4) or len(f.data) < 5:
                continue
            if f.data[0] == 0:                          # first piece after power-up: maybe a new board
                self.parts[block] = {}
            text = f.data[1:5].decode("ascii", "replace")
            if text.isascii() and text.isprintable():
                self.parts.setdefault(block, {})[f.data[0] & 0x7F] = text

    def keep(self, blocks):
        """Forget boards that have gone."""
        self.parts = {b: p for b, p in self.parts.items() if b in blocks}

    def get(self, block):
        p = self.parts.get(block, {})
        return f"{(p[0] + p[1]).strip()} {p[3]}" if {0, 1, 3} <= set(p) else ""


def board_lines(o, names=None):
    """One line per board: its address, modules, type and part number."""
    L = []
    for b in boards(o):
        kind = f"{len(b.cells)}-cell type" if b.cells else "type unknown"
        name = names.get(b.block) if names else ""
        L.append(f"  BOARD {address(b)}: {span(b).lower()}, {kind}" + (f", {name}" if name else ""))
        if eight_cell(b):
            L.append("    WARNING: use this board only on 8-cell modules")
    return L


def address_clash(o):
    """Two boards on the same IDs: each ID arrives about twice as often."""
    return any(e["n"] >= 15 and meb.is_voltage(e["frame"]) and o.rate(k) > CLASH_RATE for k, e in o.ids.items())


def judge(o):
    """(problems, notes) for an Observer holding the last few seconds."""
    bad, notes = [], []
    found = boards(o)
    if not found:
        return ["No data from the BMS board"], notes
    if address_clash(o):
        bad.append("Two boards are using the same address. Switch off and unplug one")
    good = []
    for b in found:
        if b.missing:
            bad.append(f"Board {address(b)}: nothing from module " + ", ".join(str(number(c)) for c in b.missing))
        if not any(o.cell_now(c, i) for c in b.modules for i in b.cells):
            bad.append(f"{span(b)}: no cell voltages. Normal if no modules are plugged in")
            if eight_cell(b):
                bad.append("If that 8-cell board is on 12-cell modules, SWITCH OFF and unplug it")
            continue
        for c in b.modules:
            dead = [i + 1 for i in b.cells if o.cell_now(c, i) is None]
            if len(dead) == len(b.cells):
                bad.append(f"Module {number(c)}: no cell voltages")
            elif dead:
                bad.append(f"Module {number(c)}: no reading from cell " + ", ".join(map(str, dead)))
            for i in b.cells:
                mv = o.cell_now(c, i)
                if mv is None:
                    continue
                if not LOW_MV <= mv <= HIGH_MV:
                    bad.append(f"Module {number(c)} cell {i + 1}: {mv / 1000:.3f} V is not a sensible cell voltage")
                else:
                    good.append(mv)
            t = o.temps.get(c)
            if not t:
                bad.append(f"Module {number(c)}: no temperature")
            elif not t[-1][1] or not -20 <= t[-1][0] <= 60:
                bad.append(f"Module {number(c)}: {t[-1][0]:.1f} C is not a sensible temperature")
    unread = [b for b in found if not canbridge_reads(b)]
    for b in unread:
        why = [f"address {address(b)}"] * (b.block not in (0, 1)) + ["8-cell"] * eight_cell(b)
        notes.append(f"{span(b)}: the canbridge can't use this board yet ({', '.join(why)})")
    try:
        n, diff = c_vs_python(o)
        if diff:
            bad.append("The canbridge code reads this differently: " + diff[0])
        elif good and not unread:
            notes.append("The canbridge code reads the same values")
    except (SystemExit, OSError):
        notes.append("Canbridge code not checked (could not build it)")
    if good and max(good) - min(good) > 50:
        notes.append(f"Cells differ by {max(good) - min(good)} mV: balance the modules before joining them")
    return bad, notes


def screen(o, bad, notes, rate, clock, names=None):
    found = boards(o)
    cmus = [c for b in found for c in b.modules]
    L = ["", f"  VW MEB BMS reader      {clock}      {rate:.0f} messages a second", ""]
    L += board_lines(o, names)
    if not bad:
        cells = sum(len(b.modules) * len(b.cells) for b in found)
        L.append("  DATA OK: " + ", ".join(f"{n} {what}{'s' * (n != 1)}" for n, what in (
            (len(found), "board"), (len(cmus), "module"), (cells, "cell"), (len(cmus), "temperature"))))
    else:
        L.append("  PROBLEM")
        L += ["    - " + b for b in bad[:6]]
        if len(bad) > 6:
            L.append(f"    - and {len(bad) - 6} more")
    L += ["    " + n for n in notes]
    L += ["", "  Module    Voltage   Lowest    Highest   Temp"]
    for c in cmus:
        v = [x for x in (o.cell_now(c, i) for i in range(12)) if x is not None]
        t = o.temps.get(c)
        row = f"  {number(c):<8}"
        row += f"{sum(v) / 1000:8.2f} V   {min(v) / 1000:.3f} V   {max(v) / 1000:.3f} V   " if v else f"{'no voltages':34}"
        L.append(row + (f"{t[-1][0]:.1f} C" if t and t[-1][1] else "none"))
    L += ["", "  Cell" + "".join(f"{i + 1:7}" for i in range(12))]
    for b in found:
        for c in b.modules:
            v = [(i, o.cell_now(c, i)) for i in range(12)]
            L.append((f"  M{number(c):<3}" + "".join(f"{x / 1000:7.3f}" if x is not None else "     --" if i in b.cells
                                                    else " " * 7 for i, x in v)).rstrip())
    return L


def show(lines):
    if sys.stdout.isatty():
        sys.stdout.write("\x1b[H\x1b[J")
    print("\n".join(lines), flush=True)


def waiting(st, waited):
    L = ["", "  VW MEB BMS reader", "", "  LilyGo connected. Waiting for data from the BMS board...", ""]
    if waited > 6:
        if st["tx_pending"] or st["state"] in (1, 2, 3):
            L += ["  Nothing is answering on the CAN wires. Check:",
                  "    - the BMS board has 12 V, and its ground is joined to the LilyGo's",
                  "    - CAN H and CAN L are not swapped",
                  "    - about 60 ohms between CAN H and CAN L with everything off"]
        else:
            L += ["  The board is answering, so the wiring is right, but it sends no readings.",
                  "  Close this window and run:  python meb_test.py wake"]
    return L


def session(bus, once=False, real_time=True):
    """Runs until the link drops. With once: returns (problems, lines) after steady data."""
    frames, tx, keep, cmu = [], False, False, 0
    names = Names()
    start = bus.clock()
    heard = steady = None          # when data was last heard; when it started
    last_draw = -9
    while True:
        new = bus.poll(0.1)
        now = bus.clock()
        if not real_time:
            time.sleep(0 if once else 0.1)
        if any(meb.is_meb(f) for f in new):
            heard = now
            if steady is None:
                steady = now
            tx = keep
        elif now - (heard or start) > 2.5:
            if heard is not None:
                keep = True        # it stopped when we stopped sending: keep sending
            tx, steady = True, None
        frames = [(t, f) for t, f in frames if t > now - WINDOW] + [(now, f) for f in new]
        names.feed(new)
        if tx:
            for fid, d in meb.balance_frames(cmu):
                bus.send(fid, d, True)
            cmu = (cmu + 1) % 8
        if now - last_draw < 1:
            continue
        last_draw = now
        if steady is None:
            lines = waiting(bus.status(), now - (heard or start))
            if not once:
                show(lines)
            elif now - start > 25:
                show(lines)
                return ["No data from the BMS board"], lines
            continue
        o = Observer()
        o.feed([f for _, f in frames])
        bad, notes = judge(o)
        names.keep([b.block for b in boards(o)])
        if now - steady < WINDOW + 1:
            bad_now = [] if not bad else ["Still collecting..."]
        else:
            bad_now = bad
        lines = screen(o, bad_now, notes, o.total / WINDOW, time.strftime("%H:%M:%S"), names)
        if not once:
            lines += ["", "  Compare each module's Voltage with your multimeter.", "  Close this window to stop."]
            show(lines)
        elif now - steady > WINDOW + 2:
            show(lines)
            return bad, lines


def main(argv=None):
    p = argparse.ArgumentParser()
    p.add_argument("--port")
    p.add_argument("--once", action="store_true", help="print one result and exit")
    p.add_argument("--sim", nargs="?", const="good")
    a = p.parse_args(argv)
    os.system("")                  # lets a plain Windows console clear its screen
    if a.sim:
        from sim import SimBus
        bad, _ = session(SimBus(a.sim), a.once, real_time=False)
        return 1 if bad else 0
    while True:
        bus = None
        try:
            bus = LilyGo(a.port)
            bus.open_log(LOGS / f"{time.strftime('%Y%m%d-%H%M%S')}-read.csv")
            bad, _ = session(bus, a.once)
            return 1 if bad else 0
        except BusError as e:
            show(["", "  VW MEB BMS reader", "", "  Waiting for the LilyGo. Plug it into USB.", "", f"  ({e})"])
            if a.once:
                return 2
            time.sleep(2)
        finally:
            if bus:
                bus.close()


if __name__ == "__main__":
    try:
        sys.exit(main())
    except KeyboardInterrupt:
        pass
