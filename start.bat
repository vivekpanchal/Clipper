@echo off
rem Starts Clipper and opens it in the browser. Close this window to stop the app.
cd /d "%~dp0"
start "" /b powershell -NoProfile -Command "Start-Sleep 4; Start-Process http://127.0.0.1:8765"
uv run clipper serve
pause
