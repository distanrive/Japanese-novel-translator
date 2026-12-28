@echo off
setlocal
set "PROJECT=%~dp0godot_gui"

rem Search order: explicit env -> project tools\godot -> common install -> PATH.
set "GODOT_BIN="
if defined GODOT if exist "%GODOT%" set "GODOT_BIN=%GODOT%"
if not defined GODOT_BIN if defined GODOT_EXE if exist "%GODOT_EXE%" set "GODOT_BIN=%GODOT_EXE%"
if not defined GODOT_BIN if defined GODOT_CONSOLE_EXE if exist "%GODOT_CONSOLE_EXE%" set "GODOT_BIN=%GODOT_CONSOLE_EXE%"
if not defined GODOT_BIN if exist "%~dp0tools\godot\Godot_v4.7.2-stable_win64.exe" set "GODOT_BIN=%~dp0tools\godot\Godot_v4.7.2-stable_win64.exe"
if not defined GODOT_BIN if exist "%~dp0tools\godot\Godot_v4.7.2-stable_win64_console.exe" set "GODOT_BIN=%~dp0tools\godot\Godot_v4.7.2-stable_win64_console.exe"
if not defined GODOT_BIN if exist "D:\Program Files\Godot_v4.7.2-stable_win64\Godot_v4.7.2-stable_win64.exe" set "GODOT_BIN=D:\Program Files\Godot_v4.7.2-stable_win64\Godot_v4.7.2-stable_win64.exe"
if not defined GODOT_BIN if exist "%ProgramFiles%\Godot_v4.7.2-stable_win64\Godot_v4.7.2-stable_win64.exe" set "GODOT_BIN=%ProgramFiles%\Godot_v4.7.2-stable_win64\Godot_v4.7.2-stable_win64.exe"
if not defined GODOT_BIN for /f "delims=" %%G in ('where Godot_v4.7.2-stable_win64.exe 2^>nul') do set "GODOT_BIN=%%G"

if not defined GODOT_BIN (
    echo Godot 4.7.2 was not found. Fix by doing one of the following:
    echo   1. Set GODOT or GODOT_EXE to Godot_v4.7.2-stable_win64.exe
    echo   2. Extract the official Windows build to %~dp0tools\godot
    echo   3. Add Godot_v4.7.2-stable_win64.exe to PATH
    pause
    exit /b 1
)
if not exist "%PROJECT%\project.godot" (
    echo Godot project not found: %PROJECT%\project.godot
    echo Keep godot_gui\project.godot next to run_gui.bat.
    pause
    exit /b 1
)
if not exist "%PROJECT%\.godot\global_script_class_cache.cfg" (
    echo Importing Godot resources for first run...
    "%GODOT_BIN%" --headless --import --path "%PROJECT%"
    if errorlevel 1 (
        echo Godot resource import failed. Open the project in the Godot editor once.
        pause
        exit /b 1
    )
)
start "" "%GODOT_BIN%" --path "%PROJECT%" %*
