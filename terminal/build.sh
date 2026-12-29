#!/bin/bash
#
# Builds dist/Lucy Terminal.app: Lucy's terminal version in a window of its own. Everything is in it, so there is
# nothing to install.
#
#   terminal/build.sh          the app
#   terminal/build.sh dmg      the app, and dist/Lucy Terminal.dmg to hand out
#
# Needs Apple's command line tools (xcode-select --install), Python 3.11 from python.org, and its packages
# (python3.11 -m pip install textual requests beautifulsoup4). SIGN is the name of a certificate to sign with, if there is one.

set -euo pipefail
cd "$(dirname "$0")/.."

PACKAGES="textual rich pygments markdown_it mdit_py_plugins mdurl linkify_it platformdirs typing_extensions.py
          requests urllib3 certifi idna charset_normalizer bs4 soupsieve"
OUT="${OUT:-dist}"
APP="$OUT/Lucy Terminal.app"
RES="$APP/Contents/Resources"
PY="$RES/python"
. terminal/python.sh

echo "Compiling..."
rm -rf "$APP"
mkdir -p "$APP/Contents/MacOS" "$RES/lucy/terminal"
WORK=$(mktemp -d)
trap 'rm -rf "$WORK"' EXIT
for cpu in arm64 x86_64; do
    xcrun swiftc -O -parse-as-library -target "$cpu-apple-macos12.0" terminal/app/*.swift -o "$WORK/lucy-$cpu" &
    jobs="${jobs:-} $!"
done
for job in $jobs; do wait "$job"; done
lipo -create "$WORK"/lucy-* -output "$APP/Contents/MacOS/Lucy Terminal"

cp terminal/app/Info.plist "$APP/Contents/"
cp terminal/app/Lucy.icns "$RES/"
cp engine.py browser_version.py deepseek_chat.py "$RES/lucy/"
cp terminal/main.py "$RES/lucy/terminal/"
rsync -a --exclude=__pycache__ terminal/window "$RES/lucy/terminal/"
rsync -a --exclude=__pycache__ helpers "$RES/lucy/"

echo "Adding Python..."
add_python $PACKAGES
# How wide characters are, as Textual sees it. See Widths in terminal/app/Screen.swift.
"$FRAMEWORK/bin/python3.11" -I -B - > "$RES/widths.txt" <<'END'
from rich._unicode_data import load

table = load("latest")
for first, last, width in table.widths:
    print(first, last, width)
for character in sorted(table.narrow_to_wide):
    print(ord(character))
END

echo "Signing..."
sign_app app.lucy.terminal terminal/app/Lucy.entitlements "$RES/lucy"

if [ "${1:-}" = dmg ]; then
    echo "Making the disk image..."
    make_dmg "Lucy Terminal"
fi
echo "Done: $(cd "$OUT" && pwd)/Lucy Terminal.app ($(du -sh "$APP" | cut -f1 | tr -d ' '))"
