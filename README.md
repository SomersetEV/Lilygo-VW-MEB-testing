# VW MEB BMS board reader

Plug a VW MEB slave board (the BMS board that connects to the battery modules) into your computer and see its cell voltages and temperatures. It also tells you which type of board you have.

You can test a board on its own or with modules connected. The reader never switches cell balancing on.

```
BOARD 1C0: modules 1-4, 12-cell type, 0Z1140F BE1d
DATA OK: 1 board, 4 modules, 48 cells, 4 temperatures

Module    Voltage   Lowest    Highest   Temp
1          42.43 V   3.533 V   3.539 V   12.0 C
2          42.46 V   3.519 V   3.543 V   11.5 C
3          42.45 V   3.536 V   3.539 V   11.5 C
4          42.47 V   3.536 V   3.542 V   12.0 C
```

It shows every cell's voltage below that.

## What you need

- A VW MEB slave board, and modules if you want voltages
- A LilyGo T-CAN485 and a USB cable that carries data
- A 12 V supply, ideally with a current limit
- A multimeter
- A Windows PC with [Python 3](https://www.python.org/downloads/). Tick **Add python.exe to PATH** when installing

## 1. Set up the LilyGo (once)

1. On this page, click **Code**, then **Download ZIP**, and unzip it.
2. Plug in the LilyGo. Unplug any other ESP32 boards, so the wrong one isn't flashed.
3. Double-click **Flash LilyGo.bat**.

This replaces whatever is on the LilyGo. It needs an internet connection the first time.

## 2. Wire up the board, with no modules yet

**Check the pins against your own board or harness before switching on.** These come from a single [comment on EVcreate](https://www.evcreate.com/using-volkswagen-meb-battery-modules/), for the black 12-way connector:

| Board pin | Believed to be | Connect to |
|---|---|---|
| 1 | Ground | 12 V supply negative **and** LilyGo GND |
| 7 | CAN H | LilyGo CAN H |
| 9 | CAN L | LilyGo CAN L |
| 11 | 12 V | 12 V supply positive, limited to 0.5 A |
| 5 | Unknown | Leave unconnected |

With everything off, measure between CAN H and CAN L. It should be about 60 ohms. If it's about 120, add a 120 ohm resistor across the two wires. If it's much higher, add two.

## 3. See which type of board it is

1. Double-click **Read BMS.bat**.
2. Switch on the 12 V.
3. Note whether the **BOARD** line says **8-cell** or **12-cell**.

With no modules, it's normal to see **PROBLEM** and "no cell voltages". If you only wanted to identify the board, you're done.

## 4. Connect modules and read them

> **Danger: modules are always live.** Four 12-cell modules joined in series make about 175 V. Leave their main terminals unconnected from each other, and keep them clear of the 12 V ground and the computer.

> **Never plug an 8-cell board into 12-cell modules.** One of its inputs then sees several cells in series. Match the sense cables to the modules too: the wrong cable can blow a module's internal fuses.

1. Measure each module with the multimeter and write it down.
2. Switch off the 12 V, plug in the sense cables, then switch it back on.
3. The readings are good if:
   - the screen says **DATA OK**, with the right number of modules and cells
   - each module's voltage is within 0.2 V of your multimeter
   - the temperatures look right for the room

There's a printable version with a wiring diagram in [MEB BMS test guide.pdf](MEB%20BMS%20test%20guide.pdf).

## Boards seen so far

| Type | Code on screen | Part number ends | Addresses seen |
|---|---|---|---|
| 12-cell, four modules | BE1d | 140D, 140E, 140F | 1B0, 1C0, 1D0 |
| 8-cell, four modules | BE1e | 140F | 1C0, 1D0 |
| 8-cell, four modules | BE5e | 140K | 1B0, 1C0, 1D0 |
| 12-cell, one module | BE1b | 140BC, 140BD, 140BE | 1B0 |

- **140F comes in both 8-cell and 12-cell versions**, so don't go by the part number alone.
- **Module numbers come from the address:** 1C0 is 1-4, 1D0 is 5-8 and 1B0 is 9-12. The 1B0 numbering is a guess.
- **Several boards can be read together** if their addresses are different.
- **Only the 12-cell board at 1C0 has been tested with the right modules connected.** The others have only been tested on their own, so check their voltages with a multimeter.

## If something goes wrong

| The screen says | What to do |
|---|---|
| Python was not found | Install Python, ticking **Add python.exe to PATH** |
| Waiting for the LilyGo | Try another USB cable, and close any other program using the LilyGo. If it says nothing answered, flash it again |
| Several USB serial ports | Unplug the others |
| Nothing is answering on the CAN wires | Check the 12 V and ground, whether CAN H and CAN L are swapped, and the 60 ohms |
| Something is answering, but there are no readings | The CAN wiring is fine, but the board isn't waking up |
| No cell voltages | Normal with no modules. Otherwise, check the sense cables |
| Nothing from module... | Switch off the 12 V, then check that module's sense cable |
| No reading from cell..., or not a sensible voltage | A loose sense cable or a blown fuse in the module |
| Two boards are using the same address | Read them one at a time |

## Reporting a board

Every session is saved in the `logs` folder. If your board isn't in the table or doesn't read properly, [open an issue](../../issues) with the log, a photo of the board's label and what it came from.

## More

- **Mac or Linux (untested):** run `pip install pyserial`, then `python host/read_bms.py`.
- **Building the firmware yourself:** use ESP-IDF 6.0.1 in the `firmware` folder.
- **Developer tests:** these are on the [testing branch](../../tree/testing).
- **Credit:** the message format comes from Tom de Bree's [VW-bms](https://github.com/Tom-evnut/VW-bms).
