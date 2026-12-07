"""Bench tests for a VW MEB slave board, using the real canbridge code.

    python meb_test.py auto                      link, listen, (wake), decode, bridge
    python meb_test.py decode --meter 44.1 44.2 44.1 44.0
    python meb_test.py startup | dropout | monitor
    python meb_test.py balance --yes [--cell 2:5]
    python meb_test.py auto --sim [fault]        no hardware; see sim.py for faults

Nothing here switches balancing on except `balance --yes`.
"""
import argparse
import sys
import time
from pathlib import Path

import meb
from bus import BusError, LilyGo
from canbridge import Canbridge, MEB_BUS, VCU_BUS

LOGS = Path(__file__).resolve().parents[1] / "logs"
BLEED_MIN_MV = 3300


def say(*a):
    print(*a, flush=True)


class Report:
    def __init__(self):
        self.rows = []
        self.silent = False

    def add(self, kind, text):
        self.rows.append((kind, text))
        say(f"  {kind:4}  {text}")

    def ok(self, text):   self.add("PASS", text)
    def fail(self, text): self.add("FAIL", text)
    def warn(self, text): self.add("WARN", text)
    def info(self, text): self.add("info", text)

    def check(self, good, text, bad=None):
        self.ok(text) if good else self.fail(bad or text)
        return good

    def has(self, kind):
        return any(k == kind for k, _ in self.rows)


class Observer:
    """Everything seen on the bus during a test."""

    def __init__(self):
        self.ids = {}          # (ext, id) -> dict
        self.cells = {}        # (cmu, cell) -> list of mV (None = not a real reading)
        self.temps = {}        # cmu -> list of (degC, real)

    def feed(self, frames):
        for f in frames:
            e = self.ids.setdefault((f.ext, f.id), dict(n=0, first=f.t, last=f.t, gap=0.0, frame=f))
            if e["n"]:
                e["gap"] = max(e["gap"], f.t - e["last"])
            e["n"] += 1
            e["last"], e["frame"] = f.t, f
            if meb.is_voltage(f):
                for i, mv in meb.cells(f):
                    self.cells.setdefault((meb.cmu_of(f), i), []).append(mv)
            elif meb.is_temp(f):
                self.temps.setdefault(meb.cmu_of(f), []).append(meb.temp(f))

    @property
    def total(self):
        return sum(e["n"] for e in self.ids.values())

    def frames(self):
        return [e["frame"] for e in self.ids.values()]

    def meb_seen(self):
        return any(meb.is_meb(f) for f in self.frames())

    def cmus(self):
        return sorted({meb.cmu_of(f) for f in self.frames()
                       if meb.supported(f) and (meb.is_voltage(f) or meb.is_temp(f))})

    def rate(self, key):
        e = self.ids[key]
        span = e["last"] - e["first"]
        return (e["n"] - 1) / span if span > 0 else 0.0

    def cell_now(self, cmu, i):
        v = [x for x in self.cells.get((cmu, i), []) if x is not None]
        return v[-1] if v else None

    def cell_mean(self, cmu, i):
        v = [x for x in self.cells.get((cmu, i), []) if x is not None]
        return sum(v) / len(v) if v else None

    def print_ids(self):
        for (ext, fid), e in sorted(self.ids.items()):
            f = e["frame"]
            what = ("cell voltages" if meb.is_voltage(f) else "temperature" if meb.is_temp(f) else
                    "balance status" if ext and fid in meb.BAL_STATUS else
                    "4th frame, unused" if meb.is_meb(f) else "unknown")
            note = "" if meb.supported(f) or not (meb.is_voltage(f) or meb.is_temp(f)) else "  <- canbridge ignores this"
            say(f"        {fid:0{8 if ext else 3}X}  {e['n']:5}x  {self.rate((ext, fid)):5.1f}/s  "
                f"{f.data.hex(' ')}  {what}{note}")

    def print_cells(self):
        for c in sorted({c for c, _ in self.cells}):
            v = [self.cell_now(c, i) for i in range(12)]
            t = self.temps.get(c)
            real = [x for x in v if x is not None]
            say(f"        CMU {c + 1}: " + " ".join("  -- " if x is None else f"{x:5}" for x in v) +
                f"  sum {sum(real) / 1000:6.3f} V" + (f"  {t[-1][0]:.1f} C" if t else "  no temp"))


def collect(bus, secs, obs=None):
    """Watch the bus while sending the all-off balance frames the canbridge always
    sends, in case the board needs them to stay awake."""
    o = obs or Observer()
    end, cmu = bus.clock() + secs, 0
    while bus.clock() < end:
        for fid, d in meb.balance_frames(cmu):
            bus.send(fid, d, True)
        cmu = (cmu + 1) % 8
        o.feed(bus.poll(0.1))
    return o


def no_traffic_hint(r, st):
    """Why is the board silent? The adapter's own transmit results narrow it down."""
    if st["tx_pending"] or st["state"] in (2, 3):
        r.info(f"The LilyGo's frames are not being acknowledged (state {st['state_name']}): no powered node is "
               "listening. Check the slave's 12 V and ground, CAN-H/L (not swapped), and 60 ohm termination.")
    else:
        r.info("Something IS acknowledging the LilyGo's frames, so wiring and bitrate are right. "
               "The board just isn't talking: look at its wake or enable pin.")


# ------------------------------------------------------------------ live canbridge run

class Live:
    """The real canbridge code, connected to the bus like the STM32 would be. The
    frames from the board present are copied to stand in for the missing one."""

    def __init__(self, bus):
        self.bus = bus
        self.cb = Canbridge()
        self.t0 = bus.clock()
        self.next_task = self.t0
        self.obs = Observer()
        self.alive = False
        self.simp = {}             # last SimpBMS frame by ID
        self.simp_n = 0
        self.last_meb = None

    def ms(self):
        return 1000 + int((self.bus.clock() - self.t0) * 1000)

    def step(self, dt=0.02):
        frames = self.bus.poll(dt)
        self.obs.feed(frames)
        now = self.ms()
        present = set(self.obs.cmus())
        for f in frames:
            if meb.is_meb(f):
                self.last_meb = self.bus.clock()
            self.cb.rx(f, now)
            m = meb.mirror(f)
            if m and meb.cmu_of(m) not in present:
                self.cb.rx(m, now)
        if self.bus.clock() >= self.next_task:
            self.next_task += 0.1
            for b, fid, ext, data in self.cb.task(now, balance=False):
                if b == MEB_BUS:
                    self.bus.send(fid, data, ext)
                elif b == VCU_BUS:
                    self.simp[fid] = data
                    self.simp_n += 1
        self.alive = self.cb.alive(now)

    def print_simp(self):
        u = lambda d, i: int.from_bytes(d[i:i + 2], "little")
        s = lambda d, i: int.from_bytes(d[i:i + 2], "little", signed=True)
        d = self.simp
        if 0x373 in d:
            say(f"        0x373  cells {u(d[0x373], 0)}-{u(d[0x373], 2)} mV, "
                f"temps {u(d[0x373], 4) - 273}-{u(d[0x373], 6) - 273} C")
        if 0x351 in d:
            say(f"        0x351  charge {u(d[0x351], 0) / 10:.1f} V / {u(d[0x351], 2) / 10:.1f} A, "
                f"discharge {u(d[0x351], 6) / 10:.1f} V / {u(d[0x351], 4) / 10:.1f} A")
        if 0x356 in d:
            say(f"        0x356  pack {u(d[0x356], 0) / 100:.2f} V (doubled: one board copied), "
                f"{s(d[0x356], 2) / 10:.1f} A, {s(d[0x356], 4) / 10:.1f} C")
        if 0x355 in d:
            say(f"        0x355  SoC {u(d[0x355], 4) / 100:.2f} %")


def why_not_alive(r, live):
    cells, temps = live.cb.cells(), live.cb.temps()
    for c in range(live.cb.num_cmus):
        n = sum(x is not None for x in cells[c * 12:c * 12 + 12])
        if n < 12 or temps[c] is None:
            r.info(f"CMU {c + 1}: {n} of 12 cells, {'no temperature' if temps[c] is None else 'temperature ok'}")


def wait_for(live, cond, timeout):
    end = live.bus.clock() + timeout
    while live.bus.clock() < end:
        live.step()
        if cond():
            return True
    return False


def quiet_for(live, s):
    return lambda: live.last_meb is None or live.bus.clock() - live.last_meb > s


# ------------------------------------------------------------------ tests

def t_link(bus, a, r):
    st = bus.status()
    r.ok(f"LilyGo answers on {bus.port} (firmware {st['build']})")
    r.check(st["bitrate"] == 500000, "CAN at 500 kbit/s", f"CAN bitrate is {st['bitrate']}")
    r.check(st["state"] != 0xFF, "CAN controller running", "CAN controller did not start")


def t_listen(bus, a, r):
    secs = a.secs or 10
    say(f"  Listening {secs:g} s without transmitting...")
    before = bus.status()
    o = Observer()
    o.feed(bus.poll(secs))
    errors = bus.status()["bus_errors"] - before["bus_errors"]
    if not o.total:
        if errors > 0:
            r.fail(f"No frames, but {errors} bus errors: there is activity the LilyGo can't read. Check CAN-H/L "
                   "aren't swapped, termination is 60 ohm, and the bitrate really is 500k.")
        else:
            r.silent = True
            r.fail("The bus is silent")
        return
    o.print_ids()
    v = [f for f in o.frames() if meb.is_voltage(f)]
    t = [f for f in o.frames() if meb.is_temp(f)]
    r.check(any(map(meb.supported, v)), "Cell voltage frames the canbridge understands",
            "No cell voltages in the range the canbridge reads (0x1C0-0x1DF)")
    r.check(any(map(meb.supported, t)), "Temperature frames the canbridge understands",
            "No temperatures in the range the canbridge reads (0x1A5555F4-FB)")
    odd = sorted(f.id for f in v + t if not meb.supported(f))
    if odd:
        r.fail("The board uses IDs the canbridge ignores: " + ", ".join(f"{x:X}" for x in odd))
    if errors > max(5, o.total * 0.01):
        r.fail(f"{errors} bus errors against {o.total} frames: check wiring and termination")
    elif errors:
        r.warn(f"{errors} bus errors (a few are normal while connecting)")
    else:
        r.ok("No bus errors")


def t_wake(bus, a, r):
    secs = a.secs or 10

    def seen(d):
        o = Observer()
        o.feed(bus.poll(d))
        return o.meb_seen()

    if seen(2):
        r.ok("The board talks on its own; nothing needed to wake it")
        return

    say(f"  Sending the canbridge's own all-off balance frames for up to {secs:g} s...")
    cb, t0, woke = Canbridge(), bus.clock(), False
    while bus.clock() < t0 + secs and not woke:
        for b, fid, ext, d in cb.task(1000 + int((bus.clock() - t0) * 1000)):
            if b == MEB_BUS:
                bus.send(fid, d, ext)
        woke = seen(0.1)
    if woke:
        r.ok("The canbridge's balance frames woke it, so the canbridge needs no change")
        bus.poll(3)
        if seen(5):
            r.info("It keeps talking after those frames stop")
        else:
            r.info("It goes quiet when they stop. Fine for the canbridge, which sends them all the time")
        return
    no_traffic_hint(r, bus.status())
    bus.reset()

    say(f"  Trying the 0x0BA command older VW modules need, for up to {secs:g} s...")
    end = bus.clock() + secs
    while bus.clock() < end and not woke:
        for d in meb.BA_FRAMES:
            bus.send(0x0BA, d, False)
        woke = seen(0.5)
    bus.reset()
    if woke:
        r.fail("Only 0x0BA woke the board. The canbridge never sends that, so IT NEEDS CHANGING")
    else:
        r.fail("Nothing woke the board")


def c_vs_python(o):
    """Feed the last frame of each ID to a fresh canbridge, so its first reading is
    unfiltered, and compare every value with the Python decoder."""
    cb = Canbridge()
    n, bad = 0, []
    for f in o.frames():
        if meb.supported(f):
            cb.rx(f, 1000)
    cells, temps = cb.cells(), cb.temps()
    for f in o.frames():
        if not meb.supported(f):
            continue
        c = meb.cmu_of(f)
        if meb.is_voltage(f):
            for i, mv in meb.cells(f):
                n += 1
                got = cells[c * 12 + i]
                if (got is None) != (mv is None) or (mv is not None and abs(got - mv) > 0.5):
                    bad.append(f"CMU {c + 1} cell {i + 1}: canbridge {got}, Python {mv}")
        elif meb.is_temp(f):
            n += 1
            if temps[c] is None or abs(temps[c] - meb.temp(f)[0]) > 0.01:
                bad.append(f"CMU {c + 1} temperature: canbridge {temps[c]}, Python {meb.temp(f)[0]}")
    return n, bad


def t_decode(bus, a, r):
    secs = a.secs or 20
    say(f"  Collecting {secs:g} s of data...")
    o = collect(bus, secs)
    if not o.meb_seen():
        r.fail("No frames from the board")
        return
    o.print_cells()
    cmus = o.cmus()
    names = ", ".join(str(c + 1) for c in cmus) or "none"
    r.check(len(cmus) == a.cmus, f"{len(cmus)} CMUs found (numbers {names})",
            f"Expected {a.cmus} CMUs, found {len(cmus)} (numbers {names}). Is every module plugged in?")

    missing = [f"CMU {c + 1}" for c in cmus if c not in o.temps]
    r.check(not missing, "Every CMU reports a temperature", "No temperature from " + ", ".join(missing))

    dead, odd, good = [], [], []
    for c in cmus:
        for i in range(12):
            mv = o.cell_now(c, i)
            if mv is None:
                dead.append((c, i))
            elif not 2500 <= mv <= 4250:
                odd.append((c, i, mv))
            else:
                good.append(mv)
    r.check(len(good) == a.cmus * 12 and not odd, f"{len(good)} cells read, all between 2.5 and 4.25 V",
            f"{len(good)} good cells, expected {a.cmus * 12}")
    if dead:
        r.info("No reading from (CMU:cell) " + ", ".join(f"{c + 1}:{i + 1}" for c, i in dead))
        if all(i >= 8 for _, i in dead) and len(dead) == 4 * len(cmus):
            r.info("Cells 9-12 are missing on every CMU: these look like 8-cell modules, not 12. "
                   "The canbridge needs all 12, so it would never go alive")
    for c, i, mv in odd:
        r.info(f"CMU {c + 1} cell {i + 1} reads {mv} mV")

    if good:
        sp = max(good) - min(good)
        (r.ok if sp <= 50 else r.warn)(f"Cells {min(good)}-{max(good)} mV, spread {sp} mV")
        noise, k = max((max(x) - min(x), k) for k, x in
                       ((k, [m for m in v if m is not None]) for k, v in o.cells.items()) if x)
        (r.ok if noise <= 15 else r.warn)(f"Readings steady: the jumpiest moved {noise} mV (CMU {k[0] + 1} cell {k[1] + 1})"
                                          if noise <= 15 else
                                          f"CMU {k[0] + 1} cell {k[1] + 1} jumped about by {noise} mV")

    ts = {c: o.temps[c][-1] for c in cmus if c in o.temps}
    fake = [c for c, (_, real) in ts.items() if not real]
    if fake:
        r.fail("Not a real temperature: " + ", ".join(f"CMU {c + 1} ({ts[c][0]:.1f} C)" for c in fake))
    elif ts:
        lo, hi = min(t for t, _ in ts.values()), max(t for t, _ in ts.values())
        fine = -5 <= lo and hi <= 45 and hi - lo <= 8
        (r.ok if fine else r.warn)(f"Temperatures {lo:.1f} to {hi:.1f} C" + ("" if fine else ": does that match the room?"))

    need = [k for k in o.ids if meb.supported(o.ids[k]["frame"]) and
            (meb.is_voltage(o.ids[k]["frame"]) or meb.is_temp(o.ids[k]["frame"]))]
    if need:
        gap, key = max((o.ids[k]["gap"] if o.ids[k]["n"] > 1 else secs, k) for k in need)
        text = f"Longest wait between frames {gap * 1000:.0f} ms (ID {key[1]:X}; the canbridge allows 3000)"
        r.fail(text) if gap >= 3 else r.warn(text) if gap > 1 else r.ok(text)

    n, bad = c_vs_python(o)
    r.check(n > 0 and not bad, f"Canbridge and Python decoders agree on all {n} values",
            "The canbridge and Python decoders disagree: " + "; ".join(bad[:5]) if bad else "Nothing to compare")

    sums = [sum(o.cell_mean(c, i) or 0 for i in range(12)) / 1000 for c in cmus]
    if a.meter:
        close = lambda x, y: abs(x - y) <= y * 0.005
        if len(a.meter) != len(sums):
            r.fail(f"{len(a.meter)} meter readings for {len(sums)} CMUs")
        elif all(close(x, y) for x, y in zip(sums, a.meter)):
            r.ok("Module voltages match the meter within 0.5 %")
        elif all(close(x, y) for x, y in zip(sorted(sums), sorted(a.meter))):
            r.warn("Module voltages match the meter but in a different order: the modules aren't plugged in "
                   "in the order you measured them")
        else:
            r.fail("Module voltages differ from the meter: " +
                   ", ".join(f"CMU {c + 1} {x:.3f} V vs {y:.3f}" for c, x, y in zip(cmus, sums, a.meter)))
    else:
        r.warn("Not checked against a multimeter. Measure each module, then run: decode --meter V1 V2 V3 V4")

    unknown = sorted(f.id for f in o.frames() if not meb.is_meb(f))
    if unknown:
        r.info("Other IDs on the bus: " + ", ".join(f"{x:X}" for x in unknown))


def t_bridge(bus, a, r):
    secs = a.secs or 30
    say(f"  Running the real canbridge code for {secs:g} s (balancing off; second board copied from this one)...")
    live = Live(bus)
    end = live.t0 + secs
    first, drops, was = None, 0, False
    while bus.clock() < end:
        live.step()
        if live.alive and first is None:
            first = bus.clock() - live.t0
        if was and not live.alive:
            drops += 1
            say(f"        {bus.clock() - live.t0:5.1f} s: canbridge declared the battery dead")
        was = live.alive
    if first is None:
        r.fail("The canbridge never went alive, so Zombie would get nothing")
        why_not_alive(r, live)
        return
    r.ok(f"Canbridge went alive after {first:.1f} s")
    r.check(drops == 0, "It stayed alive", f"It dropped out {drops} time(s)")
    if not drops:
        rate = live.simp_n / max(0.1, secs - first) / 4
        r.check(rate > 8, f"Zombie would get BMS data {rate:.1f} times a second",
                f"Only {rate:.1f} sets of BMS frames a second, expected 10")
    live.print_simp()
    st = live.cb.stats()
    o = [live.obs.cell_now(c, i) for c in live.obs.cmus() for i in range(12)]
    o = [x for x in o if x is not None]
    if o:
        r.check(abs(st["min_mv"] - min(o)) <= 20 and abs(st["max_mv"] - max(o)) <= 20,
                "Its lowest and highest cells match the raw data",
                f"It says {st['min_mv']:.0f}-{st['max_mv']:.0f} mV, raw data says {min(o)}-{max(o)}")
    for name, key in (("Charge", "chg_a"), ("Discharge", "dis_a")):
        if st[key] > 0:
            r.ok(f"{name} limit {st[key]:.0f} A")
        else:
            r.warn(f"{name} limit is 0 A: low {st['min_mv']:.0f} mV, high {st['max_mv']:.0f} mV, "
                   f"{st['low_c']:.1f} to {st['high_c']:.1f} C")


def t_startup(bus, a, r):
    live = Live(bus)
    wait_for(live, lambda: live.last_meb is not None, 3)
    if live.last_meb is not None:
        say("  >>> Turn the slave board's 12 V OFF now (90 s to do it)")
        if not wait_for(live, quiet_for(live, 2), 90):
            r.fail("The board never went quiet")
            return
    bus.reset()
    live = Live(bus)                      # a canbridge that powers up with the board
    say("  >>> Off. Now turn it back ON (90 s to do it)")
    if not wait_for(live, lambda: live.last_meb is not None, 90):
        r.fail("The board did not come back")
        return
    t_first, t_alive = bus.clock(), None
    say("  Board is back, watching it for 20 s...")
    worst_hi, worst_lo, low_mv, zero_limit = -99.0, 199.0, 9999.0, 0.0
    while bus.clock() < t_first + 20:
        t_prev = bus.clock()
        for c in live.cb.cells():
            if c is not None:
                low_mv = min(low_mv, c)
        for t in live.cb.temps():
            if t is not None:
                worst_hi, worst_lo = max(worst_hi, t), min(worst_lo, t)
        live.step()
        # simp_n: judge the limit only once Zombie is actually being sent one
        if live.alive:
            t_alive = t_alive or bus.clock()
            if live.simp_n and live.simp[0x351][4:6] == b"\0\0":
                zero_limit += bus.clock() - t_prev
    o = live.obs
    if t_alive:
        r.ok(f"Canbridge alive {t_alive - t_first:.1f} s after the first frame")
    else:
        r.fail("Canbridge did not go alive")
        why_not_alive(r, live)
    bad_t = sum(not real for v in o.temps.values() for _, real in v)
    bad_c = sum(x is None for v in o.cells.values() for x in v)
    r.info(f"Start-up values that weren't real readings: {bad_c} cells, {bad_t} temperatures")

    end_t = [v[-1][0] for v in o.temps.values()]
    if end_t:
        wrong = worst_hi > max(end_t) + 10 or worst_lo < min(end_t) - 10
        r.check(not wrong, f"No false temperature reached the canbridge ({worst_lo:.1f} to {worst_hi:.1f} C)",
                f"CANBRIDGE BUG: it accepted a false temperature at start-up ({worst_lo:.1f} to {worst_hi:.1f} C, "
                f"really {min(end_t):.1f} to {max(end_t):.1f})")
    ends = [v for v in (o.cell_now(c, i) for c, i in o.cells) if v is not None]
    if ends:
        r.check(low_mv >= min(ends) - 200, f"No false cell voltage reached the canbridge (lowest {low_mv:.0f} mV)",
                f"CANBRIDGE BUG: it accepted a false cell voltage at start-up ({low_mv:.0f} mV, "
                f"really at least {min(ends)})")
    if zero_limit > 0.3:
        r.fail(f"Zombie would have been told 0 A discharge for {zero_limit:.1f} s after start-up")


def t_dropout(bus, a, r):
    live = Live(bus)
    say("  Waiting for the canbridge to go alive...")
    if not wait_for(live, lambda: live.alive, 20):
        r.fail("Canbridge did not go alive; run `auto` first")
        return
    say("  >>> Unplug the slave board's CAN now (90 s to do it)")
    if not wait_for(live, quiet_for(live, 1), 90):
        r.fail("The frames never stopped")
        return
    t_gone = live.last_meb
    say("  Frames stopped. Leave it unplugged...")
    if not wait_for(live, lambda: not live.alive, 8):
        r.fail("The canbridge STILL says alive long after losing the board")
        return
    took, limit = bus.clock() - t_gone, live.cb.timeout_ms / 1000
    r.check(took <= limit + 0.5, f"Canbridge noticed after {took:.1f} s", f"Canbridge took {took:.1f} s to notice")
    n = live.simp_n
    wait_for(live, lambda: False, 2)
    r.check(live.simp_n == n, "It stopped sending to Zombie", "It kept sending to Zombie with no board")
    bus.reset()
    say("  >>> Plug it back in (90 s to do it)")
    if not wait_for(live, lambda: live.last_meb != t_gone, 90):
        r.fail("The board's frames did not come back")
        return
    t0 = bus.clock()
    ok = wait_for(live, lambda: live.alive, 10)
    r.check(ok, f"Recovered {bus.clock() - t0:.1f} s after reconnecting", "Did not recover in 10 s")


def status_bits(o):
    return {f.id: int.from_bytes(f.data, "little") for f in o.frames() if f.ext and f.id in meb.BAL_STATUS}


def t_balance(bus, a, r):
    secs = a.secs or 20
    say("  Measuring before...")
    base = collect(bus, 6)
    good = {(c, i): base.cell_mean(c, i) for c in base.cmus() for i in range(12)}
    good = {k: v for k, v in good.items() if v is not None}
    if not good:
        r.fail("No cell readings, so not balancing")
        return
    if a.cell:
        try:
            c, i = (int(x) - 1 for x in a.cell.split(":"))
        except ValueError:
            r.fail("--cell should look like 2:5 (CMU 2, cell 5)")
            return
    else:
        c, i = max(good, key=good.get)
    if (c, i) not in good:
        r.fail(f"CMU {c + 1} cell {i + 1} has no reading, so not balancing it")
        return
    if not BLEED_MIN_MV <= good[(c, i)] <= 4250:
        r.fail(f"CMU {c + 1} cell {i + 1} is at {good[(c, i)]:.0f} mV; only {BLEED_MIN_MV} to 4250 is allowed")
        return
    say(f"  Bleeding CMU {c + 1} cell {i + 1} ({good[(c, i)]:.0f} mV) for {secs:g} s...")
    during, lost, sent = Observer(), False, 0
    bus.allow_balance = True
    try:
        t0 = nxt = last = bus.clock()
        while bus.clock() < t0 + secs:
            if bus.clock() >= nxt:            # every 800 ms per CMU, like the canbridge
                nxt += 0.8
                for fid, d in meb.balance_frames(c, [i]):
                    bus.send(fid, d, True)
            fr = bus.poll(0.05)
            if any(meb.is_meb(f) for f in fr):
                last = bus.clock()
            elif bus.clock() - last > 2:
                lost = True
                break
            if bus.clock() > t0 + 3:          # let the readings settle first
                during.feed(fr)
    finally:
        bus.allow_balance = False
        if lost:
            bus.reset()
        tx0 = bus.status()["tx_ok"]
        bus.all_off([c])
        bus.poll(0.3)
        sent = bus.status()["tx_ok"] - tx0
    if lost:
        r.fail("Lost the board while bleeding, so stopped")
    r.check(sent >= 2, "Off command acknowledged",
            "THE OFF COMMAND WAS NOT ACKNOWLEDGED: turn the slave board's 12 V off")
    if lost:
        return
    collect(bus, 4)
    after = collect(bus, 6)

    s0, s1, s2 = status_bits(base), status_bits(during), status_bits(after)
    changed = {k: s1[k] ^ s0[k] for k in s1 if k in s0 and s1[k] != s0[k]}
    for k, v in sorted(changed.items()):
        r.info(f"Status {k:X} changed bits {[b for b in range(64) if v >> b & 1]}")

    delta = {}
    for k, v in good.items():
        d, e = during.cell_mean(*k), after.cell_mean(*k)
        if d is not None and e is not None:
            delta[k] = d - (v + e) / 2
    mine = delta.pop((c, i), None)
    # the cells either side share a sense wire, so they may shift a little too
    far = {k: v for k, v in delta.items() if not (k[0] == c and abs(k[1] - i) == 1)}
    worst = min(far, key=far.get) if far else None
    if mine is None:
        r.info("That cell gave no readings while bleeding")
    else:
        r.info(f"That cell changed {mine:+.1f} mV while bleeding" +
               (f"; the biggest drop elsewhere was {far[worst]:+.1f} mV" if worst else ""))
    other = far[worst] if worst else 0.0
    if other <= -2 and (mine is None or other < mine):
        r.fail(f"The WRONG cell moved: CMU {worst[0] + 1} cell {worst[1] + 1}. Do not let the canbridge balance")
    elif mine is not None and mine <= -2 and other > mine / 2:
        r.ok("The right cell bled: its voltage dropped and recovered")
    elif list(changed) == [0x16A95475 + c]:
        r.ok("That CMU's status changed, though the voltage change is too small to see")
    else:
        r.fail("No clear sign that the cell bled")
    if any(s2.get(k) != s0.get(k) for k in changed):
        r.warn("The status has not gone back to how it was before")


def t_monitor(bus, a, r):
    end = bus.clock() + (a.secs or 1e9)
    try:
        while bus.clock() < end:
            o = collect(bus, 2)
            st = bus.status()
            say(f"\n{time.strftime('%H:%M:%S')}  {o.total / 2:.0f} frames/s  {st['state_name']}  "
                f"{st['bus_errors']} bus errors")
            o.print_cells()
    except KeyboardInterrupt:
        pass


TESTS = dict(link=t_link, listen=t_listen, wake=t_wake, decode=t_decode, bridge=t_bridge,
             startup=t_startup, dropout=t_dropout, balance=t_balance, monitor=t_monitor)


def run_one(name, bus, a):
    say(f"\n== {name} ==")
    r = Report()
    TESTS[name](bus, a, r)
    return r


def run_auto(bus, a):
    res = {"link": run_one("link", bus, a)}
    if res["link"].has("FAIL"):
        return res
    res["listen"] = run_one("listen", bus, a)
    if res["listen"].silent:
        res["wake"] = run_one("wake", bus, a)
        if res["wake"].has("FAIL"):
            return res
        del res["listen"]                 # silent only because it needed waking
    res["decode"] = run_one("decode", bus, a)
    if any(r.has("FAIL") for r in res.values()):
        say("\nSkipping bridge until the above is fixed (run it with: meb_test.py bridge)")
        return res
    res["bridge"] = run_one("bridge", bus, a)
    return res


def main(argv=None, bus=None):
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("test", choices=["auto", *TESTS])
    p.add_argument("--port")
    p.add_argument("--sim", nargs="?", const="good", metavar="FAULT")
    p.add_argument("--meter", nargs="+", type=float, metavar="V", help="multimeter module voltages, in CMU order")
    p.add_argument("--cmus", type=int, default=4, help="12-cell groups expected (default 4)")
    p.add_argument("--cell", metavar="CMU:CELL", help="cell to balance, e.g. 2:5")
    p.add_argument("--secs", type=float, help="how long to run")
    p.add_argument("--yes", action="store_true", help="really switch a balancing resistor on")
    a = p.parse_args(argv)
    if a.test == "balance" and not a.yes:
        say("This switches on a balancing resistor. Add --yes if you mean it.")
        return 2

    own, path = bus is None, None
    try:
        if own and a.sim:
            from sim import FAULTS, SimBus
            if a.sim not in FAULTS:
                p.error("faults: " + ", ".join(FAULTS))
            bus = SimBus(a.sim)
        elif own:
            bus = LilyGo(a.port)
            path = LOGS / f"{time.strftime('%Y%m%d-%H%M%S')}-{a.test}.csv"
            bus.open_log(path)
        res = run_auto(bus, a) if a.test == "auto" else {a.test: run_one(a.test, bus, a)}
    except BusError as e:
        say(f"\nERROR: {e}")
        return 2
    finally:
        if own and bus:
            bus.close()

    say("\n== Summary ==")
    for name, r in res.items():
        say(f"  {'FAIL' if r.has('FAIL') else 'WARN' if r.has('WARN') else 'PASS'}  {name}")
        for k, t in r.rows:
            if k in ("FAIL", "WARN"):
                say(f"          {k}: {t}")
    if path:
        say(f"  Log: {path}")
    return 1 if any(r.has("FAIL") for r in res.values()) else 0


if __name__ == "__main__":
    sys.exit(main())
