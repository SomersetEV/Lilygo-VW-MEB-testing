"""Builds the real STM32-canbridge code into a DLL and wraps it."""
import ctypes as C
import os
import subprocess
from pathlib import Path

HERE = Path(__file__).resolve().parent / "bridge"
SRC = Path(os.environ.get("CANBRIDGE_SRC", Path(__file__).resolve().parents[2] / "STM32-canbridge" / "source"))
DLL = HERE / "canbridge.dll"

MEB_BUS, VCU_BUS = 0, 1


def build():
    inputs = [HERE / "harness.c", HERE / "shim.h"]
    inputs += [SRC / "Src" / n for n in ("meb_bms.c", "soc.c", "simpbms_tx.c")]
    inputs += [SRC / "Inc" / n for n in ("meb_bms.h", "soc.h", "simpbms_tx.h", "bms_config.h")]
    for p in inputs:
        if not p.exists():
            raise SystemExit(f"Missing {p}\nSet CANBRIDGE_SRC to the canbridge 'source' folder.")
    if DLL.exists() and DLL.stat().st_mtime > max(p.stat().st_mtime for p in inputs):
        return
    cmd = ["gcc", "-shared", "-O1", "-Wall", "-static-libgcc", "-include", str(HERE / "shim.h"),
           "-I", str(SRC / "Src"), "-I", str(SRC / "Inc"), str(HERE / "harness.c"), "-o", str(DLL)]
    r = subprocess.run(cmd, capture_output=True, text=True)
    if r.returncode:
        raise SystemExit("gcc failed:\n" + r.stderr)
    if r.stderr.strip():
        print(r.stderr)


class Canbridge:
    """The canbridge's MEB, SoC and SimpBMS code. Its state is global, so one at a time."""

    def __init__(self):
        build()
        self.d = C.CDLL(str(DLL))
        self.d.hb_rx.argtypes = [C.c_uint32, C.c_int, C.c_int, C.c_char_p, C.c_uint32]
        self.d.hb_task.argtypes = [C.c_uint32, C.c_int]
        self.d.hb_alive.argtypes = [C.c_uint32]
        self.num_cmus = self.d.hb_num_cmus()
        self.cells_per_cmu = self.d.hb_cells_per_cmu()
        self.timeout_ms = self.d.hb_timeout_ms()
        self.reset()

    def reset(self):
        self.d.hb_init()

    def rx(self, f, now_ms):
        self.d.hb_rx(f.id, int(f.ext), len(f.data), bytes(f.data), now_ms)

    def task(self, now_ms, balance=False):
        self.d.hb_task(now_ms, int(balance))
        out = []
        bus, fid, ext, data = C.c_int(), C.c_uint32(), C.c_int(), (C.c_uint8 * 8)()
        while self.d.hb_pop_tx(C.byref(bus), C.byref(fid), C.byref(ext), data):
            out.append((bus.value, fid.value, bool(ext.value), bytes(data)))
        return out

    def alive(self, now_ms):
        return bool(self.d.hb_alive(now_ms))

    def stats(self):
        a = (C.c_float * 7)()
        self.d.hb_stats(a)
        return dict(zip(("min_mv", "max_mv", "pack_mv", "low_c", "high_c", "chg_a", "dis_a"), a))

    def cells(self):
        n = self.num_cmus * self.cells_per_cmu
        a, s = (C.c_float * n)(), (C.c_uint8 * n)()
        self.d.hb_cells(a, s)
        return [v if k else None for v, k in zip(a, s)]

    def temps(self):
        a, s = (C.c_float * self.num_cmus)(), (C.c_uint8 * self.num_cmus)()
        self.d.hb_temps(a, s)
        return [v if k else None for v, k in zip(a, s)]
