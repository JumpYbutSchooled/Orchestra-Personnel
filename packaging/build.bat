@echo off
rem Builds dist\Orchestra Personnel Setup.exe (no version in the name; it's inside the installer)
rem   1. runs the tests
rem   2. makes build\bundle: the app plus its own private Python (so users need no Python)
rem   3. packs it into an installer with Inno Setup 6 (https://jrsoftware.org/isdl.php)
rem Needs on the BUILD PC only: python.org Python 3.11+ (64-bit) and Inno Setup 6.
cd /d "%~dp0\.."
set PY=.venv\Scripts\python.exe
if not exist %PY% (
  python -m venv .venv || goto :err
  %PY% -m pip install -r requirements.txt || goto :err
)
echo Running tests...
%PY% -m pytest -q || goto :err
echo Making the program folder...
%PY% packaging\build_bundle.py || goto :err

set ISCC=
if exist "%ProgramFiles(x86)%\Inno Setup 6\ISCC.exe" set ISCC="%ProgramFiles(x86)%\Inno Setup 6\ISCC.exe"
if exist "%ProgramFiles%\Inno Setup 6\ISCC.exe" set ISCC="%ProgramFiles%\Inno Setup 6\ISCC.exe"
if exist "%LOCALAPPDATA%\Programs\Inno Setup 6\ISCC.exe" set ISCC="%LOCALAPPDATA%\Programs\Inno Setup 6\ISCC.exe"
if not defined ISCC (
  echo.
  echo Program folder made in build\bundle. Inno Setup 6 isn't installed, so no installer was made.
  echo Get it from https://jrsoftware.org/isdl.php and run this again.
  goto :end
)
for /f %%v in ('%PY% -c "import orchestra; print(orchestra.__version__)"') do set VER=%%v
%ISCC% /Q /DAppVersion=%VER% packaging\installer.iss || goto :err
echo.
echo Installer for version %VER%: dist\Orchestra Personnel Setup.exe
echo To publish it (installed copies then update themselves): packaging\release.bat
goto :end
:err
echo BUILD FAILED
exit /b 1
:end
