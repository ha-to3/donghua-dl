#!/usr/bin/env bash
# One-command lite release build: pyinstaller on both lite specs, then path / size / SHA-256 per exe.
# Env: PYTHON (interpreter with pyinstaller, default python), DISTPATH (default dist), WORKPATH (default build).
set -u
root="$(cd "$(dirname "$0")/.." && pwd)"
cd "$root" || exit 2
PY="${PYTHON:-python}"; command -v "$PY" >/dev/null 2>&1 || PY=python3
dist="${DISTPATH:-dist}"; work="${WORKPATH:-build}"
mkdir -p "$work"
for spec in donghua-dl-lite donghua-dl-lite-cli; do
  "$PY" -m PyInstaller --noconfirm --distpath "$dist" --workpath "$work" "$spec.spec" >"$work/$spec.log" 2>&1 \
    || { echo "build FAILED: $spec (log: $work/$spec.log)"; tail -n 15 "$work/$spec.log"; exit 1; }
done
rc=0
for exe in donghua-dl donghua-dl-cli; do
  f="$dist/$exe.exe"
  if [ ! -f "$f" ]; then echo "MISSING: $f"; rc=1; continue; fi
  "$PY" -c "import hashlib,os,sys;p=sys.argv[1];print(os.path.abspath(p),'%.2f MB'%(os.path.getsize(p)/1048576),'sha256',hashlib.sha256(open(p,'rb').read()).hexdigest())" "$f" || rc=1
done
exit $rc
