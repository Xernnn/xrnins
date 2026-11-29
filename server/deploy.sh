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
#
# The app was called xrninsta until 30 Nov 2026. On a server still running it under that name, the
# first run moves it over: it stops the xrninsta service and removes it, renames ~/xrninsta to
# ~/xrnins (songs, covers and all) and the songs file in it to data/xrnins.sqlite, moves
# ~/.config/xrninsta (bot.json) to ~/.config/xrnins and the log to xrnins, and starts xrnins on
# the same port. /xrninsta stays published beside /xrnins until it is taken off by hand. Later runs
# find nothing to move.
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

# Nothing here reads bot.json: it moves with its folder, so the bots' tokens are never printed.
echo "Looking for the old xrninsta on $HOST..."
if ! moved=$(ssh "$HOST" '
    set -e
    S=$PREFIX/var/service
    export SVDIR=$S
    OLD=$HOME/xrninsta
    NEW=$HOME/xrnins
    OLD_CONF=$HOME/.config/xrninsta
    NEW_CONF=$HOME/.config/xrnins
    GUARD=$HOME/.local/bin/sv-guard
    LOGS=$PREFIX/var/log/sv
    # Where the songs are now, and are about to be.
    if [ -d "$OLD" ]; then DATA=$OLD/data; else DATA=$NEW/data; fi
    # The run script calls it before it starts the program, and without it would fail, and be
    # started again, every second.
    if [ ! -x "$GUARD" ]; then
        echo "No ~/.local/bin/sv-guard here, which the run script calls first, so nothing was changed." >&2
        echo "Run phone/install-sv-guard from the home-server repo, then deploy again." >&2
        exit 1
    fi
    if [ -d "$OLD" ] && [ -e "$NEW" ]; then
        echo "Both $OLD and $NEW are here, so nothing was changed. Keep the one whose data/ holds the" >&2
        echo "songs, move the other out of the way, and run this again." >&2
        exit 1
    fi
    if [ -d "$OLD_CONF" ] && [ -e "$NEW_CONF" ]; then
        echo "Both $OLD_CONF and $NEW_CONF are here, so nothing was changed. Keep the one whose" >&2
        echo "bot.json holds the bots, move the other out of the way, and run this again." >&2
        exit 1
    fi
    if [ -e "$DATA/xrninsta.sqlite" ] && [ -e "$DATA/xrnins.sqlite" ]; then
        echo "Both xrninsta.sqlite and xrnins.sqlite are in $DATA, so nothing was changed. Keep the one" >&2
        echo "that holds the songs, with its -wal file, move the other out of the way, and run this again." >&2
        exit 1
    fi
    # Stopped first, so nothing writes while the songs move. Then under a dot name, which runsvdir
    # lets go of, and told to exit, so no runsv starts it again.
    if [ -d "$S/xrninsta" ]; then
        sv -v -w 15 down xrninsta >/dev/null 2>&1 || true
        mv "$S/xrninsta" "$S/.xrninsta.old"
    fi
    if [ -d "$S/.xrninsta.old" ]; then
        sv exit "$S/.xrninsta.old" >/dev/null 2>&1 || true
        waited=0
        while sv status "$S/.xrninsta.old" >/dev/null 2>&1; do
            waited=$((waited + 1))
            if [ "$waited" -ge 20 ]; then
                echo "The old xrninsta service did not stop within 20 s, so its songs were not moved." >&2
                echo "Its program is down. Run this again; if it says so again, reboot the phone (adb reboot) first." >&2
                exit 1
            fi
            sleep 1
        done
        rm -rf "$S/.xrninsta.old"
        echo "stopped the xrninsta service and removed it"
        # Its svlogd has gone with its runsv, so the log can move: the new service writes on in it.
        if [ -d "$LOGS/xrninsta" ] && [ ! -e "$LOGS/xrnins" ]; then
            mv "$LOGS/xrninsta" "$LOGS/xrnins"
            echo "moved its log to $LOGS/xrnins"
        fi
    fi
    if [ -d "$OLD" ]; then
        # A copy of the old program left running after its supervisor died would hold the port, and
        # write into the folder about to move. sv-guard stops it, then checks the port is free.
        if ! "$GUARD" '"$PORT"' "$OLD/xrninsta.py" >&2; then
            echo "Port '"$PORT"' is still taken, so the songs were not moved and neither bot runs now." >&2
            echo "Find what holds it (the homeserver report, or ps -eo pid,ppid,args on the phone), stop it, and run this again." >&2
            exit 1
        fi
        # One rename, so the songs and covers are always in exactly one of the two places.
        mv "$OLD" "$NEW"
        rm -rf "$NEW/xrninsta.py" "$NEW/__pycache__"
        echo "moved $OLD to $NEW, songs, covers and all"
    fi
    # The songs file takes the new name. SQLite keeps the latest writes in its -wal file (on 15 Nov
    # every song was there), so -wal and -shm go first and the file itself last: a run stopped
    # half way is finished by the next, and the file never goes on without its -wal.
    if [ -e "$NEW/data/xrninsta.sqlite" ]; then
        for end in -wal -shm; do
            if [ -e "$NEW/data/xrninsta.sqlite$end" ]; then
                mv "$NEW/data/xrninsta.sqlite$end" "$NEW/data/xrnins.sqlite$end"
            fi
        done
        mv "$NEW/data/xrninsta.sqlite" "$NEW/data/xrnins.sqlite"
        echo "renamed the songs file to $NEW/data/xrnins.sqlite"
    fi
    if [ -d "$OLD_CONF" ]; then
        mv "$OLD_CONF" "$NEW_CONF"
        echo "moved $OLD_CONF to $NEW_CONF, bot.json and all"
    fi
'); then
    report "$moved"
    exit 1
fi
if [ -n "$moved" ]; then report "$moved"; else echo "  not there, so nothing to move"; fi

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
# Under both names, as Funnel's two paths reach it. A copy of the old program still on the port
# would answer /health and /xrninsta/health, but not /xrnins/health.
for path in /xrnins /xrninsta; do
    if [ "$(ssh "$HOST" "curl -s -m 3 http://127.0.0.1:$PORT$path/health" || true)" != ok ]; then
        echo "It answers /health but not $path/health, so it isn't this program. Its log:" >&2
        ssh "$HOST" 'tail -20 $PREFIX/var/log/sv/xrnins/current' >&2 || true
        exit 1
    fi
done
report "it answers on 127.0.0.1:$PORT/health, /xrnins/health and /xrninsta/health"

# `funnel`, never `serve`: serve rewrites the port as tailnet-only and takes the calendar offline.
# /xrninsta is set again only while it is there, so a run after it was taken off doesn't bring it back.
echo "Publishing /xrnins..."
report "$(ssh "$HOST" '
    set -e
    tailscale funnel --bg --set-path /xrnins http://127.0.0.1:'"$PORT"' >/dev/null
    echo "published /xrnins, to port '"$PORT"'"
    if tailscale funnel status --json 2>/dev/null | grep -q "\"/xrninsta\""; then
        tailscale funnel --bg --set-path /xrninsta http://127.0.0.1:'"$PORT"' >/dev/null
        echo "kept /xrninsta on the same port, for whatever still uses it"
    fi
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
