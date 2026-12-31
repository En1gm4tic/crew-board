@echo off
setlocal EnableExtensions DisableDelayedExpansion
set "kit=%~dp0"
set "NoDefaultCurrentDirectoryInExePath=1"
set "PYLAUNCHER_ALLOW_INSTALL="
set "PYLAUNCHER_ALWAYS_INSTALL="
set "PYTHON_MANAGER_AUTOMATIC_INSTALL=false"
set "TCL_LIBRARY="
set "TK_LIBRARY="
set "TCLLIBPATH="
pushd "%SystemRoot%\System32" || exit /b 1
set "PATH=%SystemRoot%\System32;%SystemRoot%"
set "mode=--launch"
if /i "%~1"=="--cli" set "mode=--cli"
if /i "%~1"=="--setup-only" set "mode=--setup-only"
if not exist "%kit%crew.py" goto incomplete
set "python="
set "version="
for %%V in (15 14 13 12 11) do call :probe %%V
if not defined python goto missing
if "%mode%"=="--cli" goto cli
if not exist "%kit%desktop.py" goto fallback
"%python%" %version% -I -S -B "%kit%desktop.py" %mode%
if not errorlevel 1 goto success
:fallback
if "%mode%"=="--setup-only" goto incomplete
echo Desktop unavailable. Opening command-line setup instead.
:cli
"%python%" %version% -I -S -B "%kit%crew.py" setup
set "result=%errorlevel%"
goto wait

:probe
if defined python exit /b
set "candidate=%LocalAppData%\Programs\Python\Python3%1\python.exe"
call :check
if defined python exit /b
set "candidate=%ProgramFiles%\Python3%1\python.exe"
call :check
if defined python exit /b
set "version=-3.%1"
set "candidate=%SystemRoot%\py.exe"
call :check
if defined python exit /b
set "candidate=%LocalAppData%\Programs\Python\Launcher\py.exe"
call :check
if not defined python set "version="
exit /b

:check
if not exist "%candidate%" exit /b
"%candidate%" %version% -I -S -B -c "import sys; sys.exit(sys.version_info[:2] < (3,11))" >nul 2>&1
if not errorlevel 1 set "python=%candidate%"
exit /b

:incomplete
echo Extract the full Crew kit. Check that Python includes Tcl/Tk.
goto fail
:missing
echo Install Python 3.11 or newer for your account from https://www.python.org/downloads/windows/
echo Include Tcl/Tk. No admin rights or PATH change is needed.
:fail
set "result=1"
:wait
if not "%mode%"=="--setup-only" pause
popd
exit /b %result%
:success
popd
exit /b 0
