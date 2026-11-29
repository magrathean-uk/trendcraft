# Where the application's own folders are: the app folder, the repository root, the static files and the page templates.
# What uses it: app/web (templates, static files, the build file, sample exercises), cli.py (migrations), sync.py (demo data) and the tests.
# What breaks without it: each of those would work the location out for itself again, and a moved folder would be missed in one of them.
from pathlib import Path

APP_DIR = Path(__file__).resolve().parent
REPO_ROOT = APP_DIR.parent
STATIC_DIR = APP_DIR / "static"
TEMPLATES_DIR = APP_DIR / "templates"
