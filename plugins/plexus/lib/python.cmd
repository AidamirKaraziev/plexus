:; exec /bin/sh "$(dirname "$0")/runtime.sh" "$@"
@echo off
setlocal EnableExtensions DisableDelayedExpansion
set "PYTHONUTF8=1"
set "PYTHONNOUSERSITE=1"
set "PYTHONPATH="
set "PYTHONHOME="
if not defined PLEXUS_RUNTIME_HOME set "PLEXUS_RUNTIME_HOME=%LOCALAPPDATA%\Plexus\runtime"
set "arch=x86_64"
if /I "%PROCESSOR_ARCHITECTURE%"=="ARM64" set "arch=aarch64"
if /I "%PROCESSOR_ARCHITEW6432%"=="ARM64" set "arch=aarch64"
set "target=%arch%-pc-windows-msvc"
set "build=3.12.16+20261215"
set "dest=%PLEXUS_RUNTIME_HOME%\%build%-%target%"
set "exe=%dest%\python.exe"
if exist "%exe%" goto run
if "%PLEXUS_MANAGED_PYTHON%"=="1" goto fetch
where py.exe >nul 2>nul || goto fetch
py.exe -3 -I -c "import sys,tomllib;sys.exit(sys.version_info < (3,11))" >nul 2>nul || goto fetch
py.exe -3 %*
exit /b %errorlevel%

:fetch
if not exist "%PLEXUS_RUNTIME_HOME%" mkdir "%PLEXUS_RUNTIME_HOME%"
set "stage=%PLEXUS_RUNTIME_HOME%\tmp-%RANDOM%-%RANDOM%"
mkdir "%stage%" || exit /b 1
set "archive=%stage%\python.tar.gz"
set "expected=51ce1061f62891598a63d3adefd55d4e6381ac82f2d2dbc7fe352511789831da"
if "%arch%"=="aarch64" set "expected=64477f2573a4acc1c61310ea50e5d02320da04c0529a61e1f93bc52325b53fcc"
"%SystemRoot%\System32\curl.exe" -q -fsSL --retry 2 --connect-timeout 10 --max-time 120 "https://github.com/astral-sh/python-build-standalone/releases/download/20261215/cpython-%build%-%target%-install_only_stripped.tar.gz" -o "%archive%" || goto failed
"%SystemRoot%\System32\WindowsPowerShell\v1.0\powershell.exe" -NoProfile -NonInteractive -Command "$ErrorActionPreference='Stop'; $sha=[Security.Cryptography.SHA256]::Create(); $file=[IO.File]::OpenRead($env:archive); try { $hash=[BitConverter]::ToString($sha.ComputeHash($file)).Replace('-','') } finally { $file.Dispose(); $sha.Dispose() }; if ($hash -ne $env:expected) { exit 1 }" || goto failed
rem Windows tar may replace Cyrillic characters in absolute paths with '?'.
pushd "%stage%" || goto failed
"%SystemRoot%\System32\tar.exe" -xzf python.tar.gz
set "tar_status=%errorlevel%"
popd
if not "%tar_status%"=="0" goto failed
"%stage%\python\python.exe" -I -c "import ssl, tomllib" || goto failed
"%SystemRoot%\System32\WindowsPowerShell\v1.0\powershell.exe" -NoProfile -NonInteractive -Command "try { [IO.Directory]::Move([IO.Path]::Combine($env:stage,'python'), $env:dest) } catch { if (-not [IO.File]::Exists($env:exe)) { throw } }" || goto failed
if not exist "%exe%" goto failed
rmdir /s /q "%stage%"
:run
"%exe%" %*
exit /b %errorlevel%
:failed
rmdir /s /q "%stage%"
if exist "%exe%" goto run
echo Plexus: Python download, SHA-256 verification or extraction failed. 1>&2
exit /b 1
