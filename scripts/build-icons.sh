#!/usr/bin/env bash
# Rebuild icons from the supplied transparent PGA wordmark. Requires Pillow.
set -euo pipefail
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
SOURCE="$ROOT/docs/media/pga-hat-lettering.png"
OUT="$ROOT/src/pga/web/icons"
WORK="$(mktemp -d)"
trap 'rm -rf "$WORK"' EXIT
python3 - "$SOURCE" "$WORK" <<'PYTHON'
import sys
from PIL import Image, ImageOps
from pathlib import Path

art = Image.open(sys.argv[1]).convert("RGBA")
bounds = art.getchannel("A").point(lambda alpha: 255 if alpha > 8 else 0).getbbox()
for name, width in [("web", 992), ("mac", 824)]:
    mark = ImageOps.contain(art.crop(bounds), (width, width), Image.Resampling.LANCZOS)
    tile = Image.new("RGBA", (1024, 1024))
    tile.paste(mark, ((1024 - mark.width) // 2, (1024 - mark.height) // 2))
    tile.save(Path(sys.argv[2]) / (name + ".png"))
PYTHON
SOURCE="$WORK/web.png"
MAC="$WORK/mac.png"
sips -z 1024 1024 "$SOURCE" --out "$OUT/logo.png" >/dev/null
for entry in logo-128:128 favicon-16:16 favicon-32:32 favicon-48:48 icon-192:192 icon-512:512 apple-touch-icon:180; do
  name="${entry%:*}"; size="${entry#*:}"
  sips -z "$size" "$size" "$SOURCE" --out "$OUT/$name.png" >/dev/null
done
mkdir "$WORK/PGA.iconset"
for size in 16 32 128 256 512; do
  sips -z "$size" "$size" "$MAC" --out "$WORK/PGA.iconset/icon_${size}x${size}.png" >/dev/null
  double=$((size * 2))
  sips -z "$double" "$double" "$MAC" --out "$WORK/PGA.iconset/icon_${size}x${size}@2x.png" >/dev/null
done
iconutil -c icns "$WORK/PGA.iconset" -o "$OUT/PGA.icns"
echo "Rebuilt PGA icons in $OUT"
