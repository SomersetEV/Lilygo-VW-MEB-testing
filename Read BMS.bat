@echo off
title VW MEB BMS reader
mode con cols=100 lines=60
cd /d "%~dp0host"
python -c "import serial" 2>nul || python -m pip install pyserial
python read_bms.py
pause
