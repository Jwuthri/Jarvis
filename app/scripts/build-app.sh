#!/bin/bash
# Build Jarvis.app with its speech helper and the path to the brain's Python environment.
#
#   app/scripts/build-app.sh              update this checkout's installed app, or build locally
#   app/scripts/build-app.sh --install    install in /Applications with a signing identity
#   app/scripts/build-app.sh --local      build in app/build for development or CI
#   Add --binary PATH to reuse an executable with jarvis-speech next to it.
#   JARVIS_SIGN_IDENTITY selects a certificate on first install. Updates reuse the installed signer.
set -euo pipefail

APP_DIR="$(cd "$(dirname "$0")/.." && pwd -P)"
REPO="$(cd "$APP_DIR/.." && pwd -P)"
INSTALLED=/Applications/Jarvis.app
MODE=auto
BINARY=""

fail() { echo "$*" >&2; exit 1; }

while [ $# -gt 0 ]; do
  case "$1" in
    --install|--local)
      [ "$MODE" = auto ] || fail 'Choose either --install or --local.'
      MODE="${1#--}"
      shift
      ;;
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

# Only the checkout recorded in the installed app should update it on an ordinary build.
if [ "$MODE" = auto ]; then
  MODE=local
  if [ -d "$INSTALLED" ] && [ "$(plutil -extract JarvisRepository raw "$INSTALLED/Contents/Info.plist" 2>/dev/null)" = "$REPO" ]; then
    MODE=install
  fi
fi
DEST="$APP_DIR/build/Jarvis.app"
if [ "$MODE" = install ]; then DEST="$INSTALLED"; fi
[ ! -L "$DEST" ] || fail "Refusing to replace a link at $DEST."
SIGNER=""
if [ -e "$DEST" ]; then
  PLIST="$DEST/Contents/Info.plist"
  [ "$(plutil -extract CFBundleIdentifier raw "$PLIST")" = dev.jarvis.app ] || fail "Another app occupies $DEST."
  if [ "$MODE" = install ]; then
    [ "$(plutil -extract JarvisRepository raw "$PLIST")" = "$REPO" ] || fail "The installed Jarvis belongs to another checkout."
  fi
  INFO="$(codesign -dv --verbose=2 "$DEST" 2>&1)" || fail "Cannot verify the signing identity of $DEST."
  SIGNER="$(sed -n 's/^Authority=//p' <<< "$INFO" | head -n 1)"
  if [ -z "$SIGNER" ] && ! grep -q '^Signature=adhoc$' <<< "$INFO"; then
    fail "Cannot identify the current signer. Keeping $DEST."
  fi
fi

IDENTITY="${JARVIS_SIGN_IDENTITY:-$SIGNER}"
if [ -z "$IDENTITY" ]; then
  IDENTITY="$(security find-identity -v -p codesigning | awk -F'"' '/"Apple Development:/ && !found {print $2; found=1}')"
fi
IDENTITY="${IDENTITY:--}"
if [ "$IDENTITY" = "-" ] && { [ "$MODE" = install ] || [ -n "$SIGNER" ]; }; then
  fail "Jarvis needs a valid signing identity. Check the Apple Development certificate in Keychain Access."
fi

if [ -z "$BINARY" ]; then
  swift build --package-path "$APP_DIR" --configuration release --product Jarvis
  swift build --package-path "$APP_DIR" --configuration release --product jarvis-speech
  BINARY="$(swift build --package-path "$APP_DIR" --configuration release --show-bin-path)/Jarvis"
fi
HELPER="$(dirname "$BINARY")/jarvis-speech"
[ -x "$BINARY" ] || fail "no executable at $BINARY"
[ -x "$HELPER" ] || fail "no speech helper at $HELPER"
[ -f "$REPO/brain/jarvis/__main__.py" ] || fail "$REPO does not hold the brain"
if [ ! -x "$REPO/.venv/bin/python" ]; then
  echo "warning: $REPO has no .venv yet; the app cannot start the brain until you create it:" >&2
  echo "  python3 -m venv .venv && .venv/bin/pip install -r requirements.txt" >&2
fi

# Build on the destination volume. No change to the installed copy until every check succeeds.
PARENT="$(dirname "$DEST")"
mkdir -p "$PARENT"
STAGE="$(mktemp -d "$PARENT/.jarvis-build.XXXXXXXX")"
trap 'rm -rf "$STAGE"' EXIT
OUT="$STAGE/Jarvis.app"
mkdir -p "$OUT/Contents/MacOS" "$OUT/Contents/Resources" "$OUT/Contents/Helpers"
cp "$BINARY" "$OUT/Contents/MacOS/Jarvis"
cp "$HELPER" "$OUT/Contents/Helpers/jarvis-speech"
chmod 755 "$OUT/Contents/Helpers/jarvis-speech"
cp "$APP_DIR/Support/Info.plist" "$OUT/Contents/Info.plist"
cp "$APP_DIR/Support/AppIcon.icns" "$OUT/Contents/Resources/AppIcon.icns"
plutil -insert JarvisRepository -string "$REPO" "$OUT/Contents/Info.plist"
if COMMIT="$(git -C "$REPO" rev-parse HEAD 2>/dev/null)"; then
  plutil -insert JarvisCommit -string "$COMMIT" "$OUT/Contents/Info.plist"
fi
plutil -lint "$OUT/Contents/Info.plist" >/dev/null

echo "Signing with: $([ "$IDENTITY" = "-" ] && echo "ad hoc (local build)" || echo "$IDENTITY")"
codesign --force --sign "$IDENTITY" --timestamp=none --identifier dev.jarvis.app.speech "$OUT/Contents/Helpers/jarvis-speech"
codesign --force --sign "$IDENTITY" --timestamp=none "$OUT"

# Privacy grants follow each executable's designated requirement. Check both directions
# so an update cannot silently change the identity or replace a signed build with an ad hoc one.
verify_component() {
  local suffix="$1" old new
  codesign --verify --strict "$OUT$suffix"
  if [ -n "$SIGNER" ]; then
    old="$(codesign -d -r- "$DEST$suffix" 2>&1 | sed -n 's/^designated => //p')"
    new="$(codesign -d -r- "$OUT$suffix" 2>&1 | sed -n 's/^designated => //p')"
    [ -n "$old" ] && [ -n "$new" ] || fail "Cannot determine the signing requirements of Jarvis$suffix."
    codesign --verify --strict "-R=$old" "$OUT$suffix" && codesign --verify --strict "-R=$new" "$DEST$suffix" \
      || fail "Signing identity changed. Keeping $DEST."
  fi
}
verify_component /Contents/Helpers/jarvis-speech
verify_component ""

if [ -e "$DEST" ]; then
  # Atomically swap the directories. On failure the original remains in place.
  swift -e 'import Darwin
    let args = CommandLine.arguments
    if renamex_np(args[1], args[2], UInt32(RENAME_SWAP)) != 0 { perror("replace Jarvis"); exit(1) }' "$OUT" "$DEST"
else
  mv "$OUT" "$DEST"
fi
echo "Built $DEST ($(du -sh "$DEST" | cut -f1))"
echo "Start it with: open \"$DEST\""
