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

Not sure which Mac you have? Apple menu → *About This Mac*. Step-by-step instructions are under
[Install](#install) below and on the [latest release](https://github.com/JumpYbutSchooled/Orchestra-Personnel/releases/latest).
Once it's installed it updates itself.

## What it does

- Create a concert → the top *N* players on each instrument's list are emailed from your Gmail.
- Replies are read from the Gmail inbox. Accept → on the roster and a confirmation email. Decline or no
  reply by the deadline → the next player on that list is emailed.
- It never over-invites: for every instrument, accepted + waiting ≤ needed.
- Pay = a fee for the player's position (section, core section, principal, associate concertmaster,
  concertmaster) + travel (driving miles from their home address, between a minimum and maximum) +
  doubling/tripling + cartage.
- Excel: keep the player list in a live .xlsx file that stays in step with the app both ways; export rosters and payroll to .xlsx.

## Install

**From the installer** (on a normal 64-bit Windows 10/11 PC): download
[Orchestra Personnel Setup.exe](https://github.com/JumpYbutSchooled/Orchestra-Personnel/releases/latest/download/Orchestra.Personnel.Setup.exe)
(always the newest version) and run it.
If an older version is already installed, the installer finds it, closes it if it's open, and replaces it.
Players, concerts and settings are kept.

**Updates are automatic.** The installed app checks this repo's latest release at start-up and every
6 hours, downloads a newer installer in the background, and shows *Version x is ready* with a
*Restart and update* button. If you just close the app instead, it installs quietly then. Your data
is kept. *Settings → Updates → Check now* checks straight away.
Python is **not** needed: the program brings its own private copy, which doesn't touch or see any
other Python on the PC. It installs for the current user (no admin rights needed) and adds a Start-menu entry and, if you tick
the box, a desktop shortcut. Windows SmartScreen may warn that the publisher is unknown, because the app isn't
code-signed. Choose *More info → Run anyway*.

**On a Mac** (macOS 11 or newer): from the [latest release](https://github.com/JumpYbutSchooled/Orchestra-Personnel/releases/latest)
download `Orchestra.Personnel.Mac-AppleSilicon.zip` (Macs with an M1/M2/M3/M4... chip: Apple menu →
*About This Mac* says "Chip") or `Orchestra.Personnel.Mac-Intel.zip` (it says "Processor ... Intel").
Open the zip and drag **Orchestra Personnel** into **Applications**. It has to be in Applications to
update itself.

The app isn't notarized by Apple (that needs a paid Apple developer account), so the first time:
1. Double-click it. macOS says it can't check it for malware. Click *Done* (or *OK*).
2. Open *System Settings → Privacy & Security*, scroll down to "Orchestra Personnel was blocked..." and
   click *Open Anyway*, then enter your Mac password.

After that it opens normally. Updates install the same way as on Windows (they don't need this again).
The Gmail app password is kept in the Mac's Keychain. After an update, macOS may ask once whether
Orchestra Personnel may use it: enter your Mac password and click *Always Allow*.

**From source** (any computer with Python 3.11+): double-click `Start.bat` on Windows or `Start.command`
on a Mac. The first run installs what it needs.

Data (database, logs) lives in `%APPDATA%\Orchestra Personnel` on Windows and
`~/Library/Application Support/Orchestra Personnel` on a Mac, and survives updates and uninstalling.
Settings → *Download a backup* saves a copy of the database.

## First-time setup (in the app)

1. **Settings → Email**: enter the Gmail address and a Gmail **app password**. The Settings page has
   the steps, which need 2-Step Verification on the account. Press *Send test email*.
   Not ready yet? Choose **Test mode**: nothing is sent, and emails show under *Test emails*.
2. **Players → Excel file**: *Download template* (it opens a Save dialog; it comes filled in with any
   players you already have), fill it in in Excel, then *Link file…* and pick it. From then on the
   file is **live**:
   - changes made in the app (add, edit, delete, import) are written to the file;
   - changes saved in Excel come into the app within a few seconds, and an open Players page reloads.

   Rows are matched by the ID column the app fills in. Only what was changed in the file is applied,
   so Excel saving an older copy doesn't undo changes made in the app meanwhile. While the file is open
   in Excel, Windows won't let the app write to it: the Players page shows that its changes are waiting,
   and they're saved when you close the file. A row deleted from the file deletes the player (or, if they
   have invitation history, sets them inactive). An emptied sheet is ignored. Rows with mistakes are
   listed on the page and left alone. Your own extra columns (Phone, Notes...) stay with each player.
   *Unlink* stops syncing and deletes nothing. *Import a file once* is still there for a one-off import.
   Each player can have a home address (for real driving miles), a **Core member** tick, and a
   position. Rank 1 is asked first. Typing a rank that's already taken moves that player and the ones
   below down one. If two players still share a rank (from a file, say), the Players page points it out
   and the one added first is asked first.
3. **Settings → Pay**: the travel rate per mile, minimum and maximum miles, whether to pay only the
   miles over the minimum or every mile, one way or round trip, and the doubling, tripling and cartage
   amounts (plus which instruments get cartage automatically). Travel terms are copied into each new
   concert, so changing them later doesn't change concerts already made.
   **Settings → Driving distance**: with no key, addresses are looked up with the US Census Bureau's
   free address finder and routed with OpenStreetMap (the public OSRM server). With a Google Maps API
   key (Routes API; needs a Google billing account) Google is used instead. Results are saved, looked up
   in the background about once a second, and only addresses are sent. Until a player's route is known,
   or if they have no address, mileage is estimated from the zip code and marked *est.*
4. **Settings → Contacts**: the people listed at the bottom of every email.
5. **Concerts → New concert**: the form has these sections:
   - a message to players
   - the venue
   - the repertoire, each piece with an optional instrumentation code
   - the schedule of rehearsals and performances, each with a memo
   - links
   - the players needed: type a code like `2 2 2 2 - 4 3 3 1 - timp+2, piano, strings 10 8 6 6 5`
     and the counts fill in; leave it blank to use the most any piece needs
   - pay: section pay (not core), section pay (core), principal, associate concertmaster and
     concertmaster. Rates left blank are the same as section pay.

   *Create and send invitations* emails the top of each list straight away. *Save without sending* keeps
   it as a draft: nobody is invited until you press *Send invitations* on the concert page, and its pay can
   still be changed. *Send me a test copy*, on this form and on *Edit details*, emails you the invitation the first player on the list would get, marked TEST, without creating or saving anything. Each player's email says, piece by piece, whether
   their instrument plays. *Edit details* changes the program, schedule, links and message
   later; nothing is re-sent. *Email an update* sends a message (rehearsal order, parking...) to confirmed players and/or those still deciding, optionally for one instrument, with the full details below it. Players still deciding also get the Yes/No buttons. *Send me a test copy* emails you exactly what one of them will get, marked TEST, before you send it to everyone. Failed copies are retried automatically and listed on the concert page. In Test mode, *Test emails* shows each email the way players will see it.
   *Payroll* (on the concert page) lists each confirmed player's fee, travel and extras. There you can
   change a player's position for that concert, choose doubling or tripling, tick cartage, and
   *Save and export to Excel*.
   *Delete* (on the concert page) removes a concert with its roster, invitations and updates after asking
   first. Nobody is emailed, so send an update first if players need to know it's cancelled.

Replies are read every 30 seconds **while the program is open**, and a decline invites the next player straight away (*Check now* only makes it happen sooner). If it was closed, replies that
arrived before their deadline still count when you open it again. Invitations only expire after
the inbox has been read successfully. Replies the program can't understand (or that come from a
different address, or that look like a cancellation) wait under **Inbox** for you to decide.
Answers you get by phone or text can be entered with the *Accepted / Declined* buttons on the roster.

## Build the installer

Only the PC that builds needs these: 64-bit Python 3.11+ from python.org and [Inno Setup 6](https://jrsoftware.org/isdl.php).

```
packaging\build.bat
```

The build does three things:

1. It runs the tests.
2. `packaging/build_bundle.py` makes `build\bundle\Orchestra Personnel`:
   - `runtime\`: a trimmed copy of the official Python with only the packages the app needs.
   - `app\`: the program itself.

   It then checks that the bundle starts with no other Python visible.
3. Inno Setup packs that folder into `dist\Orchestra Personnel Setup.exe`, about 19 MB. The version
   is inside the installer, not in its name, so the "latest release" download link never changes.

The shortcuts run `runtime\pythonw.exe app\desktop.py`. Updating installs over the old version and
replaces the program files; the data in `%APPDATA%` is kept.

To release a new version:

1. Bump `__version__` in `orchestra/__init__.py` (the installer and the updater read it from there).
2. Run `packaging\build.bat`.
3. Commit, then run `packaging\release.bat`. It pushes and creates the GitHub release `v<version>` with
   the installer attached. Every installed copy then updates itself.
4. The Mac app is built by GitHub: publishing the release starts `.github/workflows/mac.yml`, which runs
   the tests on an Apple Silicon Mac and an Intel Mac, builds the app with PyInstaller
   (`packaging/mac/build_mac.sh`), smoke-tests it, and attaches `Orchestra.Personnel.Mac-AppleSilicon.zip`
   and `Orchestra.Personnel.Mac-Intel.zip` to the release about 10 minutes later. *Actions → Mac app → Run
   workflow* builds it without releasing (the zips and a screenshot are under *Artifacts*).

The updater (`orchestra/updater.py`) runs only in the installed app. The silent installer waits for the app to
close (it's started by the app itself), and `/RELAUNCH=1` reopens the app afterwards.
Database columns added in a new version are added to existing databases automatically (`models.ensure_schema`).

## Server mode (optional)

The same code still runs as a hosted web app (`wsgi.py`) with web Accept/Decline links
(`REPLY_MODE=web`) and Resend or Gmail for email. See `.env.example`.

## How it works

| File | What it does |
|---|---|
| `desktop.py` | The desktop window (pywebview + a local server on 127.0.0.1 with a one-time launch key) |
| `orchestra/invites.py` | Invite / cascade logic, expiry, email retries, scheduler tick |
| `orchestra/gmail.py` | Gmail sending (SMTP) and reading replies (IMAP, read-only) |
| `orchestra/replies.py` | Working out what a reply means and applying it |
| `orchestra/excel.py` | .xlsx import and export |
| `orchestra/player_file.py` | The live players file: template, linking, two-way sync (polled every 4 s) |
| `orchestra/settings.py`, `secret_box.py` | Settings page storage; the app password is encrypted with Windows DPAPI |
| `orchestra/models.py` | Player, Concert, ConcertSlot, Invitation, InboxItem |

- **No over-inviting, even with simultaneous replies.** Every change to an instrument's invitations
  starts by locking that slot's row. A unique (concert, player) constraint means nobody is invited twice.
- **Matching replies:** each invitation has a short code, e.g. `[ref:K7PQ2MXA]`. It's in the subject and
  also in the email's Message-ID, so a reply is matched even if the player edits the subject.
- **Bounces** (a bad address) pass the spot to the next player. **Out-of-office** replies are ignored.
- **Email setup problems** (no/wrong app password) never give a player's spot away; sends retry until it's fixed.
- **Distance** is the driving distance from the player's address to the venue address (`orchestra/routing.py`,
  cached in the DistanceCache table and refreshed by a background job every 60 s). Without an address, or
  until the route is known, it's the straight-line distance between zip centroids × road factor (default 1.2).
- **Pay** is worked out in `orchestra/pay.py`. Per-concert changes made on the Payroll page (position,
  doubling, cartage) are stored on the invitation.

## Tests

```
.venv\Scripts\python -m pytest
```

## Zip data

`data/us_zips.csv` is built from the GeoNames postal-code dump (https://www.geonames.org),
licensed CC BY 4.0.
