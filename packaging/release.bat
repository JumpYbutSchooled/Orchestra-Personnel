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
rem A zip of the installer too, for browsers and email that block .exe files.
if exist "dist\Orchestra Personnel Setup.zip" del "dist\Orchestra Personnel Setup.zip"
powershell -NoProfile -Command "Compress-Archive -LiteralPath 'dist\Orchestra Personnel Setup.exe' -DestinationPath 'dist\Orchestra Personnel Setup.zip'" || exit /b 1
git push origin HEAD || exit /b 1
rem The notes (how to download, per system) come first; GitHub adds the list of changes after them.
%GH% release create v%VER% "dist\Orchestra Personnel Setup.exe" "dist\Orchestra Personnel Setup.zip" --title "Orchestra Personnel %VER%" --notes-file packaging\release_notes.md --generate-notes || exit /b 1
echo Released v%VER%. Installed copies will pick it up within a few hours (or Settings - Updates - Check now).
echo The Mac app is built on GitHub and added to the release in about 5 minutes.
echo Share this link with new users: https://github.com/JumpYbutSchooled/Orchestra-Personnel/releases/latest
