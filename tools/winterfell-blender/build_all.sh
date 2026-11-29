#!/usr/bin/env bash
# Rebuild every Winterfell asset that comes from Blender, in order. See README.md.
#
#   ./build_all.sh                 # GPU where Cycles finds one
#   DEVICE=cpu ./build_all.sh      # CPU (faster than an integrated GPU)
#   BLENDER=/path/to/blender ./build_all.sh
#
# Needs the site built (_site/) and `npm install` done in ../winterfell-e2e (for export_world.js's Playwright),
# and network access to api.polyhaven.com for the props (downloads are kept in build/polyhaven/).
set -euo pipefail
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
WF="$HERE/../../winterfell"
DEVICE="${DEVICE:-gpu}"
if [ -z "${BLENDER:-}" ]; then
    BLENDER="$(command -v blender || true)"
    for c in "/c/Program Files/Blender Foundation"/Blender*/blender.exe "/Applications/Blender.app/Contents/MacOS/Blender"; do
        [ -z "$BLENDER" ] && [ -x "$c" ] && BLENDER="$c"
    done
fi
[ -x "${BLENDER:-}" ] || { echo "Blender not found: set BLENDER=/path/to/blender"; exit 1; }
# --python-exit-code: without it Blender exits 0 even when the script raised.
run() {
    local log; log="$(mktemp)"
    if ! "$BLENDER" -b --factory-startup --python-exit-code 1 -P "$HERE/$1" -- "${@:2}" --device "$DEVICE" >"$log" 2>&1; then
        cat "$log"; echo "$1 failed"; exit 1
    fi
    grep '^\[' "$log" || true
    rm -f "$log"
}

cd "$HERE"
echo "==> dumping the world from the game"
node export_world.js build/world.json
echo "==> lightmaps";        run bake_lightmaps.py build/world.json "$WF/lightmaps"
echo "==> sky panorama";     run render_sky.py build/world.json "$WF/sky"
echo "==> tiling materials"; run bake_materials.py "$WF/textures"
echo "==> weirwood";         run make_weirwood.py "$WF/models"
echo "==> props (Poly Haven)"; node fetch_polyhaven.js build/polyhaven
run make_props.py build/polyhaven "$WF/models/props"
echo "==> weapons and hands"; run make_weapons.py build/polyhaven "$WF/models/weapons"
echo
echo "Done. New or renamed files must be added to PRECACHE_URLS in winterfell/sw.js (the e2e assets spec checks),"
echo "and SW_VERSION (winterfell/index.html) and CACHE_VERSION (winterfell/sw.js) bumped together."
