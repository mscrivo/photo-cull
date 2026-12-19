@echo off
rem Double-click to choose a photo folder, or drag a folder onto this file. Installs what it needs the first time.
setlocal
cd /d "%~dp0"
set "PATH=%PATH%;%LOCALAPPDATA%\Microsoft\WinGet\Links"
set "MISSING="
call :check uv astral-sh.uv
call :check ffprobe Gyan.FFmpeg
call :check windows_czkawka_cli qarmin.czkawka.cli
if not defined MISSING goto run

echo photo-cull needs these free tools, installed with Microsoft's winget:
echo    %MISSING%
echo Continuing also accepts their licence terms. To cancel, close this window.
pause
where /q winget || (echo winget is missing. Install "App Installer" from the Microsoft Store, then try again. & goto end)
for %%i in (%MISSING%) do call winget install --id %%i -e --source winget --accept-source-agreements --accept-package-agreements
rem winget may have extended PATH, which this window has not seen yet
for /f "usebackq delims=" %%p in (`powershell -NoProfile -Command "[Environment]::GetEnvironmentVariable('Path','User')"`) do set "PATH=%PATH%;%%p"
set "MISSING="
call :check uv astral-sh.uv
call :check ffprobe Gyan.FFmpeg
call :check windows_czkawka_cli qarmin.czkawka.cli
if defined MISSING (echo Could not install: %MISSING%. Restart the PC and try again. & goto end)

:run
call uv run --quiet --locked app.py %*
:end
echo.
pause
exit /b

:check
where /q %1 || set "MISSING=%MISSING% %2"
exit /b 0
