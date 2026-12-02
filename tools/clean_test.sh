#!/usr/bin/env bash
# Run the unit tests on a clean copy (tracked + untracked-not-ignored files, plus the local-only tests/), like GitHub sees the repo.
set -u
root="$(cd "$(dirname "$0")/.." && pwd)"
tmp="$(mktemp -d)"
trap 'rm -rf "$tmp"' EXIT
cd "$root" || exit 2
git ls-files -co --exclude-standard -z | while IFS= read -r -d '' f; do
  [ -f "$f" ] || continue
  mkdir -p "$tmp/$(dirname "$f")"
  cp "$f" "$tmp/$f"
done
PY="${PYTHON:-python}"; command -v "$PY" >/dev/null 2>&1 || PY=python3
export PYTHONDONTWRITEBYTECODE=1
# Privacy scan (read-only) on the would-be-public files only (tests/ is not in the copy yet). Set DENYLIST and SCANNER (private paths, no defaults here).
src=0
if [ -n "${DENYLIST:-}" ] && [ -n "${SCANNER:-}" ] && [ -f "$DENYLIST" ] && [ -f "$SCANNER" ]; then
  sout="$(cd "$tmp" && "$PY" "$SCANNER" . --denylist "$DENYLIST" 2>&1)"; src=$?
  printf '%s\n' "$sout" | tail -n 1
  [ "$src" -ne 0 ] && echo "privacy scan: FAILED (exit $src)"
else
  echo "privacy scan: skipped (no denylist)"
fi
# tests/ is local-only (gitignored): copy it in, without caches, then run the suite.
find tests -type f -not -path '*/__pycache__/*' -print0 | while IFS= read -r -d '' f; do
  mkdir -p "$tmp/$(dirname "$f")"
  cp "$f" "$tmp/$f"
done
cd "$tmp" || exit 2
out="$("$PY" -m unittest discover -s tests 2>&1)"; rc=$?
printf '%s\n' "$out" | grep -E '^(FAIL|ERROR):|^Ran |^OK|^FAILED|Traceback|Error' | head -60
[ "$rc" -ne 0 ] && exit "$rc"
exit "$src"
