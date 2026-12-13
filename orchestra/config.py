import os
import sys
from pathlib import Path

# Where bundled files (zip table) live: the project folder, or PyInstaller's unpack dir.
ROOT = Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parent.parent))
APP_NAME = "Orchestra Personnel"


def installed() -> bool:
    """True for the installed program (its own bundled Python), False when run from source."""
    return bool(getattr(sys, "frozen", False) or os.environ.get("ORCHESTRA_INSTALLED") == "1")


def user_data_dir() -> Path:
    """The desktop app's own data folder, kept across updates and uninstalling:
    %APPDATA%\\Orchestra Personnel on Windows, ~/Library/Application Support/Orchestra Personnel on a Mac."""
    if sys.platform == "darwin":
        return Path.home() / "Library" / "Application Support" / APP_NAME
    return Path(os.environ.get("APPDATA") or str(Path.home())) / APP_NAME


def data_dir() -> Path:
    """Where the database lives.

    ORCHESTRA_DATA_DIR wins. The installed desktop app uses user_data_dir(); running from
    source uses ./instance.
    """
    if os.environ.get("ORCHESTRA_DATA_DIR"):
        return Path(os.environ["ORCHESTRA_DATA_DIR"])
    if installed():
        return user_data_dir()
    return Path(__file__).resolve().parent.parent / "instance"


def _bool(name, default):
    v = os.environ.get(name)
    if v is None:
        return default
    return v.strip().lower() in ("1", "true", "yes", "on")


def from_env() -> dict:
    """Defaults, overridable by environment variables (or .env). Settings saved
    in the app (Settings page) override these."""
    db_url = os.environ.get("DATABASE_URL") or f"sqlite:///{(data_dir() / 'orchestra.db').as_posix()}"
    # Heroku/Render style URLs use postgres://, SQLAlchemy wants postgresql://
    if db_url.startswith("postgres://"):
        db_url = "postgresql://" + db_url[len("postgres://"):]
    return {
        "SECRET_KEY": os.environ.get("SECRET_KEY", "dev-only-change-me"),
        "SQLALCHEMY_DATABASE_URI": db_url,
        "SQLALCHEMY_ENGINE_OPTIONS": {"pool_pre_ping": True},
        "ADMIN_PASSWORD": os.environ.get("ADMIN_PASSWORD", ""),
        "ORG_NAME": os.environ.get("ORG_NAME", "The Orchestra"),
        "SENDER_NAME": os.environ.get("SENDER_NAME", ""),
        "PUBLIC_BASE_URL": os.environ.get("PUBLIC_BASE_URL", "http://127.0.0.1:5000"),
        "TIMEZONE": os.environ.get("TIMEZONE", "America/New_York"),
        # How players answer: "email" (reply buttons, read from Gmail) or "web" (links to a hosted page)
        "REPLY_MODE": os.environ.get("REPLY_MODE", "email"),
        # gmail | console | resend | memory
        "EMAIL_BACKEND": os.environ.get("EMAIL_BACKEND", "gmail" if installed() else "console"),
        "GMAIL_ADDRESS": os.environ.get("GMAIL_ADDRESS", ""),
        "GMAIL_APP_PASSWORD": os.environ.get("GMAIL_APP_PASSWORD", ""),
        "RESEND_API_KEY": os.environ.get("RESEND_API_KEY", ""),
        "EMAIL_FROM": os.environ.get("EMAIL_FROM", ""),
        "EMAIL_REPLY_TO": os.environ.get("EMAIL_REPLY_TO", ""),
        # Straight-line zip distance x this factor = estimated driving miles.
        "ROAD_FACTOR": float(os.environ.get("ROAD_FACTOR", "1.2")),
        "ZIP_FILE": os.environ.get("ZIP_FILE") or str(ROOT / "data" / "us_zips.csv"),
        "SCHEDULER_ENABLED": _bool("SCHEDULER_ENABLED", True),
        "SCHEDULER_INTERVAL_SECONDS": int(os.environ.get("SCHEDULER_INTERVAL_SECONDS", "30")),
        # How often the linked players file is checked for changes saved in Excel.
        "PLAYERS_FILE_POLL_SECONDS": int(os.environ.get("PLAYERS_FILE_POLL_SECONDS", "4")),
        # Send emails inside the request (True) or on a background thread (False).
        "DELIVER_INLINE": _bool("DELIVER_INLINE", False),
        # Set by the desktop launcher: the window must present this key once.
        "DESKTOP_KEY": os.environ.get("ORCHESTRA_DESKTOP_KEY", ""),
        "SESSION_COOKIE_HTTPONLY": True,
        "SESSION_COOKIE_SAMESITE": "Lax",
        "SESSION_COOKIE_SECURE": os.environ.get("PUBLIC_BASE_URL", "").startswith("https://"),
        "MAX_CONTENT_LENGTH": 20 * 1024 * 1024,
    }
