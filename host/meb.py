"""VW MEB slave board protocol. The byte layout follows Tom de Bree's VW-bms.

A board reports up to four modules. Each module has a CMU number here: 0-3 for the
board at 0x1C0, 4-7 at 0x1D0, and -4 to -1 at 0x1B0.
"""
from collections import namedtuple

Frame = namedtuple("Frame", "t id ext data")     # t = seconds

V_FIRST = 0x1C0                                  # voltages from CMU 0
V_ANY = range(0x1B0, 0x1F0)
T_ANY = range(0x1A5555F0, 0x1A5555FF)
STATUS = range(0x16A95471, 0x16A9547F)


def is_voltage(f):
    """Three frames per module, four cells each. The fourth frame is unused."""
    return not f.ext and f.id in V_ANY and (f.id & 3) != 3 and len(f.data) == 8


def is_temp(f):
    return f.ext and f.id in T_ANY and len(f.data) == 8


def is_meb(f):
    return (not f.ext and f.id in V_ANY) or (f.ext and (f.id in T_ANY or f.id in STATUS))


def cmu_of(f):
    """CMU number of a voltage or temperature frame."""
    return (f.id & 0xF) - 4 if f.ext else (f.id - V_FIRST) >> 2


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
    """(deg C, real reading?). Byte 5 = 0xDF means there is no reading."""
    raw = ((f.data[5] & 0x0F) << 4) | (f.data[4] >> 4)
    return raw * 0.5 - 40, not (f.data[5] == 0xDF or raw >= 0xF0)


def balance_off(cmu):
    """The two frames that switch all balancing off for CMU 0-7."""
    first = (0x1A555412 if cmu < 5 else 0x1A5554A1) + cmu * 2
    return (first, bytes(8)), (first + 1, bytes(4) + b"\xFE" * 4)
