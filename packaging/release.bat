@echo off
rem Publishes dist\Orchestra Personnel Setup.exe as a GitHub release (tag v<version>).
rem Installed copies check the latest release every few hours and update themselves.
rem   1. bump __version__ in orchestra\__init__.py
rem   2. packaging\build.bat
rem   3. commit your changes, then run this
rem Needs the GitHub CLI (gh), logged in to the account that owns the repo.
cd /d "%~dp0\.."
set PY=.venv\Scripts\python.exe
set GH=gh
where gh >nul 2>&1 || set GH="%LOCALAPPDATA%\gh-cli\bin\gh.exe"
for /f %%v in ('%PY% -c "import orchestra; print(orchestra.__version__)"') do set VER=%%v
if not exist "dist\Orchestra Personnel Setup.exe" (
  echo dist\Orchestra Personnel Setup.exe is missing. Run packaging\build.bat first.
  exit /b 1
)
%GH% release view v%VER% >nul 2>&1 && (
  echo Version %VER% is already released. Bump __version__ in orchestra\__init__.py and build again.
  exit /b 1
)
git diff --quiet HEAD -- || (
  echo There are uncommitted changes. Commit them first, so the release matches the code.
  exit /b 1
)
git push origin HEAD || exit /b 1
%GH% release create v%VER% "dist\Orchestra Personnel Setup.exe" --title "Orchestra Personnel %VER%" --generate-notes || exit /b 1
echo Released v%VER%. Installed copies will pick it up within a few hours (or Settings - Updates - Check now).
