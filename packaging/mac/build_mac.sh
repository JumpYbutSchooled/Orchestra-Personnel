#!/bin/bash
# Builds the Mac app on a Mac: dist/Orchestra Personnel.app and the zip attached to releases
# (dist/Orchestra.Personnel.Mac-AppleSilicon.zip or ...Mac-Intel.zip, for this Mac's chip).
# GitHub Actions runs this for every release (.github/workflows/mac.yml).
set -euo pipefail
cd "$(dirname "$0")/../.."
PY="${PYTHON:-python3}"

"$PY" -m venv build/mac/venv
source build/mac/venv/bin/activate
python -m pip install -q --upgrade pip
python -m pip install -q -r requirements.txt pyinstaller pillow

echo "== tests"
python -m pytest -q

echo "== icon"
python - <<'EOF'
import sys
sys.path.insert(0, "packaging")
from PIL import Image
from make_icon import draw
canvas = Image.new("RGBA", (1024, 1024), (0, 0, 0, 0))
canvas.alpha_composite(draw(824), (100, 100))      # Mac icons leave a margin round the tile
canvas.save("build/mac/icon.png")
EOF

echo "== app"
APP="dist/Orchestra Personnel.app"
rm -rf "$APP" "dist/Orchestra Personnel" build/mac/pyi
pyinstaller --noconfirm --clean --distpath dist --workpath build/mac/pyi packaging/mac/OrchestraPersonnel.spec

echo "== smoke test (scratch data folder)"
scratch="$(mktemp -d)"
ORCHESTRA_DATA_DIR="$scratch" ORCHESTRA_UPDATES=0 "$APP/Contents/MacOS/Orchestra Personnel" --smoke-test
rm -rf "$scratch"

echo "== sign (ad hoc: not from Apple, but Apple Silicon Macs won't run unsigned code)"
codesign --force --deep --sign - "$APP"
codesign --verify --deep --strict "$APP"

if [ "$(uname -m)" = "arm64" ]; then CHIP=AppleSilicon; else CHIP=Intel; fi
ZIP="dist/Orchestra.Personnel.Mac-$CHIP.zip"
rm -f "$ZIP"
ditto -c -k --sequesterRsrc --keepParent "$APP" "$ZIP"
echo "Built $ZIP"
