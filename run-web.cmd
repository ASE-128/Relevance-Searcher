@echo off
setlocal

rem ---- resolve project root from this script location (CWD-independent) ----
set "BASE=%~dp0"

rem ---- 1) prefer portable runtime at runtime\python\python.exe ----
set "PY=%BASE%runtime\python\python.exe"
if exist "%PY%" goto :use_py

rem ---- 2) legacy runtime\python.exe ----
set "PY=%BASE%runtime\python.exe"
if exist "%PY%" goto :use_py

rem ---- 3) fall back to python on PATH ----
set "PY=python"
where "%PY%" >nul 2>nul
if errorlevel 1 (
    echo [launcher] ERROR: no usable python found. Need CPython 3.12. 1>&2
    exit /b 1
)

:use_py
rem ---- version guard: must be 3.12 (_vendored deps are cp312 builds) ----
"%PY%" -c "import sys; raise SystemExit(0 if sys.version_info[:2] == (3,12) else 1)" >nul 2>nul
if errorlevel 1 (
    echo [launcher] WARNING: "%PY%" is not CPython 3.12; _vendored deps may fail to load. 1>&2
)

rem ---- run Web UI server (default 0.0.0.0:8765; extra args like --port are forwarded) ----
"%PY%" "%BASE%web_server.py" %*
exit /b %errorlevel%
