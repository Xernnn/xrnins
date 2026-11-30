#!/bin/sh
# Installs or updates xrnins on a home server reached over ssh (Termux with runit and Tailscale
# Funnel), next to the xrn sync services. Safe to run again: an update replaces the program and its
# page and restarts it, and leaves the songs, the covers and bot.json alone.
#
#     server/deploy.sh [--force] [ssh-host]      (default: homeserver)
#
# What goes up is the working tree's server/xrnins.py and web/, so it refuses
# uncommitted changes to them (--force sends them anyway) and says which branch
# and commit it is. Any branch will do: a fix can go live before it's merged.
set -eu

FORCE=
if [ "${1:-}" = --force ]; then FORCE=1; shift; fi
HOST=${1:-homeserver}
HERE=$(cd "$(dirname "$0")" && pwd)
REPO=$(cd "$HERE/.." && pwd)
PORT=5239

if git -C "$REPO" rev-parse --git-dir >/dev/null 2>&1; then
    dirty=$(git -C "$REPO" status --porcelain -- server/xrnins.py web)
    if [ -n "$dirty" ] && [ -z "$FORCE" ]; then
        echo "Uncommitted changes to what would go up, so nothing was changed:" >&2
        echo "$dirty" >&2
        echo "Commit them, or run with --force to send them anyway." >&2
        exit 1
    fi
    echo "Deploying $(git -C "$REPO" rev-parse --abbrev-ref HEAD) at $(git -C "$REPO" rev-parse --short HEAD)${dirty:+, with uncommitted changes}"
fi

echo "Testing first..."
if ! (cd "$HERE" && PYTHONDONTWRITEBYTECODE=1 python3 -m unittest test_xrnins >/dev/null 2>&1); then
    echo "The tests failed, so nothing was changed. Run them for details:" >&2
    echo "    cd server && python3 -m unittest test_xrnins" >&2
    exit 1
fi

# What it did, said again at the end.
did=""
# Shows the phone's lines as they come back and keeps them for the end.
report() {
    if [ -n "$1" ]; then
        printf '%s\n' "$1" | sed 's/^/  /'
        did="$did$1
"
    fi
}

echo "Checking $HOST..."
# The run script calls it before it starts the program, and without it would fail, and be started
# again, every second.
ssh "$HOST" '
    if [ ! -x "$HOME/.local/bin/sv-guard" ]; then
        echo "No ~/.local/bin/sv-guard here, which the run script calls first, so nothing was changed." >&2
        echo "Run phone/install-sv-guard from the home-server repo, then deploy again." >&2
        exit 1
    fi
'

echo "Copying it to $HOST..."
# The program and its page go together, never one without the other.
tar czf - --exclude=__pycache__ -C "$HERE" xrnins.py -C "$REPO" web | ssh "$HOST" '
    set -e
    mkdir -p ~/xrnins/data ~/.config/xrnins
    chmod 700 ~/xrnins ~/xrnins/data ~/.config/xrnins
    cd ~/xrnins
    rm -rf web
    tar xzf -
    chmod 755 xrnins.py
    # Termux Python has no time zone data; the daily cover goes at 2am Sydney time.
    pip install --quiet --disable-pip-version-check tzdata || echo "tzdata not installed: the daily cover waits for it"
'

echo "Setting up the service..."
report "$(ssh "$HOST" '
    set -e
    S=$PREFIX/var/service
    export SVDIR=$S
    if [ -d "$S/xrnins" ]; then
        sv restart xrnins >/dev/null
        echo "restarted xrnins with this program"
        exit 0
    fi
    # Built under a dot name, which runit ignores, so it never starts half written.
    T=$S/.xrnins.new
    rm -rf "$T"
    mkdir -p "$T/log"
    cat > "$T/run" <<EOS
#!$PREFIX/bin/sh
# xrnins: the song bot, the Daily Story Bot and their page (see ~/xrnins and the home-server README).
# Login is ~/.config/xrn-sync/users, shared with the sync services; the bot tokens are in bot.json.
# sv-guard (the home-server repo) first stops a copy left running by a dead supervisor.
$HOME/.local/bin/sv-guard '"$PORT"' $HOME/xrnins/xrnins.py || exit 1
exec python $HOME/xrnins/xrnins.py \\
  --port '"$PORT"' --data $HOME/xrnins/data \\
  --users $HOME/.config/xrn-sync/users --config $HOME/.config/xrnins/bot.json 2>&1
EOS
    # Written out, not copied from another service: a fresh phone has none, and they get renamed.
    printf "#!%s/bin/sh\nmkdir -p \"%s/var/log/sv/xrnins\"\nexec svlogd -tt \"%s/var/log/sv/xrnins\"\n" \
        "$PREFIX" "$PREFIX" "$PREFIX" > "$T/log/run"
    chmod 755 "$T/run" "$T/log/run"
    chmod 700 "$T" "$T/log"
    mv "$T" "$S/xrnins"
    echo "installed the xrnins service, on port '"$PORT"'"
')"

echo "Waiting for it to answer..."
tries=0
until [ "$(ssh "$HOST" "curl -s -m 3 http://127.0.0.1:$PORT/health" || true)" = ok ]; do
    tries=$((tries + 1))
    if [ "$tries" -ge 8 ]; then
        echo "It did not start. Its log:" >&2
        ssh "$HOST" 'tail -20 $PREFIX/var/log/sv/xrnins/current' >&2 || true
        exit 1
    fi
    sleep 2
done
# Under its own path too: another program on the port, which sv-guard leaves alone, could answer
# /health, but not /xrnins/health.
if [ "$(ssh "$HOST" "curl -s -m 3 http://127.0.0.1:$PORT/xrnins/health" || true)" != ok ]; then
    echo "It answers /health but not /xrnins/health, so it isn't this program. Its log:" >&2
    ssh "$HOST" 'tail -20 $PREFIX/var/log/sv/xrnins/current' >&2 || true
    exit 1
fi
report "it answers on 127.0.0.1:$PORT/health and /xrnins/health"

# `funnel`, never `serve`: serve rewrites the port as tailnet-only and takes the calendar offline.
echo "Publishing /xrnins..."
report "$(ssh "$HOST" '
    set -e
    tailscale funnel --bg --set-path /xrnins http://127.0.0.1:'"$PORT"' >/dev/null
    echo "published /xrnins, to port '"$PORT"'"
')"
ssh "$HOST" 'tailscale funnel status'

if ssh "$HOST" 'test -s ~/.config/xrnins/bot.json'; then
    ssh "$HOST" 'python ~/xrnins/xrnins.py check --config ~/.config/xrnins/bot.json
        if grep -q covers ~/.config/xrnins/bot.json; then
            python ~/xrnins/xrnins.py check --covers --config ~/.config/xrnins/bot.json --data ~/xrnins/data
        fi' || true
else
    echo "No ~/.config/xrnins/bot.json yet: the page runs, the bot waits for its token (see the README)."
fi

echo
echo "Done. What it did:"
printf '%s' "$did" | sed 's/^/  - /'
