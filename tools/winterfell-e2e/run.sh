#!/usr/bin/env bash
# Build the site, serve it, and run the Battle of Winterfell e2e specs.
#
#   ./run.sh              # run every spec
#   ./run.sh smoke.spec.js # just the named ones
#
# Exits non-zero if any spec fails. See README.md for the environment caveats.
set -uo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO="$(cd "$HERE/../.." && pwd)"
PORT="${PORT:-4016}"
WORK="${TMPDIR:-/tmp}/winterfell-e2e-$$"

# `bundle exec jekyll` is not reliably on PATH in a fresh container even after a
# successful `bundle install`; fall back to the rbenv binary directly.
JEKYLL="$(command -v jekyll || true)"
if [ -z "$JEKYLL" ]; then
    JEKYLL="$(gem environment 2>/dev/null | awk '/EXECUTABLE DIRECTORY/{print $NF}')/jekyll"
fi
[ -x "$JEKYLL" ] || { echo "could not locate the jekyll binary (tried: $JEKYLL)"; exit 1; }

echo "==> building site"
# Where gems from several Gemfiles are installed side by side (a Windows Ruby, for one), the bare binary can
# activate the wrong version of a gem; `bundle exec` picks the Gemfile's.
(cd "$REPO" && { "$JEKYLL" build >/dev/null 2>&1 || bundle exec "$JEKYLL" build >/dev/null; }) || { echo "jekyll build failed"; exit 1; }

# The first Python that actually runs (on Windows, `python3` can be the Microsoft Store stub).
PY=""
for p in python3 python; do "$p" -c 'import http.server' >/dev/null 2>&1 && { PY="$p"; break; }; done
[ -n "$PY" ] || { echo "no working python3 or python on PATH"; exit 1; }

# winterfell/{index.html,sw.js,manifest.json} contain no Liquid beyond the
# frontmatter, so a plain static server over _site/ is equivalent to
# `jekyll serve` and starts far faster.
echo "==> serving _site on :$PORT"
(cd "$REPO/_site" && "$PY" -m http.server "$PORT" --bind 127.0.0.1 >/dev/null 2>&1) &
SERVER=$!
trap 'kill "$SERVER" 2>/dev/null' EXIT

for _ in $(seq 1 40); do
    curl -sf -o /dev/null "http://localhost:$PORT/winterfell/" && break
    sleep 0.25
done
curl -sf -o /dev/null "http://localhost:$PORT/winterfell/" || { echo "server never came up"; exit 1; }

if [ "$#" -gt 0 ]; then
    SPECS=("$@")
else
    SPECS=()
    for f in "$HERE"/specs/*.spec.js; do SPECS+=("$(basename "$f")"); done
fi

mkdir -p "$WORK/shots"
pass=0; fail=0; failed=()
for spec in "${SPECS[@]}"; do
    if PORT="$PORT" SHOTS_DIR="$WORK/shots" timeout "${SPEC_TIMEOUT:-420}" node "$HERE/specs/$spec" >"$WORK/$spec.log" 2>&1; then
        echo "PASS  $spec"; pass=$((pass + 1))
    else
        echo "FAIL  $spec"; fail=$((fail + 1)); failed+=("$spec")
        sed 's/^/        /' "$WORK/$spec.log" | tail -20
    fi
done

echo
echo "==> $pass passed, $fail failed"
[ "$fail" -eq 0 ] || { printf '    %s\n' "${failed[@]}"; echo "    logs: $WORK"; exit 1; }
