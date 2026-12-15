# Orchestra Personnel

Windows and Mac software for hiring players for each concert by email. Players never need an app or an
account: they get an email and answer by tapping **Accept** or **Decline** (which opens a
ready-to-send reply) or by just replying "yes" or "no".

## Download

These links always get the newest version:

| Computer | Download |
|---|---|
| **Windows** 10 or 11 | [Orchestra.Personnel.Setup.exe](https://github.com/JumpYbutSchooled/Orchestra-Personnel/releases/latest/download/Orchestra.Personnel.Setup.exe) (or [as a .zip](https://github.com/JumpYbutSchooled/Orchestra-Personnel/releases/latest/download/Orchestra.Personnel.Setup.zip) if .exe downloads are blocked) |
| **Mac** with an Apple chip (M1, M2, M3, M4...) | [Orchestra.Personnel.Mac-AppleSilicon.zip](https://github.com/JumpYbutSchooled/Orchestra-Personnel/releases/latest/download/Orchestra.Personnel.Mac-AppleSilicon.zip) |
| **Mac** with an Intel processor | [Orchestra.Personnel.Mac-Intel.zip](https://github.com/JumpYbutSchooled/Orchestra-Personnel/releases/latest/download/Orchestra.Personnel.Mac-Intel.zip) |

Not sure which Mac you have? Apple menu → *About This Mac*. Every version is listed under
[Releases](https://github.com/JumpYbutSchooled/Orchestra-Personnel/releases).

## What it does

- Create a concert → the top *N* players on each instrument's list are emailed from your Gmail.
- Replies are read from the Gmail inbox. Accept → on the roster and a confirmation email. Decline or no
  reply by the deadline → the next player on that list is emailed.
- It never over-invites: for every instrument, accepted + waiting ≤ needed.
- Pay = a fee for the player's position + travel (driving miles from their home address) +
  doubling/tripling + cartage.
- Excel: keep the player list in a live .xlsx file that stays in step with the app both ways; export rosters and payroll to .xlsx.

## Install

**Windows:** download the installer above and run it. Windows SmartScreen may warn that the publisher
is unknown, because the app isn't code-signed: choose *More info → Run anyway*. It installs for the
current user (no admin rights needed). If an older version is installed, the installer replaces it
and keeps your players, concerts and settings.

**Mac** (macOS 11 or newer): download the zip for your Mac, open it and drag **Orchestra Personnel**
into **Applications** (it has to be there to update itself). The app isn't notarized by Apple, so
the first time:
1. Double-click it. macOS says it can't check it for malware. Click *Done* (or *OK*).
2. Open *System Settings → Privacy & Security*, scroll down to "Orchestra Personnel was blocked..." and
   click *Open Anyway*, then enter your Mac password.

After that it opens normally. The Gmail app password is kept in the Mac's Keychain; after an update,
macOS may ask once whether Orchestra Personnel may use it: enter your Mac password and click *Always Allow*.

**Updates are automatic.** The app checks for a new version when it starts and every 6 hours,
downloads it in the background and shows *Version x is ready* with a *Restart and update* button. If
you just close the app instead, it installs then. *Settings → Updates → Check now* checks straight away.

Your data lives in `%APPDATA%\Orchestra Personnel` on Windows and
`~/Library/Application Support/Orchestra Personnel` on a Mac, and survives updates and uninstalling.
Settings → *Download a backup* saves a copy of the database.

---

The source code is private. This repository holds the downloads.
