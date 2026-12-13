"""Mac support: Keychain secrets, the data folder, Mac downloads and updates, Excel's lock file.

Most of these pretend to be a Mac; the update swap itself only runs on a real one (GitHub's Macs)."""
import base64
import os
import subprocess
import sys
import types
from pathlib import Path

import pytest

from orchestra import config, player_file as pf, secret_box, settings, updater as up

from .conftest import add_players

MAC = types.SimpleNamespace(platform="darwin")


@pytest.fixture
def client(app):
    app.config["PUBLIC_BASE_URL"] = "http://127.0.0.1:5000"
    return app.test_client()


# --------------------------------------------------------------------------- secrets

def test_secrets_go_in_the_keychain_on_a_mac(monkeypatch, fake_keychain):
    monkeypatch.setattr(secret_box, "sys", MAC)
    stored = secret_box.encrypt("abcd efgh ijkl mnop")
    assert stored.startswith("keychain:") and "abcd" not in stored
    assert list(fake_keychain.items.values()) == ["abcd efgh ijkl mnop"]
    monkeypatch.setattr(secret_box, "_cache", {})              # a fresh start reads the Keychain
    assert secret_box.decrypt(stored) == "abcd efgh ijkl mnop"
    secret_box.forget(stored)
    assert not fake_keychain.items
    with pytest.raises(OSError, match="isn't in this Mac's Keychain"):
        secret_box.decrypt(stored)


def test_replacing_a_saved_password_removes_the_old_keychain_entry(app, db, monkeypatch, fake_keychain):
    monkeypatch.setattr(secret_box, "sys", MAC)
    settings.save(app, {"GMAIL_APP_PASSWORD": "first one"})
    settings.save(app, {"GMAIL_APP_PASSWORD": "second one"})
    assert list(fake_keychain.items.values()) == ["second one"]
    assert app.config["GMAIL_APP_PASSWORD"] == "second one"


def test_a_keychain_that_says_no_asks_for_the_password_again(app, db, monkeypatch, fake_keychain):
    monkeypatch.setattr(secret_box, "sys", MAC)
    settings.save(app, {"GMAIL_APP_PASSWORD": "pw"})
    fake_keychain.items.clear()
    monkeypatch.setattr(secret_box, "_cache", {})
    settings.apply(app)
    assert app.config["GMAIL_APP_PASSWORD"] == ""


# --------------------------------------------------------------------------- data folder

def test_mac_data_folder(monkeypatch):
    monkeypatch.setattr(config, "sys", types.SimpleNamespace(platform="darwin", _MEIPASS=None))
    assert config.user_data_dir() == Path.home() / "Library" / "Application Support" / "Orchestra Personnel"


# --------------------------------------------------------------------------- updates

ASSETS = [{"name": n} for n in ("Orchestra.Personnel.Setup.exe", "Orchestra.Personnel.Mac-AppleSilicon.zip",
                                "Orchestra.Personnel.Mac-Intel.zip")]


def test_each_computer_picks_its_own_download():
    assert up.pick_asset(ASSETS, ("setup", ".exe"))["name"].endswith("Setup.exe")
    assert up.pick_asset(ASSETS, ("mac-applesilicon", ".zip"))["name"].endswith("AppleSilicon.zip")
    assert up.pick_asset(ASSETS, ("mac-intel", ".zip"))["name"].endswith("Intel.zip")
    assert up.pick_asset(ASSETS[:1], ("mac-intel", ".zip")) is None     # Mac builds not attached yet


def test_the_app_finds_its_own_bundle():
    exe = "/Applications/Orchestra Personnel.app/Contents/MacOS/Orchestra Personnel"
    assert up.mac_app_path(exe) == Path("/Applications/Orchestra Personnel.app")
    assert up.mac_app_path("/usr/bin/python3") is None


def _ready(tmp_path):
    u = up.Updater("1.6.0", tmp_path)
    u.installer = tmp_path / "Orchestra Personnel Setup 1.7.0.zip"
    u.installer.write_bytes(b"zip")
    u.state, u.latest = "ready", "1.7.0"
    return u


def test_mac_update_starts_the_swap_script(tmp_path, monkeypatch):
    started = []
    monkeypatch.setattr(up, "_is_mac", lambda: True)
    monkeypatch.setattr(up, "mac_app_path", lambda: Path("/Applications/Orchestra Personnel.app"))
    monkeypatch.setattr(up.subprocess, "Popen", lambda args, **kw: started.append((args, kw)))
    u = _ready(tmp_path)
    assert u.install(relaunch=True) and not u.install(relaunch=True)
    args, kw = started[0]
    assert args[:2] == ["/bin/bash", str(tmp_path / "update.sh")] and args[3:6] == [
        str(u.installer), str(Path("/Applications/Orchestra Personnel.app")), "1"]
    assert kw["start_new_session"] and "ditto" in (tmp_path / "update.sh").read_text()


def test_mac_update_refuses_to_run_from_downloads(tmp_path, monkeypatch):
    monkeypatch.setattr(up, "_is_mac", lambda: True)
    monkeypatch.setattr(up, "mac_app_path",
                        lambda: Path("/private/var/folders/x/AppTranslocation/ABC/d/Orchestra Personnel.app"))
    monkeypatch.setattr(up.subprocess, "Popen", lambda *a, **k: pytest.fail("must not start"))
    u = _ready(tmp_path)
    assert not u.install(relaunch=True) and "Applications folder" in u.error


@pytest.mark.skipif(sys.platform != "darwin", reason="needs a Mac (ditto, open)")
def test_swap_script_replaces_the_app(tmp_path):
    def make_app(where, version):
        app = where / "Orchestra Personnel.app"
        (app / "Contents").mkdir(parents=True)
        (app / "Contents" / "version.txt").write_text(version)
        return app
    old = make_app(tmp_path / "Applications", "old")
    (tmp_path / "build").mkdir()
    new = make_app(tmp_path / "build", "new")
    zip_path = tmp_path / "update.zip"
    subprocess.run(["ditto", "-c", "-k", "--keepParent", str(new), str(zip_path)], check=True)
    script = tmp_path / "update.sh"
    script.write_text(up.MAC_SWAP)
    gone = subprocess.Popen(["true"])
    gone.wait()
    subprocess.run(["/bin/bash", str(script), str(gone.pid), str(zip_path), str(old), "0",
                    str(tmp_path / "update.log")], check=True, timeout=60)
    assert (old / "Contents" / "version.txt").read_text() == "new"
    assert not list((tmp_path / "Applications").glob("*.old-*")) and not zip_path.exists()


# --------------------------------------------------------------------------- the players file

def test_mac_waits_while_excel_has_the_file_open(app, db, tmp_path, monkeypatch):
    add_players("Violin", 1)
    path = tmp_path / "Players.xlsx"
    path.write_bytes(pf.template_bytes())
    pf.link(str(path))
    monkeypatch.setattr(pf, "sys", MAC)
    lock = tmp_path / "~$Players.xlsx"
    lock.write_bytes(b"owner")                  # Excel keeps this next to an open workbook
    before = path.read_bytes()
    add_players("Viola", 1)
    pf.sync(app_changed=True)
    assert path.read_bytes() == before and pf.status()["pending"]
    assert "open in Excel" in pf.status()["wait"]
    lock.unlink()
    pf.sync()
    assert not pf.status()["pending"] and path.read_bytes() != before


# --------------------------------------------------------------------------- downloads in the Mac window

def test_mac_window_gets_the_download_helper(app, client, monkeypatch):
    from orchestra.views import admin
    html = client.get("/players").get_data(as_text=True)
    assert "save_download" not in html
    app.config["DESKTOP_KEY"] = "k"
    monkeypatch.setattr(admin, "sys", MAC)
    client.get("/?key=k")                       # what the window opens with
    assert "save_download" in client.get("/players").get_data(as_text=True)


def test_save_download_writes_where_you_choose(tmp_path, monkeypatch):
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
    import desktop
    chosen = tmp_path / "Payroll"
    fake = types.SimpleNamespace(
        FileDialog=types.SimpleNamespace(SAVE="save"),
        windows=[types.SimpleNamespace(create_file_dialog=lambda *a, **k: (str(chosen),))])
    monkeypatch.setitem(sys.modules, "webview", fake)
    api = desktop.DesktopApi(app=None)
    got = api.save_download("Payroll 2027.xlsx", base64.b64encode(b"PK data").decode())
    assert got == str(chosen) + ".xlsx" and Path(got).read_bytes() == b"PK data"
    fake.windows[0].create_file_dialog = lambda *a, **k: None
    assert api.save_download("x.xlsx", "") is None          # cancelled
    assert os.path.basename(got) == "Payroll.xlsx"
