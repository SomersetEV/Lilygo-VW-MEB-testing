"""VW MEB slave board protocol, written separately from the canbridge's C code so
the two can be checked against each other. The byte layout here follows Tom de
Bree's VW-bms; the canbridge's follows Johannes Huebner's mebbms.cpp.

CMU numbers are the canbridge's: 0-7, where CMU 0 answers at 0x1C0.
"""
from collections import namedtuple

Frame = namedtuple("Frame", "t id ext data")     # t = seconds

V_FIRST, V_LAST = 0x1C0, 0x1DF                   # voltage IDs the canbridge reads
V_ANY = range(0x1B0, 0x1F0)                      # voltage IDs any VW CMU may use
T_FIRST, T_LAST = 0x1A5555F4, 0x1A5555FB         # temperature IDs the canbridge reads
T_ANY = range(0x1A5555F0, 0x1A5555FF)
BAL_STATUS = range(0x16A95471, 0x16A9547F)       # balance status, per VW-bms (unverified)

ALL_OFF = (bytes(8), bytes([0, 0, 0, 0, 0xFE, 0xFE, 0xFE, 0xFE]))
BA_FRAMES = (bytes(8), bytes([0x45, 0x01, 0x28, 0, 0, 0, 0, 0x30]))   # VW-bms sendcommand()


def is_voltage(f):
    return not f.ext and f.id in V_ANY and (f.id & 3) != 3 and len(f.data) == 8


def is_temp(f):
    return f.ext and f.id in T_ANY and len(f.data) == 8


def is_meb(f):
    return (not f.ext and f.id in V_ANY) or (f.ext and (f.id in T_ANY or f.id in BAL_STATUS))


def supported(f):
    """Would the canbridge read this frame?"""
    if f.ext:
        return T_FIRST <= f.id <= T_LAST
    return V_FIRST <= f.id <= V_LAST


def cmu_of(f):
    """CMU number; negative or above 7 means the canbridge ignores it."""
    if not f.ext:
        return (f.id - V_FIRST) >> 2
    if f.id in T_ANY:
        return (f.id & 0xF) - 4
    if f.id in BAL_STATUS:
        return (f.id & 0xF) - 5
    return None


def raw_cells(f):
    b = f.data
    return [(b[1] >> 4) | (b[2] << 4),
            b[3] | ((b[4] & 0x0F) << 8),
            (b[4] >> 4) | (b[5] << 4),
            b[6] | ((b[7] & 0x0F) << 8)]


def cells(f):
    """[(cell index 0-11, mV or None)]. None = not a real reading."""
    base = (f.id & 3) * 4
    return [(base + i, None if r == 0 or r + 1000 > 4400 else r + 1000)
            for i, r in enumerate(raw_cells(f))]


def temp(f):
    """(deg C, real reading?). Byte 5 = 0xDF means the CMU is still starting."""
    raw = ((f.data[5] & 0x0F) << 4) | (f.data[4] >> 4)
    return raw * 0.5 - 40, not (f.data[5] == 0xDF or raw >= 0xF0)


def balance_ids(cmu):
    base = 0x1A555412 if cmu < 5 else 0x1A5554A1
    return base + cmu * 2, base + cmu * 2 + 1


def balance_frames(cmu, on=()):
    """Both command frames for a CMU, bleeding the listed cells (0-11)."""
    d = bytearray(12) + b"\xFE" * 4
    for c in on:
        d[c] = 0x08
    a, b = balance_ids(cmu)
    return (a, bytes(d[:8])), (b, bytes(d[8:]))


def is_balance_id(fid, ext):
    return ext and (0x1A555400 <= fid <= 0x1A55541F or 0x1A5554A0 <= fid <= 0x1A5554BF)


def switches_on(fid, ext, data):
    return is_balance_id(fid, ext) and any(x not in (0x00, 0xFE) for x in data)


def mirror(f):
    """The same frame as if sent by the other 48-cell board (CMU 0-3 <-> 4-7)."""
    if not f.ext and V_FIRST <= f.id <= V_LAST:
        return f._replace(id=f.id ^ 0x10)
    if f.ext and T_FIRST <= f.id <= T_LAST:
        return f._replace(id=T_FIRST + (((f.id & 0xF) - 4) ^ 4))
    return None


# encoding, for the simulator
def encode_cells(raws):
    v = sum(r << s for r, s in zip(raws, (12, 24, 36, 48)))
    return v.to_bytes(8, "little")


def encode_temp(c):
    return (int(round((c + 40) * 2)) << 36).to_bytes(8, "little")
