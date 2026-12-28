@echo off
setlocal
set "ENV_NAME=novel-translator"
set "PY="
if defined NOVEL_TRANSLATOR_PYTHON if exist "%NOVEL_TRANSLATOR_PYTHON%" set "PY=%NOVEL_TRANSLATOR_PYTHON%"
if not defined PY if exist "%~dp0.venv\Scripts\python.exe" set "PY=%~dp0.venv\Scripts\python.exe"
if not defined PY if defined CONDA_PREFIX if exist "%CONDA_PREFIX%\python.exe" set "PY=%CONDA_PREFIX%\python.exe"
if not defined PY if exist "%USERPROFILE%\.conda\envs\%ENV_NAME%\python.exe" set "PY=%USERPROFILE%\.conda\envs\%ENV_NAME%\python.exe"
if not defined PY if exist "C:\ProgramData\Anaconda3\envs\%ENV_NAME%\python.exe" set "PY=C:\ProgramData\Anaconda3\envs\%ENV_NAME%\python.exe"
if not defined PY if exist "C:\ProgramData\Miniconda3\envs\%ENV_NAME%\python.exe" set "PY=C:\ProgramData\Miniconda3\envs\%ENV_NAME%\python.exe"
if not defined PY if exist "%USERPROFILE%\anaconda3\envs\%ENV_NAME%\python.exe" set "PY=%USERPROFILE%\anaconda3\envs\%ENV_NAME%\python.exe"
if not defined PY if exist "%USERPROFILE%\miniconda3\envs\%ENV_NAME%\python.exe" set "PY=%USERPROFILE%\miniconda3\envs\%ENV_NAME%\python.exe"
if not defined PY (
    echo Python 3.12 was not found. Fix by doing one of the following:
    echo   1. Set NOVEL_TRANSLATOR_PYTHON to the python.exe full path
    echo   2. Create .venv in the project root
    echo   3. Run scripts\setup_env.ps1 to create the novel-translator Conda env
    pause
    exit /b 1
)
"%PY%" "%~dp0main.py" %*
exit /b %errorlevel%
