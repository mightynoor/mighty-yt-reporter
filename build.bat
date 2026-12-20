@echo off
rem Builds "Mighty YT Reporter Setup.exe" in this folder.
cd /d "%~dp0"
if not exist .venv\Scripts\python.exe python -m venv .venv || exit /b 1
.venv\Scripts\python -m pip install --quiet pyinstaller==6.22.3 || exit /b 1
.venv\Scripts\python -m PyInstaller --noconfirm --onefile --windowed --noupx --icon icon.ico --name MightyYTReporter mighty_yt_reporter.py || exit /b 1
copy /y dist\MightyYTReporter.exe "Mighty YT Reporter Setup.exe" || exit /b 1
