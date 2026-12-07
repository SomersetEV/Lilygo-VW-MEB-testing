# VW MEB slave board bench test

Checks that the [STM32-canbridge](../STM32-canbridge) code works with a real MEB slave board. A LilyGo T-CAN485 acts as a USB-CAN adapter. The tests run on the PC, using the canbridge's own `meb_bms.c`, `soc.c` and `simpbms_tx.c`.

## Quick start

Wire up as in `MEB BMS test guide.pdf`, plug in the LilyGo and double-click **Read BMS.bat**. It shows live cell voltages and temperatures and says whether they look right. It reads every board type below, one board or several together. Everything below is the detailed version.

## Before the bench: flash the LilyGo

Plug it in over USB, then in PowerShell:

```powershell
C:\esp\v6.0.1\esp-idf\export.ps1
cd "C:\Users\benay\Documents\GitHub\Lilygo VW MEB testing\firmware"
idf.py flash
cd ..\host
python meb_test.py link
```

`link` should pass with nothing connected to CAN. If there are several COM ports, add `-p COM5` to `idf.py` and `--port COM5` to the tests.

## Wiring

**Confirm the slave board's pinout before powering it.** The only one found is an unconfirmed [comment on EVcreate](https://www.evcreate.com/using-volkswagen-meb-battery-modules/) for the black 12-way connector:

| Pin | Believed to be | Connect to |
|---|---|---|
| 1 | Ground | 12 V supply negative **and** LilyGo GND |
| 7 | CAN-H | LilyGo CAN H |
| 9 | CAN-L | LilyGo CAN L |
| 11 | 12 V permanent | Current-limited 12 V supply (start at 0.5 A) |
| 5 | Unknown signal | Leave open |

1. **Modules are always live**, and four in series is about 175 V. Leave the modules' power terminals unconnected from each other for this test.
2. **Measure each module with a multimeter** and write the four voltages down.
3. **Use 12-cell cables on 12-cell modules.** An 8-cell cable without its keying shroud can blow a 12-cell module's sense fuses.
4. **With everything off, measure CAN-H to CAN-L.** You want about 60 ohm. At 120, switch the LilyGo's terminator on. If it's open, you need two 120 ohm resistors.
5. Plug in the module sense cables, then CAN, then 12 V.

## Run the tests

From the `host` folder:

| Step | Command | What you do |
|---|---|---|
| 1 | `python meb_test.py auto` | Nothing. About a minute |
| 2 | `python meb_test.py decode --meter 44.1 44.2 44.1 44.0` | Type in your four readings |
| 3 | `python meb_test.py startup` | Turn the slave's 12 V off and on when told |
| 4 | `python meb_test.py dropout` | Unplug and reconnect CAN when told |
| 5 | `python meb_test.py balance --yes` | Optional. Bleeds the highest cell for 20 s |

`python meb_test.py monitor` shows live cells. Every run saves a log in `logs/` that SavvyCAN can open.

Only step 5 ever switches balancing on. If the script or USB fails mid-bleed, the LilyGo sends the off command itself after 2 s, as long as it still has power. If in doubt, turn off the slave's 12 V.

## If something fails

| Message | Likely cause |
|---|---|
| Frames not being acknowledged | No power or ground at the slave, CAN-H/L swapped, or no termination |
| Something IS acknowledging | Wiring is good but the board isn't talking: look at pin 5 or another wake input |
| Bus errors but no frames | CAN-H/L swapped, wrong termination, or not 500k |
| Only 0x0BA woke the board | The canbridge needs to send 0x0BA |
| IDs the canbridge ignores | Different slave board from the one the code expects |
| Expected 4 CMUs | A module isn't plugged in, or the board has a different layout. `--cmus N` changes the number expected |
| CANBRIDGE BUG: false temperature | The canbridge should skip temperature frames where byte 5 is 0xDF |
| Use this board only on 8-cell modules | On 12-cell modules, one of its inputs sees several cells in series. Switch off and unplug it |
| Can't use this board yet | The reader can read it, but the canbridge can't: wrong address or 8-cell |
| Two boards are using the same address | They can't share one CAN bus. Read them one at a time |
| Nothing answered on the COM port | Firmware not flashed, or SavvyCAN has the port open |

## What to expect

One board should appear as four CMUs of 12 cells, either CMUs 1-4 (0x1C0-0x1CE) or 5-8 (0x1D0-0x1DE). The canbridge needs all eight, so the tests copy this board's data to stand in for the missing one.

**Don't expect the real canbridge to work with one board:** it sends Zombie nothing until it hears all 8 CMUs.

## The boards

| Address | Shown as modules | Canbridge reads it? |
|---|---|---|
| 0x1C0 | 1-4 | Yes |
| 0x1D0 | 5-8 | Yes |
| 0x1B0 | 9-12, or just 9 on a single-module board | No |

Boards come as 12-cell x 4 modules, 8-cell x 4 and 12-cell x 1. The part number alone doesn't give the type, so check the code the reader shows after it: BE1d is 12-cell x 4, BE1e and BE5e are 8-cell x 4, and BE1b is a single module. These come from the boards tested on 7 December 2026. The module numbers for 0x1B0 are an assumption.

Only `read_bms.py` handles every type. The `meb_test.py` tests still check for what the canbridge can use.

## Using SavvyCAN instead

Connect to the LilyGo as a GVRET serial device and load `host/meb.dbc`. Only one program can use the COM port at a time.

## Without hardware

`python meb_test.py auto --sim` runs against a simulated board; `sim.py` lists faults to try. `python -m unittest test_offline` checks the tests themselves.
