"""Auto-update: checking GitHub, downloading the installer, starting it."""
import hashlib
import io
import json

import pytest

from orchestra import updater as up

SETUP = b"MZ fake installer bytes" * 100


@pytest.fixture(autouse=True)
def windows_downloads(monkeypatch):
    """These tests are about the Windows installer, whatever computer runs them."""
    monkeypatch.setattr(up, "asset_kind", lambda: ("setup", ".exe"))
    monkeypatch.setattr(up, "_is_mac", lambda: False)


class Resp(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *a):
        self.close()


def opener(tag="v9.0.0", data=SETUP, size=None, digest=None, assets=None, fail=False):
    calls = []

    def _open(url, timeout, accept=None):
        calls.append(url)
        if fail:
            raise OSError("offline")
        if "api.github.com" in url:
            a = assets if assets is not None else [
                {"name": "Orchestra.Personnel.Setup.exe", "size": size if size is not None else len(data),
                 "digest": digest or "sha256:" + hashlib.sha256(data).hexdigest(),
                 "browser_download_url": "https://github.com/x/y/releases/download/v9.0.0/Orchestra.Personnel.Setup.exe"}]
            return Resp(json.dumps({"tag_name": tag, "body": "notes", "assets": a}).encode())
        return Resp(data)
    _open.calls = calls
    return _open


@pytest.mark.parametrize("tag,current,expected", [
    ("v1.4.0", "1.3.0", True), ("v1.3.10", "1.3.9", True), ("1.3.0", "1.3.0", False),
    ("v1.2.9", "1.3.0", False), ("nightly", "1.3.0", False), ("v2", "1.9.9", True)])
def test_newer(tag, current, expected):
    assert up.newer(tag, current) is expected


def test_downloads_a_newer_release(tmp_path):
    u = up.Updater("1.3.0", tmp_path, opener=opener())
    assert u.check() == "ready"
    assert u.latest == "9.0.0" and u.installer.read_bytes() == SETUP
    assert u.installer.name == "Orchestra Personnel Setup 9.0.0.exe"
    assert not list(tmp_path.glob("*.part"))
    assert u.check() == "ready"         # doesn't download it again


def test_same_version_is_current(tmp_path):
    u = up.Updater("9.0.0", tmp_path, opener=opener())
    assert u.check() == "current" and u.installer is None and not list(tmp_path.iterdir())


@pytest.mark.parametrize("kw,msg", [
    ({"size": 5}, "expected 5"), ({"digest": "sha256:" + "0" * 64}, "checksum"),
    ({"assets": []}, "no download"), ({"fail": True}, "offline")])
def test_bad_downloads_and_offline_are_errors(tmp_path, kw, msg):
    u = up.Updater("1.3.0", tmp_path, opener=opener(**kw))
    assert u.check() == "error" and msg in u.error
    assert not list(tmp_path.glob("*.exe")) and not list(tmp_path.glob("*.part"))


def test_install_starts_the_installer_once(tmp_path, monkeypatch):
    started = []
    monkeypatch.setattr(up.subprocess, "Popen", lambda args, **kw: started.append(args))
    u = up.Updater("1.3.0", tmp_path, opener=opener())
    assert not u.install(relaunch=True)          # nothing downloaded yet
    u.check()
    assert u.install(relaunch=True) and not u.install(relaunch=False)
    assert started == [[str(u.installer), "/VERYSILENT", "/SUPPRESSMSGBOXES", "/NORESTART", "/RELAUNCH=1"]]


def test_clean_old_keeps_only_newer_downloads(tmp_path):
    for v in ("1.2.0", "1.3.0", "1.4.0"):
        (tmp_path / f"Orchestra Personnel Setup {v}.exe").write_bytes(b"x")
    (tmp_path / "Orchestra Personnel Setup 1.5.0.part").write_bytes(b"x")
    up.Updater("1.3.0", tmp_path).clean_old()
    assert [p.name for p in tmp_path.iterdir()] == ["Orchestra Personnel Setup 1.4.0.exe"]


def test_banner_settings_and_restart(app, tmp_path, monkeypatch):
    app.config["PUBLIC_BASE_URL"] = "http://127.0.0.1:5000"
    client = app.test_client()
    html = client.get("/settings").get_data(as_text=True)
    assert "Only the installed app updates itself" in html and "Restart and update" not in html

    u = up.Updater("1.3.0", tmp_path, opener=opener())
    u.check()
    services = app.extensions["orchestra"]
    quit_calls = []
    services.updater, services.quit_app = u, lambda: quit_calls.append(1)
    monkeypatch.setattr(up.subprocess, "Popen", lambda args, **kw: None)
    monkeypatch.setattr("threading.Timer", lambda delay, fn: type("T", (), {"start": lambda self: fn()})())
    html = client.get("/players").get_data(as_text=True)
    assert "Version 9.0.0 is ready" in html and "Restart and update" in html
    assert "installs when you close the app" in client.get("/settings").get_data(as_text=True)
    import re
    token = re.search(r'name="csrf" value="([^"]+)"', html).group(1)
    html = client.post("/update/install", data={"csrf": token}).get_data(as_text=True)
    assert "Updating to version 9.0.0" in html and u.launched and quit_calls == [1]
