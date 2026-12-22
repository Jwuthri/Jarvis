#!/bin/bash
# Build Jarvis.app: a release build of the Swift package, the app bundle with its Info.plist and the speech
# helper in Contents/Helpers, and a code signature (your Apple Development identity when there is one). The bundle is written to app/build/Jarvis.app and records the repository's
# folder, so the app finds the brain and its Python environment.
#
#   app/scripts/build-app.sh                  build and bundle
#   app/scripts/build-app.sh --binary PATH    bundle an executable that is already built (with its speech
#                                             helper, jarvis-speech, next to it)
set -euo pipefail

APP_DIR="$(cd "$(dirname "$0")/.." && pwd)"
REPO="$(cd "$APP_DIR/.." && pwd)"
OUT="$APP_DIR/build/Jarvis.app"
BINARY=""

while [ $# -gt 0 ]; do
  case "$1" in
    --binary)
      [ $# -ge 2 ] || { echo "--binary needs a path" >&2; exit 2; }
      BINARY="$2"
      shift 2
      ;;
    -h|--help)
      sed -n '2,8p' "$0" | sed 's/^# \{0,1\}//'
      exit 0
      ;;
    *)
      echo "unknown option: $1 (see --help)" >&2
      exit 2
      ;;
  esac
done

if [ -z "$BINARY" ]; then
  swift build --package-path "$APP_DIR" --configuration release --product Jarvis
  swift build --package-path "$APP_DIR" --configuration release --product jarvis-speech
  BINARY="$(swift build --package-path "$APP_DIR" --configuration release --show-bin-path)/Jarvis"
fi
HELPER="$(dirname "$BINARY")/jarvis-speech"
[ -x "$BINARY" ] || { echo "no executable at $BINARY" >&2; exit 1; }
[ -x "$HELPER" ] || { echo "no speech helper at $HELPER" >&2; exit 1; }
[ -f "$REPO/brain/jarvis/__main__.py" ] || { echo "$REPO does not hold the brain" >&2; exit 1; }
if [ ! -x "$REPO/.venv/bin/python" ]; then
  echo "warning: $REPO has no .venv yet; the app cannot start the brain until you create it:" >&2
  echo "  python3 -m venv .venv && .venv/bin/pip install -r requirements.txt" >&2
fi

rm -rf "$OUT"
mkdir -p "$OUT/Contents/MacOS" "$OUT/Contents/Resources" "$OUT/Contents/Helpers"
cp "$BINARY" "$OUT/Contents/MacOS/Jarvis"
# The brain refuses a helper that others can change: owner-only write, no link.
cp "$HELPER" "$OUT/Contents/Helpers/jarvis-speech"
chmod 755 "$OUT/Contents/Helpers/jarvis-speech"
cp "$APP_DIR/Support/Info.plist" "$OUT/Contents/Info.plist"
# The icon is rendered from Support/AppIcon.svg by scripts/make-icon.swift.
cp "$APP_DIR/Support/AppIcon.icns" "$OUT/Contents/Resources/AppIcon.icns"
plutil -insert JarvisRepository -string "$REPO" "$OUT/Contents/Info.plist"
# The commit "Look for Updates…" compares with GitHub's main.
if COMMIT="$(git -C "$REPO" rev-parse HEAD 2>/dev/null)"; then
  plutil -insert JarvisCommit -string "$COMMIT" "$OUT/Contents/Info.plist"
fi
plutil -lint "$OUT/Contents/Info.plist" >/dev/null

# Signature: JARVIS_SIGN_IDENTITY, else the first "Apple Development" identity in the keychain, else ad hoc.
# macOS ties privacy permissions (microphone, Screen Recording, Accessibility) to the signature: a developer
# identity keeps them across rebuilds; an ad-hoc signature changes with every build, so they are asked again.
IDENTITY="${JARVIS_SIGN_IDENTITY:-$(security find-identity -v -p codesigning 2>/dev/null | awk -F'"' '/"Apple Development/ {print $2; exit}')}"
IDENTITY="${IDENTITY:--}"
echo "Signing with: $([ "$IDENTITY" = "-" ] && echo "ad hoc (permissions reset on every rebuild)" || echo "$IDENTITY")"
codesign --force --sign "$IDENTITY" --timestamp=none --identifier dev.jarvis.app.speech "$OUT/Contents/Helpers/jarvis-speech"
codesign --force --sign "$IDENTITY" --timestamp=none "$OUT"
codesign --verify --strict "$OUT"

echo "Built $OUT ($(du -sh "$OUT" | cut -f1))"
echo "Start it with: open \"$OUT\""
