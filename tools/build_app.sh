#!/usr/bin/env bash
# build_app.sh — Package privacy-data-agent for release
#
# Outputs (in release/):
#   privacy-data-agent-local-v{VERSION}.zip  ← contains privacy-data-agent-local/ folder

set -euo pipefail

# ── Paths ──────────────────────────────────────────────────────────────────
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PROJECT_DIR="$(dirname "$SCRIPT_DIR")"
RELEASE_DIR="$PROJECT_DIR/release"

# ── Version ────────────────────────────────────────────────────────────────
VERSION=$(grep '^version' "$PROJECT_DIR/pyproject.toml" | head -1 | sed 's/.*= *"//' | sed 's/".*//')
echo "Building privacy-data-agent v$VERSION"

# ── Sync source code and configs to release app ─────────────────────────
RELEASE_APP="$RELEASE_DIR/privacy-data-agent-local"
echo "→ Syncing source code to release folder..."
rm -rf "$RELEASE_APP/src"
mkdir -p "$RELEASE_APP/src"
rsync -a \
    --exclude='__pycache__' \
    --exclude='*.py[cod]' \
    --exclude='*.egg-info' \
    --exclude='.DS_Store' \
    "$PROJECT_DIR/src/" "$RELEASE_APP/src/"
cp "$PROJECT_DIR/pyproject.toml" "$RELEASE_APP/pyproject.toml"
cp "$PROJECT_DIR/README.md" "$RELEASE_APP/README.md"
cp "$PROJECT_DIR/CHANGELOG.md" "$RELEASE_APP/CHANGELOG.md"
cp "$PROJECT_DIR/mac/"*.command "$RELEASE_APP/mac/"
cp "$PROJECT_DIR/windows/"*.bat "$RELEASE_APP/windows/"
mkdir -p "$RELEASE_APP/docs"
cp "$PROJECT_DIR/docs/document-preparation.md" "$RELEASE_APP/docs/"
mkdir -p "$RELEASE_APP/tools/desktop_gateway"
cp "$PROJECT_DIR/tools/desktop_gateway/"*.py "$PROJECT_DIR/tools/desktop_gateway/"*.md "$RELEASE_APP/tools/desktop_gateway/"
echo "   ✓ Source synced"

# ── Clean fat directories before packaging ─────────────────────────────
echo "→ Cleaning fat directories..."
rm -rf "$RELEASE_APP/.venv"                                    # dev dependencies + binary libs (~500M)
find "$RELEASE_APP/src" -name "__pycache__" -exec rm -rf {} + 2>/dev/null || true
find "$RELEASE_APP/src" -name "*.egg-info" -exec rm -rf {} + 2>/dev/null || true
echo "   ✓ Fat dirs cleaned"

# ── Package release folder directly ─────────────────────────────────────────
echo "→ Packaging privacy-data-agent-local-v${VERSION}.zip..."
cd "$RELEASE_DIR"
PACKAGE_TMP=$(mktemp -d "$RELEASE_DIR/.package-XXXXXX")
trap 'rm -rf "$PACKAGE_TMP"' EXIT
zip -qr "$PACKAGE_TMP/privacy-data-agent-local-v${VERSION}.zip" "privacy-data-agent-local" \
    -x "*.DS_Store" \
    -x "*.pyc" \
    -x "*.pyo" \
    -x "*__pycache__*"
mv "$PACKAGE_TMP/privacy-data-agent-local-v${VERSION}.zip" "privacy-data-agent-local-v${VERSION}.zip"
python3 - "$RELEASE_DIR/privacy-data-agent-local-v${VERSION}.zip" <<'PY'
import hashlib
from pathlib import Path
import sys
from zipfile import ZipFile
archive = Path(sys.argv[1])
archive.with_suffix('.zip.sha256').write_text(hashlib.sha256(archive.read_bytes()).hexdigest() + '  ' + archive.name + '\n')
with ZipFile(archive) as bundle:
    archive.with_suffix('.files.txt').write_text('\n'.join(bundle.namelist()) + '\n')
PY
cd "$PROJECT_DIR"

SIZE=$(du -sh "$RELEASE_DIR/privacy-data-agent-local-v${VERSION}.zip" | cut -f1)
echo "   ✓ release/privacy-data-agent-local-v${VERSION}.zip  ($SIZE)"
echo ""
echo "Done."
