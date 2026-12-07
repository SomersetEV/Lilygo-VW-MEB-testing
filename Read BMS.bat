@echo off
title VW MEB BMS reader
mode con cols=100 lines=60
cd /d "%~dp0host"
python read_bms.py
pause
