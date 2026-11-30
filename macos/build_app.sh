#!/bin/bash
# Builds FreeWorks.app: a small launcher that starts stock FreeCAD 1.1 with this add-on and its own
# preferences, so the plain FreeCAD profile is left alone.
#   -M  loads the add-on from this checkout (FreeCAD's own Mod folder does not see it)
#   -u  a separate user.cfg (FreeWorks' theme and ribbon do not touch FreeCAD's settings)
# Needs: FreeCAD.app in /Applications, Xcode (actool) and librsvg (rsvg-convert) for the icon.
# Usage: macos/build_app.sh [destination folder, default ~/Applications]
set -euo pipefail
HERE="$(cd "$(dirname "$0")/.." && pwd)"
DEST="${1:-$HOME/Applications}"
APP="$DEST/FreeWorks.app"
DATA="$HOME/Library/Application Support/FreeWorks"
WORK="$(mktemp -d)"
mkdir -p "$APP/Contents/MacOS" "$APP/Contents/Resources" "$DATA"

# the icon: a cube drawn by make_icon.py, compiled as an Icon Composer asset (a plain .icns is put in the
# grey "legacy icon" frame by macOS 26 and later)
mkdir -p "$WORK/AppIcon.icon/Assets"
python3 - "$HERE/macos/make_icon.py" "$WORK/cube.svg" <<'PY'
import importlib.util, sys
spec = importlib.util.spec_from_file_location("make_icon", sys.argv[1])
m = importlib.util.module_from_spec(spec); spec.loader.exec_module(m)
open(sys.argv[2], "w").write(m.build_fill(1150, logo=(66, 28, 51), w=(33, 27, 40), elev=15, oy=270, full=True))
PY
rsvg-convert -w 1024 -h 1024 "$WORK/cube.svg" -o "$WORK/AppIcon.icon/Assets/cube.png"
cat > "$WORK/AppIcon.icon/icon.json" <<'JSON'
{ "fill" : "automatic",
  "groups" : [ { "layers" : [ { "glass" : false, "image-name" : "cube.png", "name" : "cube" } ],
                 "shadow" : { "kind" : "none", "opacity" : 0 }, "specular" : false,
                 "translucency" : { "enabled" : false, "value" : 0 } } ],
  "supported-platforms" : { "squares" : [ "macOS" ] } }
JSON
xcrun actool "$WORK/AppIcon.icon" --compile "$APP/Contents/Resources" --platform macosx \
    --minimum-deployment-target 11.0 --app-icon AppIcon --output-partial-info-plist "$WORK/partial.plist" >/dev/null

cat > "$APP/Contents/MacOS/FreeWorks" <<SH
#!/bin/bash
exec /Applications/FreeCAD.app/Contents/MacOS/FreeCAD -M "$HERE" -u "$DATA/user.cfg" "\$@"
SH
chmod +x "$APP/Contents/MacOS/FreeWorks"
VERSION="$(sed -n 's/.*<version>\(.*\)<\/version>.*/\1/p' "$HERE/package.xml" | head -1)"
cat > "$APP/Contents/Info.plist" <<PLIST
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0"><dict>
  <key>CFBundleName</key><string>FreeWorks</string>
  <key>CFBundleDisplayName</key><string>FreeWorks</string>
  <key>CFBundleIdentifier</key><string>local.freeworks.launcher</string>
  <key>CFBundleExecutable</key><string>FreeWorks</string>
  <key>CFBundleIconFile</key><string>AppIcon</string>
  <key>CFBundleIconName</key><string>AppIcon</string>
  <key>CFBundlePackageType</key><string>APPL</string>
  <key>CFBundleShortVersionString</key><string>$VERSION</string>
  <key>NSHighResolutionCapable</key><true/>
</dict></plist>
PLIST
codesign --force --sign - "$APP"
rm -rf "$WORK"
echo "Built $APP"
