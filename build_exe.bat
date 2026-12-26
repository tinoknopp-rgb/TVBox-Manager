@echo off
cd /d "%~dp0"
echo Baue TVBox-Manager.exe ...
py -m pip install --upgrade pyinstaller
py -m PyInstaller --onefile --noconsole --name TVBox-Manager tvbox_manager.py
echo.
echo Fertig: %~dp0dist\TVBox-Manager.exe
explorer dist
pause
