#!/usr/bin/env bash
# Checks for the deal-watch module. Standard library only, so nothing to install.
# Runs offline: the tests use a fake provider and never reach a shop or ntfy.
set -euo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")"

echo "== compile and CLI parsing"
python3 -m py_compile deal_watch.py providers/*.py
python3 deal_watch.py --help >/dev/null

echo "== example config and watches are valid JSON"
python3 - <<'PY'
import json, pathlib, re
json.load(open("config.example.json", encoding="utf-8"))
for f in pathlib.Path("examples").glob("*.json"):
    w = json.load(open(f, encoding="utf-8"))
    assert w.get("provider"), f"{f}: no provider"
    re.compile(w.get("match_name_regex") or "")
PY

echo "== unit tests"
python3 -m unittest discover -s tests -v

if command -v shellcheck >/dev/null; then
    echo "== shellcheck"
    shellcheck --severity=warning install.sh ci.sh
else
    echo "(shellcheck not installed, skipped)"
fi
echo "deal-watch checks passed"
