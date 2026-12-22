@echo off
title modPod
py -3.12 "%~dp0modpod-gui.py"
if errorlevel 1 pause
