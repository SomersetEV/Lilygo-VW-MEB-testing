"""A simulated slave board (48 cells unless told otherwise) on virtual time, so a 30 s test runs instantly.

Pick a fault with --sim NAME to see how a test reports it.
"""
import meb
from bus import Bus, STATES
from meb import Frame

FAULTS = {
    "good":        {},
    "second":      dict(base=4),                       # the board at 0x1D0 / temps F8-FB
    "two":         dict(cmus=8),                       # both boards
    "clash":       dict(period=0.05),                  # two boards on one address
    "wake-off":    dict(wake="off"),                   # silent until it sees balance frames
    "wake-keep":   dict(wake="off", keep=True),        # ...and goes quiet when they stop
    "wake-0ba":    dict(wake="0ba"),                   # only VW-bms's 0x0BA wakes it
    "silent":      dict(wake="never"),                 # ACKs, never talks
    "nobody":      dict(wake="never", ack=False),      # nothing on the bus
    "noise":       dict(wake="never", ack=False, errors=40),
    "wrong-ids":   dict(id_shift=-0x10),               # answers at 0x1B0
    "no-temps":    dict(temps=False),
    "three":       dict(cmus=3),
    "8s":          dict(cells=8),
    # the other boards tested on 2026-12-07
    "12s-1b0":     dict(base=-4),
    "8s-marked":   dict(cells=8, style="marked"),      # says cells 9-12 aren't fitted
    "8s-short":    dict(cells=8, style="short"),       # doesn't send cells 9-12
    "8s-pack":     dict(cells=8, style="short", base=-4, cmus=12),   # all three boards
    "single":      dict(base=-4, fitted=1),            # end board of a 9-module pack
    "12s-pack":    dict(base=-4, cmus=12, fitted=1),   # nine modules: 1B0, 1C0 and 1D0
    "bare":        dict(bare=True),                    # no modules plugged in
    "8s-bare":     dict(cells=8, style="marked", bare=True),
    "bad-cell":    dict(bad={(2, 6): 1800}),
    "slow":        dict(period=4.0),                   # slower than the canbridge timeout
    "flicker":     dict(gaps=[(15 + 12 * k, 19 + 12 * k) for k in range(40)]),
    "startup":     dict(power=[(5, 10)], boot="clean"),
    "startup-87":  dict(power=[(5, 10)], boot="temps"),     # 0xDF temperature frames at power-up
    "startup-cells": dict(power=[(5, 10)], boot="cells"),   # in-range rubbish voltages at power-up
    "dropout":     dict(gaps=[(8, 18)]),
    "bal-wrong":   dict(bleeds_wrong=True),            # bleeds a different cell
    "bal-none":    dict(bleeds=False),
    "bal-blind":   dict(bleeds=False, show_status=True),    # bleeds, but only the status frame shows it
    "bal-lost":    dict(gaps=[(12, 60)]),              # bus lost mid-bleed
}


class SimBus(Bus):
    port = "simulated"

    def __init__(self, fault="good"):
        o = dict(base=0, wake=None, keep=False, ack=True, errors=0, id_shift=0, temps=True, cmus=4,
                 cells=12, bad={}, period=0.1, gaps=[], power=[], boot=None, bleeds=True,
                 bleeds_wrong=False, show_status=False, style=None, fitted=None, bare=False)
        o.update(FAULTS[fault])
        self.__dict__.update(o)
        self.t = 0.0
        self.due = {}
        self.awake_until = None if self.wake else float("inf")
        self.on = {}                              # (cmu, cell) -> True
        self.ever_on = False
        self.n = dict(rx_frames=0, tx_ok=0, pending=0)
        self.sent = []

    def mv(self, c, i):
        v = self.bad.get((c, i), 3680 + 2 * c + (i * 7) % 5)
        hot = (c, (i + 5) % 12) if self.bleeds_wrong else (c, i)
        if self.bleeds and self.on.get(hot):
            v -= 9
        return v

    def linked(self, t):
        return not any(a <= t < b for a, b in self.gaps + self.power)

    def powered_for(self, t):
        ends = [b for a, b in self.power if b <= t]
        return t - ends[-1] if ends else 1e9

    def _frames(self, t):
        if not self.linked(t) or self.awake_until is None or t > self.awake_until:
            return
        boot = self.boot and self.powered_for(t) < 2.0
        for c in range(self.cmus):
            if self.due.get(c, 0) > t + 1e-9:
                continue
            self.due[c] = t + self.period
            real = c + self.base
            absent = real < 0 and self.fitted is not None and c >= self.fitted
            for g in range(2 if self.style == "short" else 3):
                raws = [self.mv(c, g * 4 + i) - 1000 if g * 4 + i < self.cells else 0xFFF for i in range(4)]
                if self.bare:
                    raws = [0xFFF] * 4
                if absent or (self.style == "marked" and g == 2):
                    raws = [0xFFD] * 4
                if boot:
                    raws = [150] * 4 if self.boot == "cells" else [0xFFF] * 4
                yield Frame(t, meb.V_FIRST + self.id_shift + real * 4 + g, False, meb.encode_cells(raws))
            if self.temps:
                d = meb.encode_temp(19.5 + c * 0.5)
                if absent or self.bare or (boot and self.boot == "temps"):
                    d = bytes([0, 0, 0, 0, 0xFD, 0xDF, 0xFF, 0xFF])
                yield Frame(t, meb.T_FIRST + real, True, d)
            if c % 4 == 0 and int(t * 10) % 10 == 0:            # part number, a piece a second
                k = int(t) % 4
                yield Frame(t, 0x1A555464 + real, True, bytes([0x80 | k]) + (b"0Z11", b"40F ", b"1000", b"BE1d")[k] + bytes(3))
            if self.show_status:
                bits = sum(1 << (12 + i) for i in range(12) if self.on.get((c, i)))
                yield Frame(t, 0x16A95475 + real, True, bits.to_bytes(8, "little"))

    # --- same interface as LilyGo ---
    def clock(self):
        return self.t

    def poll(self, seconds):
        out, end = [], self.t + seconds
        while self.t < end - 1e-9:
            self.t = min(end, self.t + 0.01)
            out += list(self._frames(self.t))
        for f in out:
            self._log(f, "Rx")
        self.n["rx_frames"] += len(out)
        return out

    def _send(self, fid, data, ext):
        self.sent.append((self.t, fid, ext, data))
        if not self.ack or not self.linked(self.t):
            self.n["pending"] = min(16, self.n["pending"] + 1)
            return
        self.n["pending"] = 0
        self.n["tx_ok"] += 1
        if (self.wake == "off" and meb.is_balance_id(fid, ext)) or \
           (self.wake == "0ba" and fid == 0x0BA and not ext):
            self.awake_until = self.t + 1.5 if self.keep else float("inf")
        for c in range(self.cmus):
            for k, bid in enumerate(meb.balance_ids(c + self.base)):
                if ext and fid == bid:
                    for i in range(8 if k == 0 else 4):
                        self.on[(c, k * 8 + i)] = data[i] == 0x08
                        self.ever_on |= data[i] == 0x08

    def set_bus(self, listen_only):
        self.n["pending"] = 0

    def status(self):
        stuck = self.n["pending"] > 0
        st = 2 if stuck else 0
        return dict(state=st, state_name=STATES[st], listen_only=0, tx_pending=self.n["pending"],
                    bitrate=500000, tec=128 if stuck else 0, rec=0, bus_errors=int(self.errors * self.t),
                    rx_frames=self.n["rx_frames"], rx_drops=0, tx_ok=self.n["tx_ok"], tx_fail=0,
                    tx_rejected=0, safety_stops=0, build=0)
