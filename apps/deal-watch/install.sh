#!/usr/bin/env bash
# ==============================================================================
# deal-watch - standalone install (outside the homelab-blueprint installer)
#
#   ./install.sh            create config.json and the watches folder
#   ./install.sh --cron     also run it every 10 minutes from the current
#                           user's crontab
#
# Then: set ntfy.topic in config.json, add a watch (copy one from examples/ or
# run: python3 deal_watch.py new cashify '<product URL>' --pincode 110001),
# and test with: python3 deal_watch.py run --dry-run
# ==============================================================================
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$SCRIPT_DIR"

WITH_CRON=false
case "${1:-}" in
    --cron) WITH_CRON=true ;;
    -h|--help) sed -n '2,13p' "$0"; exit 0 ;;
    "") ;;
    *) echo "Unknown option: $1 (try --help)" >&2; exit 2 ;;
esac

command -v python3 >/dev/null || { echo "python3 is required." >&2; exit 1; }
python3 -c 'import sys; sys.exit(0 if sys.version_info >= (3, 10) else 1)' \
    || { echo "python3 3.10 or newer is required." >&2; exit 1; }

if [ ! -f config.json ]; then
    cp config.example.json config.json
    chmod 600 config.json
    echo "Created config.json. Set ntfy.topic in it."
fi
mkdir -p watches state

if $WITH_CRON; then
    command -v flock >/dev/null || { echo "flock is required for --cron (util-linux)." >&2; exit 1; }
    line="*/10 * * * * /usr/bin/flock -n $SCRIPT_DIR/state/.lock /usr/bin/python3 $SCRIPT_DIR/deal_watch.py run >> $SCRIPT_DIR/state/deal-watch.log 2>&1"
    { crontab -l 2>/dev/null | grep -v 'deal_watch.py run' || true; echo "$line"; } | crontab -
    echo "Scheduled every 10 minutes in your crontab."
fi

cat <<'MSG'

Installed. Next:
  1. set ntfy.topic in config.json, then: python3 deal_watch.py test-notify
  2. add a watch:  cp examples/cashify-thinkpad-t14-gen2-amd.json watches/my-laptop.json
     or:           python3 deal_watch.py new cashify '<product URL>' --pincode <pincode>
  3. try it:       python3 deal_watch.py run --dry-run
MSG
