@echo off
cd /d "%~dp0"
pythonw "%~dp0tools\refit_headgear_gui.py" 2>nul || python "%~dp0tools\refit_headgear_gui.py"
