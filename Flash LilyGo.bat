@echo off
title Flash LilyGo
cd /d "%~dp0"
echo Plug in the LilyGo, and unplug any other ESP32 boards.
pause
python -m pip install --quiet "esptool>=5"
python -m esptool --chip esp32 --baud 460800 write-flash 0x0 firmware\meb_can_adapter.bin
pause
