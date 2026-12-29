#!/usr/bin/env python3
"""xrnins: the Telegram bot that keeps the song-of-the-day list, and a page to look through it.

It used to be a Google Apps Script bound to a Google Sheet (apps-script/code.gs). This is the same
bot on the home server: the songs live in an SQLite file, the bot asks Telegram for new messages
itself (long polling, so it needs no public address), and the page at /xrnins stands in for the
sheet. Standard library only, plus `bcrypt` to read the shared users file, like the sync servers.

    GET    /health                  200 "ok", no login (for monitoring)
    POST   /session                 with Basic auth: sets the shared sign-in cookie (a device
                                    token can't)
    DELETE /session                 signs this browser out, and ends its cookie on every server
    GET    /api/data                every song and OnHold entry, the genres and their colours, and
                                    each song's video once a playlist is set up; with an ETag, and
                                    304 for the If-None-Match that names it
    GET    /api/status              whether each bot is reaching Telegram, the last cover sent, the one
                                    due by now and the last there is, and how the YouTube playlist is
                                    doing
    POST   /api/songs               {title, artists, genre, day?, fromHold?, video?}: day defaults to the
                                    next; video, a YouTube link, is the song's from the start
    PUT    /api/songs/<id>          {title, artists, day, genre}; needs If-Match: "<updated>"
    DELETE /api/songs/<id>          needs If-Match: "<updated>"
    GET    /api/video?link=<link>   a YouTube link's video, its name and channel, and the title and
                                    artists read from them: {video, name, channel, title, artists}
    POST   /api/youtube/<id>        {"video": "<link>"} sets a song's video by hand, {"video": ""} goes
                                    back to searching, {"skip": true} leaves it out of the playlist
    POST   /api/holds               {title, artists?, genre?, note?}: it goes at the end of the list
    PUT    /api/holds/<id>          {title, artists, genre?, note}; needs If-Match: "<updated>"
    POST   /api/holds/<id>/move     {"before": <id>} or {"after": <id>}: moves it in the list's order
    DELETE /api/holds/<id>          needs If-Match: "<updated>"

Everything under /api needs the owner's login: the first user in the users file, by Basic auth, a
device token (`Authorization: Bearer xrndev_...`, a login of its own for one device and the
services it names, made and revoked by the server's owner in device-tokens.json beside the users
file; see DeviceTokens) or the shared sign-in cookie with an X-Xrn-Client header. Any other path serves web/. Signing out ends
that one cookie: its SHA-256 goes on signed-out.json beside the users file and session.key until it
would have run out, a list that xrnhub, xrnloop-sync and xrnrule-sync (which take the same cookie)
also write to and refuse.

    python3 xrnins.py --data ~/xrnins/data --users ~/.config/xrn-sync/users \\
        --config ~/.config/xrnins/bot.json [--port 5239]
    python3 xrnins.py --version
    python3 xrnins.py song-bot --config ~/.config/xrnins/bot.json
    python3 xrnins.py import <export.xlsx> --data ~/xrnins/data [--replace]
    python3 xrnins.py check --config ~/.config/xrnins/bot.json
    python3 xrnins.py webhook-off --config ~/.config/xrnins/bot.json
    python3 xrnins.py covers <zip or folder of Day_<n>.png> --data ~/xrnins/data
    python3 xrnins.py covers-bot --config ~/.config/xrnins/bot.json
    python3 xrnins.py check|webhook-off --covers --config ~/.config/xrnins/bot.json [--data ...]
    python3 xrnins.py youtube-login --config ~/.config/xrnins/bot.json

bot.json is {"token": "<from BotFather>", "chat": "<the one chat it answers>"}, readable only by
you, which `song-bot` writes. The chat is the number Telegram gives it; with none, or one that isn't
a number, the bot answers no one, says so in its status, and logs each update it ignores. `check`
says which bot the token is, the chat it answers and where Telegram sends its messages now.
`webhook-off` is the switch from Apps Script: it stops Telegram posting to the script, so the
messages come here.

The daily cover (apps-script/coverbot.gs) is a second bot, the Daily Story Bot, with its own token
under "covers" in bot.json ({"covers": {"token": ..., "chat": ...}}, which `covers-bot` writes). At
2am Sydney time it sends that day's cover from <data>/covers, which `covers` fills; `--covers`
points `check` and `webhook-off` at it.

The YouTube playlist (see Playlist) puts every song's video in one playlist on the owner's account,
and keeps it so as songs come and change. `youtube-login` signs the server in and picks the playlist,
under "youtube" in bot.json ({"client_id", "client_secret", "refresh_token", "playlist"}); /api/data
then carries each song's video, and /api/status how the playlist is doing.
"""
import argparse
import base64
import datetime
import functools
import getpass
import gzip
import hashlib
import html
import http.client
import json
import math
import os
import re
import secrets
import sqlite3
import sys
import threading
import time
import unicodedata
import urllib.error
import urllib.parse
import urllib.request
import zipfile
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from xml.etree import ElementTree

# The program's version: the README says it, `--version` prints it, and every answer's Server header
# carries it. /health stays "ok", which deploy.sh and the hub's monitor wait for.
VERSION = "1.6.0"

# ---- what the bot knows (as in code.gs) --------------------------------------------------------

GENRES = ["VPOP", "USUK", "JPOP", "MISC", "KPOP", "GAME", "INST", "VOCALOID"]
# parse_genre strips punctuation first ("US-UK", "J-Pop", "k pop"), so only real nicknames are here.
GENRE_ALIASES = {"VOCA": "VOCALOID", "INSTRUMENTAL": "INST"}
GENRE_COLORS = {"VPOP": "#f4cccc", "USUK": "#cfe2f3", "JPOP": "#d9d2e9", "MISC": "#e6e6e6", "KPOP": "#f9cb9c",
                "GAME": "#b6d7a8", "INST": "#ffe599", "VOCALOID": "#b4a7d6"}
ONHOLD_TITLE_MATCH_MIN = 0.88
DUP_TITLE_MIN, DUP_ARTIST_MIN = 0.90, 0.88
ONHOLD_PER_PAGE = 8
SEARCH_PER_PAGE = 5
SEARCH_KEEP_S = 21600  # a search's pages turn for 6 hours after the last turn
WAIT_KEEP_S = 3600  # a question waiting for typed text (an artist, a song to hold or find) lapses after an hour
BACK_TO_STATS = {"text": "↩️ Quay lại", "callback_data": "stats_menu"}
EXPIRED = "⌛ Phiên đã hết hạn, gửi lại bài nhé."
BUSY = "⚠️ Hệ thống bận, vui lòng thử lại sau."
COMMANDS = [
    {"command": "add", "description": "Thêm bài: Tên ⏎ Artist ⏎ Genre"},
    {"command": "hold", "description": "Đưa bài vào OnHold"},
    {"command": "search", "description": 'Tìm theo tên, artist, genre hoặc "day 26"'},
    {"command": "stats", "description": "Thống kê & quản lý OnHold"},
    {"command": "remind", "description": "Nhắc khi ngày mai chưa có bài"},
    {"command": "cancel", "description": "Huỷ thao tác đang dở"},
    {"command": "start", "description": "Hướng dẫn sử dụng"},
]

# The daily cover (apps-script/coverbot.gs, the Daily Story Bot): a bot of its own, with its own token.
COVER_ZONE = "Australia/Sydney"
COVER_AT = (2, 0)  # 2am there, daylight saving or not, when the script's trigger ran
COVER_EPOCH, COVER_EPOCH_DAY = datetime.date(2026, 10, 18), 263  # the script's START_DATE_STRING and START_DAY_NUMBER
COVER_NAME = re.compile(r"Day_([0-9]{1,6})\.png")
COVER_MAX_BYTES = 10 * 1024 * 1024  # the most Telegram takes for a photo
COVER_RETRY_S, COVER_RETRY_MAX_S = 300, 1800  # after a cover didn't go: 5 min, doubling to half an hour
COVER_WARN_DAYS = 30  # from this many days before the last cover, each day's send says so
COVER_CAPTION_MAX = 1024  # the most Telegram takes for a photo's caption
COVER_LATE_S = 15 * 60  # a cover not sent this long after 2am is behind, and the page says so
PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"
COVER_COMMANDS = [
    {"command": "sendnow", "description": "Gửi ảnh của hôm nay ngay"},
    {"command": "start", "description": "Hướng dẫn sử dụng"},
]
# A chat as Telegram numbers it: a person's id, or a group's (negative). Both bots answer one each.
CHAT_ID = re.compile(r"-?[0-9]{1,20}")

# ---- the server ---------------------------------------------------------------------------------

PREFIX = "/xrnins"
MAX_BODY = 64 * 1024
POLL_S = 50  # how long Telegram holds a getUpdates open when nothing comes
POLL_AGAIN_S = (0, 2, 5, 15, 30)  # after a poll that didn't get through: at once, then less and less often
TROUBLE_S = 300  # how long polls go unanswered before the log and the page say so
MAX_TITLE, MAX_ARTISTS, MAX_NOTE = 200, 300, 1000
WEB_TYPES = {
    ".html": "text/html; charset=utf-8",
    ".js": "text/javascript; charset=utf-8",
    ".css": "text/css; charset=utf-8",
    ".svg": "image/svg+xml",
    ".webmanifest": "application/manifest+json",
    ".woff2": "font/woff2",
}
# What send() gzips when the caller takes it. The font is packed already.
PACKED = ("text/", "application/json", "application/manifest+json", "image/svg+xml")
WEB_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,80}")
BASE_HEADERS = {
    "X-Content-Type-Options": "nosniff",
    "X-Frame-Options": "DENY",
    "Referrer-Policy": "no-referrer",
    "Content-Security-Policy": (
        "default-src 'none'; script-src 'self'; style-src 'self'; img-src 'self'; font-src 'self'; connect-src 'self'; "
        "manifest-src 'self'; base-uri 'self'; form-action 'none'; frame-ancestors 'none'"
    ),
}


# ---- matching, ported from code.gs line for line --------------------------------------------------
#
# The same thresholds decide what's a duplicate on both sides of the move, so these follow the
# script's arithmetic exactly. Where JavaScript and Python differ, the JavaScript wins: its \b and
# \d are ASCII, and Math.round sends a half up.

def js_round(x):
    return math.floor(x + 0.5)


def letter_number_or_space(c):
    return unicodedata.category(c)[0] in "LN" or c.isspace()


def normalize_title(s):
    """Lower case, no accents (đ by hand: it has no decomposition), no (...) or [...], no feat/ft,
    letters and numbers only. Japanese and Korean stay letters, so their titles aren't emptied."""
    return normalized(str(s or ""))


@functools.lru_cache(maxsize=4096)  # a search or a duplicate check asks for every title in the list, and for its own each time
def normalized(s):
    s = unicodedata.normalize("NFD", s.lower())
    s = "".join(c for c in s if not unicodedata.category(c).startswith("M")).replace("\u0111", "d")
    s = re.sub(r"\(.*?\)|\[.*?\]", " ", s)
    s = re.sub(r"\b(feat|ft)\b\.?", " ", s, flags=re.ASCII)
    s = "".join(c if letter_number_or_space(c) else " " for c in s)
    return re.sub(r"\s+", " ", s).strip()


def split_artists(text):
    return [a.strip() for a in str(text or "").split(",") if a.strip()]


def normalize_artist_list(text):
    return [n for n in (normalize_title(a) for a in split_artists(text)) if n]


def contains_words(hay, needle):
    """Whole-word containment on normalized strings: "em" is in "em muon duoc bay", not in "remember"."""
    return bool(needle) and f" {needle} " in f" {hay} "


def levenshtein(a, b):
    """The edits between two strings, a whole column of the table at a time (Myers' algorithm, as
    Hyyrö has it): a bit for each letter of the longer one says whether the count goes up or down
    there. Cell by cell, a search went through some 300 cells for each song in the list."""
    if len(a) < len(b):
        a, b = b, a
    if a == b or not b:
        return len(a) - len(b)
    at = {}  # letter -> the places it has in a
    for i, c in enumerate(a):
        at[c] = at.get(c, 0) | 1 << i
    every, last = (1 << len(a)) - 1, 1 << (len(a) - 1)
    up, down, edits = every, 0, len(a)
    for c in b:
        same = at.get(c, 0)
        level = (((same & up) + up) ^ up) | same | down
        right_up, right_down = down | ~(level | up), level & up
        edits += 1 if right_up & last else -1 if right_down & last else 0
        right_up, right_down = right_up << 1 | 1, right_down << 1
        up, down = (right_down | ~(level | right_up)) & every, right_up & level & every
    return edits


def numbers_in(s):
    return " ".join(re.findall(r"[0-9]+", s))


def similarity(a, b):
    """Whole-string fuzzy match, for typos only. A different number is never the same song: "Part 1"
    and "Part 2" are one edit apart."""
    a, b = normalize_title(a), normalize_title(b)
    if not a or not b:
        return 0
    if a == b:
        return 1
    score = max(0, 1 - levenshtein(a, b) / max(len(a), len(b)))
    return score if numbers_in(a) == numbers_in(b) else min(score, 0.8)


def artist_similarity(a, b):
    """Artists get a partial-name bonus: "Sơn Tùng" and "Sơn Tùng M-TP" are the same person."""
    na, nb = normalize_title(a), normalize_title(b)
    score = similarity(na, nb)
    return max(score, 0.92) if contains_words(na, nb) or contains_words(nb, na) else score


def best_artist_similarity(input_artists, db_artists):
    mine, theirs = normalize_artist_list(input_artists), normalize_artist_list(db_artists)
    if not mine or not theirs:
        return 0
    return sum(max(artist_similarity(a, b) for b in theirs) for a in mine) / len(mine)


def search_score(query, title, artists):
    """0 when the row shouldn't show. Search, unlike the duplicate checks, takes part of a title, but
    only whole words, ranked by how much of the title the query covers."""
    q, t = normalize_title(query), normalize_title(title)
    title_score = similarity(query, title)
    if contains_words(t, q) or contains_words(q, t):
        title_score = max(title_score, 0.80 + 0.15 * min(len(q), len(t)) / max(len(q), len(t)))
    artist_score = best_artist_similarity(query, artists)
    bonus = 0.15 if any(contains_words(a, q) or contains_words(q, a) for a in normalize_artist_list(artists)) else 0
    if title_score < 0.55 and artist_score < 0.70 and not bonus:
        return 0
    return max(title_score, artist_score * 0.8 + bonus)


def parse_genre(s):
    """ "us-uk", "J-Pop", "voca" -> a genre, or '' when it isn't one."""
    g = re.sub(r"[^A-Z]", "", str(s or "").upper())
    return g if g in GENRES else GENRE_ALIASES.get(g, "")


def esc(s):
    """Every value from a person goes through this: a bare < or & makes Telegram refuse the message."""
    return str("" if s is None else s).replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def truncate(s, n):
    s = str(s)
    return s[:n - 1] + "…" if len(s) > n else s


def split_first(s):
    head, sep, tail = s.partition("_")
    return (head, tail) if sep else (s, "")


def short_hash(s, length):
    """Apps Script's base64EncodeWebSafe(MD5(s)), cut short: the same refs the script put on buttons."""
    return base64.urlsafe_b64encode(hashlib.md5(str(s).encode("utf-8")).digest()).decode()[:length]


def ref_of(record):
    """A button's handle on a record: its id and a hash of its title, so a button made before the
    record was changed or deleted is caught instead of acting on something else. Imported rows keep
    their sheet row as their id, so the script's own buttons still work here."""
    return f"{record['id']}_{short_hash(record['title'].strip(), 8)}"


def int_or(text, fallback):
    try:
        return int(text)
    except (TypeError, ValueError):
        return fallback


def now_ms():
    return int(time.time() * 1000)


# ---- storage --------------------------------------------------------------------------------------

SCHEMA = """
CREATE TABLE IF NOT EXISTS songs(
    id INTEGER PRIMARY KEY AUTOINCREMENT, title TEXT NOT NULL, artists TEXT NOT NULL,
    day INTEGER NOT NULL, genre TEXT NOT NULL, added INTEGER, updated INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS holds(
    id INTEGER PRIMARY KEY AUTOINCREMENT, title TEXT NOT NULL, artists TEXT NOT NULL DEFAULT '',
    note TEXT NOT NULL DEFAULT '', added INTEGER, updated INTEGER NOT NULL,
    genre TEXT NOT NULL DEFAULT '', pos INTEGER NOT NULL DEFAULT 0);
CREATE TABLE IF NOT EXISTS chat_state(user TEXT PRIMARY KEY, state TEXT NOT NULL, at INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS searches(key TEXT PRIMARY KEY, query TEXT NOT NULL, at INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS meta(key TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS youtube(
    song INTEGER PRIMARY KEY, video TEXT NOT NULL DEFAULT '', name TEXT NOT NULL DEFAULT '',
    channel TEXT NOT NULL DEFAULT '', query TEXT NOT NULL DEFAULT '', manual INTEGER NOT NULL DEFAULT 0,
    item TEXT NOT NULL DEFAULT '', skip INTEGER NOT NULL DEFAULT 0, note TEXT NOT NULL DEFAULT '',
    at INTEGER NOT NULL DEFAULT 0);
"""
SONG_FIELDS = "id, title, artists, day, genre, added, updated"
HOLD_FIELDS = "id, title, artists, genre, note, added, updated"


class Store:
    """The songs and the bot's memory, in one SQLite file. One lock covers every read and write, so
    the bot and the page never interleave: what the script needed LockService for."""

    def __init__(self, folder):
        os.makedirs(folder, mode=0o700, exist_ok=True)
        self.path = os.path.join(folder, "xrnins.sqlite")
        self.lock = threading.RLock()
        self.db = sqlite3.connect(self.path, check_same_thread=False, timeout=10)
        self.db.row_factory = sqlite3.Row
        self.db.execute("PRAGMA journal_mode=WAL")
        self.db.executescript(SCHEMA)
        self.add_hold_columns()
        self.dirty = threading.Event()  # set when a song is added, changed or deleted: the playlist follows

    def add_hold_columns(self):
        """Holds made before 1.4.0 had no genre and no place of their own: their order was their ids',
        which their places start as."""
        have = {r[1] for r in self.db.execute("PRAGMA table_info(holds)")}
        if "pos" in have:
            return
        with self.db:
            if "genre" not in have:
                self.db.execute("ALTER TABLE holds ADD COLUMN genre TEXT NOT NULL DEFAULT ''")
            self.db.execute("ALTER TABLE holds ADD COLUMN pos INTEGER NOT NULL DEFAULT 0")
            self.db.execute("UPDATE holds SET pos = id")

    def rows(self, sql, params=()):
        with self.lock:
            return [dict(r) for r in self.db.execute(sql, params)]

    def songs(self):
        return self.rows(f"SELECT {SONG_FIELDS} FROM songs ORDER BY id")

    def holds(self):
        return self.rows(f"SELECT {HOLD_FIELDS} FROM holds ORDER BY pos, id")

    def song(self, sid):
        found = self.rows(f"SELECT {SONG_FIELDS} FROM songs WHERE id = ?", (sid,))
        return found[0] if found else None

    def hold(self, hid):
        found = self.rows(f"SELECT {HOLD_FIELDS} FROM holds WHERE id = ?", (hid,))
        return found[0] if found else None

    def next_day(self):
        with self.lock:
            (top,) = self.db.execute("SELECT MAX(day) FROM songs WHERE day > 0").fetchone()
        return (top or 0) + 1

    def add_song(self, title, artists, genre, day=None, from_hold=None, video=None):
        """[video] ({video, name?, channel?}) is the song's from the start, as one set by hand: in the
        same go, so the playlist, woken by the new song, never searches for one."""
        with self.lock, self.db:
            if day is None:
                day = self.next_day()
            stamp = now_ms()
            cur = self.db.execute("INSERT INTO songs(title, artists, day, genre, added, updated) VALUES(?,?,?,?,?,?)",
                                  (title, artists, day, genre, stamp, stamp))
            if from_hold is not None:
                self.db.execute("DELETE FROM holds WHERE id = ?", (from_hold,))
            if video and video.get("video"):
                self.set_youtube(cur.lastrowid, video=video["video"], name=video.get("name") or "",
                                 channel=video.get("channel") or "", manual=1, skip=0, note="")
            self.dirty.set()
            return self.song(cur.lastrowid)

    def add_hold(self, title, artists, note, genre=""):
        """A new hold goes at the end of the list."""
        with self.lock, self.db:
            stamp = now_ms()
            (last,) = self.db.execute("SELECT MAX(pos) FROM holds").fetchone()
            cur = self.db.execute("INSERT INTO holds(title, artists, genre, note, added, updated, pos) VALUES(?,?,?,?,?,?,?)",
                                  (title, artists, genre, note, stamp, stamp, (last or 0) + 1))
            return self.hold(cur.lastrowid)

    def move_hold(self, hid, before=None, after=None):
        """Puts the hold just before [before] or just after [after], another hold's id, and numbers the
        list again from 1. The new list; None if either hold is gone. Moving doesn't count as a change
        to the hold, so a form open on it on another page still saves."""
        other = before if before is not None else after
        with self.lock, self.db:
            order = [r[0] for r in self.db.execute("SELECT id FROM holds ORDER BY pos, id")]
            if hid not in order or other not in order:
                return None
            if hid != other:
                order.remove(hid)
                at = order.index(other)
                order.insert(at if before is not None else at + 1, hid)
            self.db.executemany("UPDATE holds SET pos = ? WHERE id = ?", [(n, rid) for n, rid in enumerate(order, 1)])
        return self.holds()

    def update(self, table, rid, fields, expect=None):
        """The new record; None if there's no such id; False if it changed since [expect]."""
        with self.lock, self.db:
            cur = self.song(rid) if table == "songs" else self.hold(rid)
            if cur is None:
                return None
            if expect is not None and cur["updated"] != expect:
                return False
            stamp = max(now_ms(), cur["updated"] + 1)
            cols = ", ".join(f"{k} = ?" for k in fields)
            self.db.execute(f"UPDATE {table} SET {cols}, updated = ? WHERE id = ?", (*fields.values(), stamp, rid))
            if table == "songs":
                self.dirty.set()
            return self.song(rid) if table == "songs" else self.hold(rid)

    def delete(self, table, rid, expect=None):
        """True when deleted; None if there's no such id; False if it changed since [expect]."""
        with self.lock, self.db:
            cur = self.song(rid) if table == "songs" else self.hold(rid)
            if cur is None:
                return None
            if expect is not None and cur["updated"] != expect:
                return False
            self.db.execute(f"DELETE FROM {table} WHERE id = ?", (rid,))
            if table == "songs":
                self.dirty.set()
            return True

    def get_state(self, user, newer_than=None):
        """The user's step in a conversation, or None; with [newer_than] (ms), None if it's older."""
        found = self.rows("SELECT state, at FROM chat_state WHERE user = ?", (user,))
        if found and newer_than is not None and found[0]["at"] < newer_than:
            return None
        try:
            return json.loads(found[0]["state"]) if found else None
        except ValueError:
            return None

    def set_state(self, user, state):
        with self.lock, self.db:
            self.db.execute("INSERT OR REPLACE INTO chat_state VALUES(?,?,?)",
                            (user, json.dumps(state, ensure_ascii=False), now_ms()))

    def clear_state(self, user):
        with self.lock, self.db:
            self.db.execute("DELETE FROM chat_state WHERE user = ?", (user,))

    def put_search(self, key, query):
        with self.lock, self.db:
            self.db.execute("INSERT OR REPLACE INTO searches VALUES(?,?,?)", (key, query, now_ms()))
            self.db.execute("DELETE FROM searches WHERE at < ?", (now_ms() - SEARCH_KEEP_S * 1000,))

    def get_search(self, key):
        found = self.rows("SELECT query FROM searches WHERE key = ? AND at >= ?", (key, now_ms() - SEARCH_KEEP_S * 1000))
        return found[0]["query"] if found else None

    def meta(self, key, fallback=None):
        found = self.rows("SELECT value FROM meta WHERE key = ?", (key,))
        return found[0]["value"] if found else fallback

    def set_meta(self, key, value):
        with self.lock, self.db:
            self.db.execute("INSERT OR REPLACE INTO meta VALUES(?,?)", (key, str(value)))

    def youtube(self):
        """{song id: its video and its place in the playlist}, for the songs the playlist has dealt with."""
        return {r["song"]: r for r in self.rows("SELECT * FROM youtube")}

    def youtube_row(self, sid):
        found = self.rows("SELECT * FROM youtube WHERE song = ?", (sid,))
        return found[0] if found else None

    def set_youtube(self, sid, **fields):
        """Changes [fields] (of YT_FIELDS) of a song's video; returns the whole row."""
        assert fields and set(fields) <= set(YT_FIELDS), fields
        with self.lock, self.db:
            self.db.execute("INSERT OR IGNORE INTO youtube(song) VALUES(?)", (sid,))
            cols = ", ".join(f"{k} = ?" for k in fields)
            self.db.execute(f"UPDATE youtube SET {cols}, at = ? WHERE song = ?", (*fields.values(), now_ms(), sid))
            return self.rows("SELECT * FROM youtube WHERE song = ?", (sid,))[0]

    def drop_youtube(self, sid):
        with self.lock, self.db:
            self.db.execute("DELETE FROM youtube WHERE song = ?", (sid,))


# ---- Telegram ------------------------------------------------------------------------------------

class Telegram:
    base = "https://api.telegram.org"

    def __init__(self, token):
        self.token = token
        self.lost = ""  # why the last poll that didn't reach Telegram didn't

    def call(self, method, payload=None, timeout=15):
        """Telegram's answer as a dict ({"ok": false, ...} on a refusal), or None if it couldn't be
        reached. Like the script's muteHttpExceptions, a failed send never stops the bot."""
        data = json.dumps(payload or {}, ensure_ascii=False).encode()
        return self.post(method, data, "application/json", timeout)

    def upload(self, method, fields, name, filename, content, timeout=60):
        """[method] with a PNG: [fields] as the form's fields and [content] as its file [name]. The
        cover goes up from disk, where the script handed Telegram a blob from Drive, so it needs no
        public address."""
        boundary = "xrnins-" + secrets.token_hex(16)
        parts = [f'--{boundary}\r\nContent-Disposition: form-data; name="{k}"\r\n\r\n{v}\r\n'.encode()
                 for k, v in fields.items()]
        parts.append(f'--{boundary}\r\nContent-Disposition: form-data; name="{name}"; filename="{filename}"\r\n'
                     "Content-Type: image/png\r\n\r\n".encode() + content + b"\r\n")
        parts.append(f"--{boundary}--\r\n".encode())
        return self.post(method, b"".join(parts), f"multipart/form-data; boundary={boundary}", timeout)

    def post(self, method, data, ctype, timeout):
        req = urllib.request.Request(f"{self.base}/bot{self.token}/{method}", data=data,
                                     headers={"Content-Type": ctype})
        try:
            with urllib.request.urlopen(req, timeout=timeout) as r:
                answer = json.loads(r.read())
        except urllib.error.HTTPError as e:
            try:
                answer = json.loads(e.read())
            except (ValueError, OSError, http.client.HTTPException):  # not JSON, or cut short: its code still says what it was
                answer = {"ok": False, "error_code": e.code, "description": str(e)}
        except (OSError, ValueError, http.client.HTTPException) as e:
            # HTTPException: an answer cut short (IncompleteRead), which isn't an OSError, or a token
            # http.client won't put in a URL (InvalidURL), whose refusal says the URL, token and all.
            said = f"{type(e).__name__}: {e}"
            for shown in {self.token, repr(self.token)[1:-1]} - {""}:
                said = said.replace(shown, "<token>")
            # A poll is the poller's to report, if it lasts: nothing is lost by it, as the next one
            # brings what this one would have.
            if method == "getUpdates":
                self.lost = said
            else:
                log(f"telegram {method}: {said}")
            return None
        if not isinstance(answer, dict):
            answer = {"ok": False, "description": "not a JSON object"}
        # A refused send left no trace: a reply over the length limit, or a rate limit (429), and
        # the chat simply heard nothing. getUpdates' refusals are the poller's to report, once each.
        if not answer.get("ok") and method != "getUpdates":
            log(f"telegram {method} refused: {answer.get('error_code')}: {answer.get('description', '')}")
        return answer


def log(text):
    sys.stderr.write(text + "\n")
    sys.stderr.flush()


# ---- the bot ---------------------------------------------------------------------------------------

class Chat:
    """The one chat a bot answers, as bot.json names it ([where] in bot.json, for [name] in the log).
    Only a chat id counts: from 18 to 21 Nov 2026 the song bot's "chat" was a pasted
    "<your chat id>", which counted as set because it wasn't empty, so the bot ignored every
    message while its log said ok. Now that answers no one and says why, at start and after. A
    chat id that is another chat's was as quiet: now each message from another chat is logged, and
    the status isn't ok until the bot's own chat is heard from again."""

    def __init__(self, chat, where, name):
        self.id = str("" if chat is None else chat).strip()
        self.where = where
        self.name = name
        self.usable = bool(CHAT_ID.fullmatch(self.id))
        self.stranger = None  # the last other chat a message came from, since this one's last

    def fault(self):
        """What's wrong with the chat bot.json names, or "" if nothing is."""
        if not self.id:
            return f'no "chat" {self.where}'
        if not self.usable:
            shown = json.dumps(truncate(self.id, 40), ensure_ascii=False)
            return f'the "chat" {self.where} is {shown}, which isn\'t a chat id (a number such as 123456789)'
        return ""

    def problem(self, does="answers no one"):
        """(state, why) for a status when the bot can't answer its chat, or None when it can."""
        fault = self.fault()
        return (("nochat" if not self.id else "badchat"), f"{fault}, so it {does}") if fault else None

    def state(self):
        """(state, why) for the poller's status after a poll that worked: a fault in bot.json, or
        another chat heard from last, or ok."""
        if self.problem():
            return self.problem()
        if self.stranger:
            return "otherchat", f'a message came from chat {self.stranger}, but the "chat" {self.where} is {self.id}'
        return ("ok",)

    def is_ours(self, chat):
        return self.usable and chat == self.id

    def lets_in(self, chat, update):
        """Whether an update from [chat] is the bot's to answer."""
        if self.is_ours(chat):
            self.stranger = None
            return True
        if not self.usable:
            log(f'{self.name}: update {update.get("update_id")} from chat {chat or "?"} ignored: {self.fault()}')
        else:
            log(f'{self.name}: update {update.get("update_id")} from chat {chat or "?"} ignored: '
                f'the "chat" {self.where} is {self.id}')
            self.stranger = chat or "?"
        return False


class Bot:
    """code.gs's doPost and everything it calls, with the sheet swapped for the store."""

    def __init__(self, store, tg, allowed_chat=""):
        self.store = store
        self.tg = tg
        self.chat = Chat(allowed_chat, "in bot.json", "bot")
        self.zone = load_zone(COVER_ZONE)  # the owner's: the reminder's hour is on their clock
        self.videos = VideoReader()  # serve() gives it the playlist's sign-in, when there is one

    def now(self):
        return datetime.datetime.now(self.zone)

    # -- sending, as the script's helpers did --

    def send(self, chat, text):
        self.tg.call("sendMessage", {"chat_id": chat, "text": text, "parse_mode": "HTML"})

    def send_inline(self, chat, text, keyboard):
        self.tg.call("sendMessage", {"chat_id": chat, "text": text, "parse_mode": "HTML",
                                     "reply_markup": {"inline_keyboard": keyboard}})

    def edit(self, chat, msg, text):
        self.tg.call("editMessageText", {"chat_id": chat, "message_id": msg, "text": text, "parse_mode": "HTML"})

    def edit_inline(self, chat, msg, text, keyboard):
        self.tg.call("editMessageText", {"chat_id": chat, "message_id": msg, "text": text, "parse_mode": "HTML",
                                         "reply_markup": {"inline_keyboard": keyboard}})

    def delete_message(self, chat, msg):
        self.tg.call("deleteMessage", {"chat_id": chat, "message_id": msg})

    def answer_callback(self, cid, text):
        self.tg.call("answerCallbackQuery", {"callback_query_id": cid, "text": text or ""})

    # -- one update --

    def refused(self, chat, update):
        """Whether [chat] isn't the one the bot answers. With no chat in bot.json it answers none:
        an empty one used to mean anyone who found the bot could read, add and delete."""
        return not self.chat.lets_in(chat, update)

    def handle(self, update):
        try:
            if update.get("callback_query"):
                cb = update["callback_query"]
                chat = str(((cb.get("message") or {}).get("chat") or {}).get("id", ""))
                if self.refused(chat, update):
                    return
                # Always answer, or the tapped button keeps spinning.
                toast = ""
                try:
                    toast = self.on_callback(cb)
                finally:
                    self.answer_callback(cb["id"], toast)
            elif (update.get("message") or {}).get("text"):
                msg = update["message"]
                chat = str(msg["chat"]["id"])
                if self.refused(chat, update):
                    return
                self.on_message(chat, msg)
        except Exception as err:  # noqa: BLE001 - as the script did: say so in the chat, keep going
            log(f"update {update.get('update_id')}: {type(err).__name__}: {err}")
            chat = None
            if update.get("message"):
                chat = str(update["message"]["chat"]["id"])
            elif update.get("callback_query"):
                chat = str(((update["callback_query"].get("message") or {}).get("chat") or {}).get("id", "")) or None
            if chat and self.chat.is_ours(chat):
                self.tg.call("sendMessage", {"chat_id": chat, "text": f"❌ CRASH LOG:\n{type(err).__name__}: {err}"})

    def on_message(self, chat, message):
        # Only the bot's name that Telegram appends to commands in groups (/search@example_song_bot).
        text = re.sub(r"^(/\w+)@\w+", r"\1", message["text"].strip(), flags=re.ASCII)
        # The command as a whole word: "/adds Em" or "/holdx" is no /add or /hold, but a mistyped
        # command, which startswith() let through to be added or held under that name.
        cmd = re.match(r"/(\w+)", text, flags=re.ASCII)
        command, rest = (cmd.group(1).lower(), text[cmd.end():].strip()) if cmd else (None, "")
        user = str(message["from"]["id"])
        # Only a recent question takes typed text as its answer: days after "Artist(s)?" went
        # unanswered, a whole new song became that old title's artist.
        state = self.store.get_state(user, newer_than=now_ms() - WAIT_KEEP_S * 1000)

        if command == "start":
            self.store.clear_state(user)
            self.send(chat, "Chào bạn! 🎵\nGửi tên bài hát bất kỳ để thêm (Tên ⏎ Artist ⏎ Genre), hoặc link YouTube của bài, hoặc dùng lệnh:\n\n"
                            "/add — thêm bài mới\n/hold — đưa bài vào OnHold\n/search — tìm theo tên, artist, genre hoặc \"day 26\"\n"
                            "/stats — thống kê & quản lý OnHold\n/remind — nhắc khi ngày mai chưa có bài\n/cancel — huỷ thao tác đang dở")
            return
        if command == "cancel":
            self.store.clear_state(user)
            self.send(chat, "❌ Đã huỷ tác vụ.")
            return
        if command == "search":
            self.store.clear_state(user)
            if rest:
                self.search(chat, rest, 0)
            else:
                self.store.set_state(user, {"step": "await_search"})
                self.send(chat, "🔍 Nhập tên bài hát hoặc tên artist để tìm:")
            return
        if command == "stats":
            self.store.clear_state(user)
            self.send_inline(chat, self.stats_header(), stats_menu())
            return
        if command == "remind":
            self.store.clear_state(user)
            hour = int_or(rest, -1) if rest.isdigit() else (None if rest.lower() in ("off", "tắt") else -1)
            if rest and (hour is None or 0 <= hour <= 23):
                self.set_reminder(hour)
                self.send(chat, reminder_text(hour))
            else:
                self.send_inline(chat, reminder_text(remind_hour(self.store)), reminder_buttons(remind_hour(self.store)))
            return
        if command == "add":
            self.store.clear_state(user)
            if rest:
                self.add_input(chat, user, rest)
            else:
                self.send(chat, "➕ Nhập thông tin bài hát.\n\nCó thể nhập 1, 2 hoặc 3 dòng:\n• Tên bài\n• Artist(s)\n• Genre\n\n"
                                "Mẹo: gửi luôn /add kèm các dòng trên để thêm nhanh.")
            return
        if command == "hold":
            self.store.clear_state(user)
            if rest:
                self.hold_input(chat, user, rest)
            else:
                self.store.set_state(user, {"step": "await_hold"})
                self.send(chat, "📝 Đang ở chế độ <b>Hold</b>.\nVui lòng gửi thông tin bài hát theo định dạng (mỗi thông tin một dòng):\n\n"
                                "<i>Tên bài hát\nTên Ca sĩ\nGhi chú (tùy chọn)</i>\n\nVí dụ:\nĐưa Nhau Đi Trốn\nĐen Vâu, Linh Cáo\nCần tìm beat chuẩn")
            return
        # A mistyped command ("/serch Em") would otherwise be added as a song called "/serch Em".
        if text.startswith("/"):
            self.send(chat, "❓ Không có lệnh này. Dùng /add, /hold, /search, /stats, /remind hoặc /cancel.")
            return

        if state:
            step = state.get("step")
            if step == "await_hold":
                self.store.clear_state(user)
                self.hold_input(chat, user, text)
                return
            if step == "await_search":
                self.store.clear_state(user)
                self.search(chat, text, 0)
                return
            if step == "await_artist" and youtube_link(text) is None:
                refusal = too_long(artists=text)
                if refusal:
                    self.send(chat, refusal)
                    return
                state["artists"] = text
                state["step"] = "await_genre"
                self.store.set_state(user, state)
                self.genre_buttons(chat, state.get("title", ""), state["artists"], state.get("video"))
                return
            if step in ("await_genre", "await_title") and state.get("video") and youtube_link(text) is None:
                # A song from a link: what's typed now is its title and artist, put right; the video stays.
                self.add_input(chat, user, text, state["video"])
                return
        self.add_input(chat, user, text)

    def genre_buttons(self, chat, title, artists, video=None):
        buttons = rows_of_three([{"text": g, "callback_data": "add_" + g} for g in GENRES])
        buttons[-1].append({"text": "❌ Huỷ", "callback_data": "cancel_add"})
        self.send_inline(chat, f"🎵 <b>{esc(title)}</b>\n👤 {esc(artists)}" + video_line(video) + "\n\nChọn Genre:", buttons)

    def add_input(self, chat, user, text, video=None):
        """1-3 lines: title, artist, genre. A YouTube link as the first line is the song's video, its
        title and artist read from it, and the lines after it put them right. [video] is a video
        already picked by a link, kept through lines that put its song's title and artist right."""
        lines = [line.strip() for line in text.split("\n") if line.strip()]
        link = youtube_link(lines[0]) if lines else None
        if link is not None:
            if not link:
                self.send(chat, "⚠️ Link này không có video.")
                return
            video = self.videos.read(link)
            if video is None:
                self.send(chat, "⚠️ Không tìm thấy video này trên YouTube.")
                return
            lines = [video["title"], video["artists"]] if len(lines) == 1 else lines[1:]
            lines = [line for line in lines if line]
        title = lines[0] if lines else ""
        artists = lines[1] if len(lines) > 1 else ""
        genre = parse_genre(lines[2] if len(lines) > 2 else "")
        refusal = too_long(title=title, artists=artists)
        kept = {k: video[k] for k in ("video", "name", "channel")} if video else None
        if refusal:
            self.send(chat, refusal)
        elif title and artists and genre:
            self.try_add(chat, user, title, artists, genre, video=kept)
        elif title and artists:
            self.store.set_state(user, {"step": "await_genre", "title": title, "artists": artists, "video": kept})
            self.genre_buttons(chat, title, artists, kept)
        elif title:
            self.store.set_state(user, {"step": "await_artist", "title": title, "video": kept})
            self.send(chat, f"Nhập Artist(s) cho:\n🎵 <b>{esc(title)}</b>" + video_line(kept))
        elif kept:  # YouTube couldn't be read: the video waits for its song's title and artist
            self.store.set_state(user, {"step": "await_title", "video": kept})
            self.send(chat, "Nhập Tên bài ⏎ Artist(s) cho:" + video_line(kept))

    def on_callback(self, cb):
        """An optional toast for the tapped button."""
        chat, msg = cb["message"]["chat"]["id"], cb["message"]["message_id"]
        user = str(cb["from"]["id"])
        data = cb.get("data") or ""
        store = self.store

        if data in ("cancel_add", "close_msg"):
            store.clear_state(user)
            self.delete_message(chat, msg)
            return None

        if data.startswith("add_"):
            state, genre = store.get_state(user), data[4:]
            if not state or state.get("step") != "await_genre" or genre not in GENRES:
                return EXPIRED
            store.clear_state(user)
            self.delete_message(chat, msg)
            self.try_add(chat, user, state["title"], state["artists"], genre, video=state.get("video"))
            return None

        if data in ("force_add", "force_hold"):
            state = store.get_state(user)
            if not state or state.get("step") != ("confirm_dup" if data == "force_add" else "confirm_hold"):
                return EXPIRED
            store.clear_state(user)
            self.delete_message(chat, msg)
            if data == "force_add":
                self.try_add(chat, user, state["title"], state["artists"], state["genre"], force=True, video=state.get("video"))
            else:
                self.hold_song(chat, user, state["title"], state.get("artists", ""), state.get("note", ""), force=True)
            return None

        # undo_/unhold_ carry the song they were made for, so they keep working after other commands.
        if data.startswith(("undo_", "unhold_")):
            undo = data.startswith("undo_")
            with store.lock:  # found and changed in one go; Telegram is told after, outside the lock
                song = self.by_ref(store.song, split_first(data)[1])
                if song and undo:
                    store.delete("songs", song["id"])
                elif song:
                    self.remove_hold_like(song["title"].strip())
            if not song:
                return "⚠️ Không tìm thấy bài này nữa (sheet đã thay đổi)."
            if undo:
                self.edit(chat, msg, f"🗑️ Đã hoàn tác thêm bài:\n🎵 <b>{esc(song['title'])}</b>")
            else:
                self.edit_inline(chat, msg, added_text(song) + "\n\n✅ Đã dọn dẹp khỏi OnHold!",
                                 [[{"text": "🗑️ Xóa (Hoàn tác)", "callback_data": "undo_" + ref_of(song)}]])
            return None

        if data.startswith("search_"):
            parts = data.split("_")
            page = int_or(parts[1] if len(parts) > 1 else "", 0)
            q = store.get_search("_".join(parts[2:]))
            if q:
                self.search(chat, q, page, msg)
            else:
                self.edit(chat, msg, "⌛ Kết quả tìm kiếm đã hết hạn. Gửi /search để tìm lại.")
            return None

        if data == "stats_menu":
            self.edit_inline(chat, msg, self.stats_header(), stats_menu())
            return None
        if data.startswith("remind_"):
            hour = None if data == "remind_off" else int_or(data[7:], -1)
            if hour is not None and not 0 <= hour <= 23:
                return "⚠️ Nút này đã cũ, hãy mở lại menu."
            self.set_reminder(hour)
            self.edit(chat, msg, reminder_text(hour))
            return None
        if data == "stats_genre":
            self.edit_inline(chat, msg, self.genre_board(), [[BACK_TO_STATS]])
            return None
        if data == "stats_artist":
            self.edit_inline(chat, msg, self.artist_board(None), [[BACK_TO_STATS]])
            return None
        if data == "stats_artist_genre":
            buttons = rows_of_three([{"text": g, "callback_data": "statg_" + g} for g in GENRES])
            buttons.append([BACK_TO_STATS])
            self.edit_inline(chat, msg, "Chọn Genre để xem Artist Leaderboard:", buttons)
            return None
        if data.startswith("statg_"):
            self.edit_inline(chat, msg, self.artist_board(data[6:]),
                             [[{"text": "↩️ Quay lại", "callback_data": "stats_artist_genre"}]])
            return None

        # OnHold: holdp_<page> turns pages; hadd_/hdel_/hdelok_<page>_<ref> act on one entry.
        if data == "stats_onhold" or data.startswith("holdp_"):
            text, keyboard = self.onhold_view(0 if data == "stats_onhold" else int_or(split_first(data)[1], 0))
            self.edit_inline(chat, msg, text, keyboard)
            return None
        if data.startswith(("hadd_", "hdel_", "hdelok_")):
            action, rest = split_first(data)
            page_text, ref = split_first(rest)
            page = int_or(page_text, 0)

            def reload(toast):
                text, keyboard = self.onhold_view(page)
                self.edit_inline(chat, msg, text, keyboard)
                return toast

            stale = "⚠️ Danh sách OnHold đã thay đổi, đã tải lại."
            with store.lock:
                hold = self.by_ref(store.hold, ref)
                if hold and action == "hdelok":
                    store.delete("holds", hold["id"])
            if not hold:
                return reload(stale)
            if action == "hdelok":
                return reload(truncate("🗑️ Đã xoá khỏi OnHold: " + hold["title"].strip(), 190))
            if action == "hdel":
                text, keyboard = self.onhold_view(page, ref)
                self.edit_inline(chat, msg, text, keyboard)
                return None
            # hadd hands the held song to the add flow; once added, its "Xóa khỏi OnHold" clears the hold.
            title, artists = hold["title"].strip(), (hold["artists"] or "").strip()
            if artists and hold["genre"] in GENRES:  # nothing left to ask
                self.try_add(chat, user, title, artists, hold["genre"])
            elif artists:
                store.set_state(user, {"step": "await_genre", "title": title, "artists": artists})
                self.genre_buttons(chat, title, artists)
            else:
                store.set_state(user, {"step": "await_artist", "title": title})
                self.send(chat, f"Nhập Artist(s) cho:\n🎵 <b>{esc(title)}</b>")
            return None

        return "⚠️ Nút này đã cũ, hãy mở lại menu."

    def set_reminder(self, hour):
        """Sets the hour of the reminder (None turns it off). An hour already past today starts
        tomorrow: picked at 10:30pm, a 9pm reminder doesn't go at once."""
        self.store.set_meta("remind_hour", "" if hour is None else hour)
        if hour is not None:
            now = self.now()
            if now.hour >= hour:
                self.store.set_meta("remind_day", max(cover_day(now.date()) + 1, int_or(self.store.meta("remind_day"), 0)))

    @staticmethod
    def by_ref(find, ref):
        sid, digest = split_first(str(ref))
        record = find(int_or(sid, -1))
        return record if record and short_hash(record["title"].strip(), 8) == digest else None

    # -- songs and holds --

    def try_add(self, chat, user, title, artists, genre, force=False, video=None):
        typed = artists
        songs = self.store.songs()
        artists = canonical_artists(artists, songs)
        dup = None if force else (video and song_with_video(self.store, video["video"])) or find_duplicate(title, artists, songs)
        if dup:
            self.store.set_state(user, {"step": "confirm_dup", "title": title, "artists": artists, "genre": genre, "video": video})
            self.send_inline(chat, f"⚠️ Bài này có vẻ đã tồn tại:\n🎵 <b>{esc(dup['title'])}</b>\n👤 {esc(dup['artists'])}\n"
                                   f"📅 Day {esc(dup['day'])} | {esc(dup['genre'])}\n\nVẫn thêm <b>{esc(title)}</b> ({genre})?",
                             [[{"text": "✅ Vẫn thêm", "callback_data": "force_add"}, {"text": "❌ Huỷ", "callback_data": "cancel_add"}]])
            return
        song = self.store.add_song(title, artists, genre, video=video)
        held = any(similarity(title, h["title"].strip()) >= ONHOLD_TITLE_MATCH_MIN for h in self.store.holds())
        self.store.clear_state(user)
        buttons = [[{"text": "🗑️ Xóa (Hoàn tác)", "callback_data": "undo_" + ref_of(song)}]]
        if held:
            buttons[0].append({"text": "🔖 Xóa khỏi OnHold", "callback_data": "unhold_" + ref_of(song)})
        renamed = f"\n<i>(Artist theo cách viết đã có; bạn nhập: {esc(typed)})</i>" if ", ".join(split_artists(typed)) != artists else ""
        self.send_inline(chat, added_text(song) + video_line(video) + renamed
                         + ("\n\n<i>⚠️ Bài này đang nằm trong OnHold!</i>" if held else ""), buttons)

    def hold_input(self, chat, user, text):
        lines = [line.strip() for line in text.split("\n") if line.strip()]
        title = lines[0] if lines else ""
        if not title:
            self.send(chat, "⚠️ Lỗi. Gửi tên bài để đưa vào OnHold.")
            return
        artists, note = lines[1] if len(lines) > 1 else "", lines[2] if len(lines) > 2 else ""
        refusal = too_long(title=title, artists=artists, note=note)
        if refusal:
            self.send(chat, refusal)
            return
        self.hold_song(chat, user, title, artists, note)

    def hold_song(self, chat, user, title, artists, note, force=False):
        conflict = None if force else find_hold_conflict(title, artists, self.store.songs(), self.store.holds())
        if conflict:
            self.store.set_state(user, {"step": "confirm_hold", "title": title, "artists": artists, "note": note})
            where = ("🔖 Bài này đã có trong OnHold:" if conflict["isHold"]
                     else f"✅ Bài này đã có trong Songs (Day {esc(conflict['day'])} | {esc(conflict['genre'])}):")
            self.send_inline(chat, f"⚠️ {where}\n🎵 <b>{esc(conflict['title'])}</b>"
                                   + (f"\n👤 {esc(conflict['artists'])}" if conflict["artists"] else "")
                                   + f"\n\nVẫn hold <b>{esc(title)}</b>?",
                             [[{"text": "✅ Vẫn hold", "callback_data": "force_hold"}, {"text": "❌ Huỷ", "callback_data": "cancel_add"}]])
            return
        self.store.add_hold(title, artists, note)
        self.send(chat, f"🔖 Đã thêm vào OnHold:\n🎵 <b>{esc(title)}</b>" + (f"\n👤 {esc(artists)}" if artists else "")
                        + (f"\n📝 {esc(note)}" if note else ""))

    def remove_hold_like(self, title):
        """Only the closest match, and exact copies of it: one tap can't sweep up every hold that
        looks a bit like the song."""
        holds = self.store.holds()
        if not holds:
            return
        scores = [similarity(title, h["title"].strip()) for h in holds]
        best = max(scores)
        if best < ONHOLD_TITLE_MATCH_MIN:
            return
        for h, s in zip(holds, scores):
            if s == best:
                self.store.delete("holds", h["id"])

    # -- search --

    def search(self, chat, query, page, edit_msg=None):
        """Five results a page, each hold's note cut to 100 as the OnHold list has it, and the search
        said back cut to 100 too: whole, five notes of 1,000 passed Telegram's 4,096 characters, and
        the chat heard nothing."""
        results = search_songs(query, self.store.songs(), self.store.holds())
        asked = esc(truncate(query, 100))
        if not results:
            text = f'🔍 Không tìm thấy bài nào khớp với "{asked}".'
            if edit_msg:
                self.edit(chat, edit_msg, text)
            else:
                self.send(chat, text)
            return
        pages = math.ceil(len(results) / SEARCH_PER_PAGE)
        page = max(0, min(page, pages - 1))
        msg = f"🔍 Kết quả: <b>{asked}</b> (Trang {page + 1}/{pages})\n─────────────────\n"
        for i, r in enumerate(results[page * SEARCH_PER_PAGE:(page + 1) * SEARCH_PER_PAGE]):
            n = page * SEARCH_PER_PAGE + i + 1
            if r["isHold"]:
                msg += (f"{n}. 🔖 <b>[ON HOLD] {esc(r['title'])}</b>" + (f"\n   👤 {esc(r['artists'])}" if r["artists"] else "")
                        + (f"\n   📝 {esc(truncate(r['note'], 100))}" if r["note"] else "") + f"\n   🎯 Khớp {js_round(r['score'] * 100)}%\n\n")
            else:
                msg += (f"{n}. <b>{esc(r['title'])}</b>\n   👤 {esc(r['artists'])}\n   📅 Day {r['day']} | {r['genre']}"
                        + ("" if r["score"] is None else f" | {js_round(r['score'] * 100)}%") + "\n\n")
        # Telegram caps callback_data at 64 bytes, which a long Vietnamese query passes, so buttons
        # carry a hash and the query waits here. Each page turn puts it back, for 6 more hours.
        key = ""
        if pages > 1:
            key = short_hash(query, 12)
            self.store.put_search(key, query)
        nav = []
        if page > 0:
            nav.append({"text": "◀ Trước", "callback_data": f"search_{page - 1}_{key}"})
        if page < pages - 1:
            nav.append({"text": "Sau ▶", "callback_data": f"search_{page + 1}_{key}"})
        if edit_msg:
            self.edit_inline(chat, edit_msg, msg, [nav] if nav else [])
        else:
            self.send_inline(chat, msg, [nav] if nav else [])

    # -- stats --

    def stats_header(self):
        rows = [s for s in self.store.songs() if s["title"].strip() and s["genre"].strip().upper() in GENRES]
        holds = sum(1 for h in self.store.holds() if h["title"].strip())
        latest = None
        for s in rows:
            if s["day"] > 0 and (latest is None or s["day"] >= latest["day"]):
                latest = s
        msg = f"📊 <b>Thống kê</b>\n🎵 {len(rows)} bài · 🔖 {holds} OnHold"
        if latest:
            msg += f"\n🆕 Day {latest['day']}: <b>{esc(latest['title'].strip())}</b> — {esc(latest['artists'].strip())}"
        return msg + "\n\nChọn loại thống kê:"

    def genre_board(self):
        count = {}
        for s in self.store.songs():
            g = s["genre"].strip().upper()
            if g in GENRES:
                count[g] = count.get(g, 0) + 1
        ranked = sorted(count, key=lambda g: -count[g])
        total = sum(count.values())
        if not ranked:
            return "🎵 <b>Genre Leaderboard</b>\n(Không có dữ liệu)"
        # <pre> is Telegram's monospace; without it the padding can't line the columns up.
        msg = "🎵 <b>Genre Leaderboard</b>\n<pre>"
        for i, g in enumerate(ranked):
            pct = js_round(count[g] / total * 100) if total else 0
            msg += f"{i + 1}. {g:<8} {count[g]:>3} bài {pct:>3}% {'█' * js_round(pct / 5) or '▏'}\n"
        return msg + f"</pre>Tổng: {total} bài"

    def artist_board(self, genre):
        count = {}
        for s in self.store.songs():
            g = s["genre"].strip().upper()
            if g not in GENRES or (genre and g != genre):
                continue
            for a in split_artists(s["artists"]):
                count[a] = count.get(a, 0) + 1
        ranked = sorted(count, key=lambda a: (-count[a], collation(a)))
        top = ranked[:15]
        msg = (f"🎵 Artist Leaderboard — {genre}" if genre else "🎵 Artist Leaderboard") + "\n─────────────────\n"
        if not top:
            return msg + "(Không có dữ liệu)"
        for i, a in enumerate(top):
            msg += f"{i + 1}. {esc(a)}\n    {'█' * js_round(count[a] / count[top[0]] * 8) or '▏'} {count[a]} bài\n"
        return msg + (f"... và {len(ranked) - 15} artist khác" if len(ranked) > 15 else "")

    def onhold_view(self, page, confirm_ref=None):
        """Paged so it never passes Telegram's 4,096 characters. confirm_ref swaps that entry's
        buttons for a delete confirmation."""
        items = [h for h in self.store.holds() if h["title"].strip()]
        if not items:
            return "🔖 OnHold List\n─────────────────\n(Chưa có bài nào)", [[BACK_TO_STATS]]
        pages = math.ceil(len(items) / ONHOLD_PER_PAGE)
        page = min(max(page or 0, 0), pages - 1)
        text = f"🔖 OnHold List ({len(items)} bài) — Trang {page + 1}/{pages}\n─────────────────\n"
        keyboard = []
        for i, h in enumerate(items[page * ONHOLD_PER_PAGE:(page + 1) * ONHOLD_PER_PAGE]):
            n, ref = page * ONHOLD_PER_PAGE + i + 1, ref_of(h)
            artists, note = (h["artists"] or "").strip(), (h["note"] or "").strip()
            artists = " | ".join(filter(None, (artists, h["genre"])))
            text += (f"{n}. <b>{esc(h['title'].strip())}</b>" + (f"\n    👤 {esc(artists)}" if artists else "")
                     + (f"\n    📝 {esc(truncate(note, 100))}" if note else "") + "\n")
            keyboard.append(
                [{"text": f"✅ Xoá #{n}", "callback_data": f"hdelok_{page}_{ref}"}, {"text": "✖️ Không", "callback_data": f"holdp_{page}"}]
                if ref == confirm_ref else
                [{"text": f"➕ Thêm #{n}", "callback_data": f"hadd_{page}_{ref}"}, {"text": f"🗑️ Xoá #{n}", "callback_data": f"hdel_{page}_{ref}"}])
        if confirm_ref:
            text += "\n⚠️ Xoá khỏi OnHold? Bấm ✅ để xác nhận."
        nav = []
        if page > 0:
            nav.append({"text": "◀ Trước", "callback_data": f"holdp_{page - 1}"})
        if page < pages - 1:
            nav.append({"text": "Sau ▶", "callback_data": f"holdp_{page + 1}"})
        if nav:
            keyboard.append(nav)
        keyboard.append([BACK_TO_STATS])
        return text, keyboard


def collation(s):
    """Close enough to JavaScript's localeCompare for ordering names: accents and case set aside first."""
    return (normalize_title(s), s.casefold())


def rows_of_three(buttons):
    return [buttons[i:i + 3] for i in range(0, len(buttons), 3)]


def too_long(title="", artists="", note=""):
    """The bot's answer to a line longer than the page lets a record have, or None. Kept, it was a
    song the page's Fix couldn't save, and the reply naming it could pass Telegram's 4,096
    characters and be refused, so the chat heard nothing."""
    for value, label, most in ((title, "Tên bài", MAX_TITLE), (artists, "Artist", MAX_ARTISTS), (note, "Ghi chú", MAX_NOTE)):
        if len(value) > most:
            return f"⚠️ {label} dài hơn {most} ký tự."
    return None


def stats_menu():
    return [
        [{"text": "Genre Leaderboard", "callback_data": "stats_genre"}],
        [{"text": "Artist Leaderboard", "callback_data": "stats_artist"}],
        [{"text": "Artist theo Genre", "callback_data": "stats_artist_genre"}],
        [{"text": "OnHold List", "callback_data": "stats_onhold"}],
        [{"text": "❌ Đóng", "callback_data": "close_msg"}],
    ]


def video_line(video):
    """The line naming a song's video, under its title and artist, or "" for none."""
    if not video:
        return ""
    return f"\n▶ {esc(video.get('name') or video['video'])}"


def song_with_video(store, video):
    """The song that already has [video], as find_duplicate gives one, or None."""
    for sid, row in store.youtube().items():
        song = store.song(sid) if row["video"] == video else None
        if song:
            return {"title": song["title"].strip(), "artists": song["artists"].strip(), "day": song["day"],
                    "genre": song["genre"].upper()}
    return None


def remind_hour(store):
    """The hour (0-23, the owner's clock) of the reminder that tomorrow has no song, or None when it's off."""
    hour = int_or(store.meta("remind_hour", ""), -1)
    return hour if 0 <= hour <= 23 else None


def reminder_text(hour):
    return "⏰ Nhắc bài: tắt" if hour is None else f"⏰ Nhắc bài: {hour:02d}:00"


def reminder_buttons(hour):
    hours = [{"text": f"{'• ' if h == hour else ''}{h:02d}", "callback_data": f"remind_{h}"} for h in range(24)]
    return [hours[i:i + 6] for i in range(0, 24, 6)] + [[{"text": "Tắt", "callback_data": "remind_off"}]]


def added_text(song):
    return (f"✅ Đã thêm bài mới:\n🎵 <b>{esc(song['title'])}</b>\n👤 {esc(song['artists'])}\n"
            f"📅 Day {esc(song['day'])} | {esc(song['genre'])}")


def canonical_artists(artists, songs):
    """The spelling already in the list ("Vstra" -> "VSTRA"), so a leaderboard doesn't split one artist
    in two. Only case, accents, punctuation and spaces are set aside: "Hà Anh Tuấn" and "Hồ Anh Tuấn"
    stay two people."""
    def key(a):
        return re.sub(r"\s", "", normalize_title(a))

    spellings = {}
    for s in songs:
        for a in split_artists(s["artists"]):
            k = key(a)
            if k:
                spellings.setdefault(k, {})
                spellings[k][a] = spellings[k].get(a, 0) + 1
    out = []
    for a in split_artists(artists):
        known = spellings.get(key(a))
        out.append(max(known, key=lambda x: known[x]) if known else a)
    return ", ".join(out)


def find_duplicate(title, artists, songs):
    """Every row is held to both thresholds before ranking, so a near miss with a higher combined
    score can't hide a real match."""
    best = None
    for s in songs:
        t = similarity(title, s["title"].strip())
        if t < DUP_TITLE_MIN:
            continue
        a = best_artist_similarity(artists, s["artists"].strip())
        if a < DUP_ARTIST_MIN:
            continue
        combined = t * 0.72 + a * 0.28
        if best is None or combined > best["combined"]:
            best = {"title": s["title"].strip(), "artists": s["artists"].strip(), "day": s["day"],
                    "genre": s["genre"].upper(), "combined": combined}
    return best


def find_hold_conflict(title, artists, songs, holds):
    """The same song already in Songs or held. A hold may leave out the artist, so a missing one on
    either side needs only the title to match."""
    def same(t, a):
        return similarity(title, t) >= DUP_TITLE_MIN and (not artists or not a or best_artist_similarity(artists, a) >= DUP_ARTIST_MIN)

    for s in songs:
        if same(s["title"].strip(), s["artists"].strip()):
            return {"title": s["title"].strip(), "artists": s["artists"].strip(), "day": s["day"],
                    "genre": s["genre"].strip().upper(), "isHold": False}
    for h in holds:
        if same(h["title"].strip(), (h["artists"] or "").strip()):
            return {"title": h["title"].strip(), "artists": (h["artists"] or "").strip(), "isHold": True}
    return None


def search_songs(query, songs, holds):
    """ "day 26" and a genre's name list songs, newest first; anything else is a fuzzy match over
    Songs and OnHold. A score of None hides the % in the results."""
    day = re.fullmatch(r"day\s*([0-9]+)", query.strip(), flags=re.I)
    genre = parse_genre(query)
    found = []
    for s in songs:
        title, artists, genre_of = s["title"].strip(), s["artists"].strip(), s["genre"].strip().upper()
        if not title or not artists or genre_of not in GENRES:
            continue
        if day or genre:
            if (s["day"] == int(day.group(1))) if day else genre_of == genre:
                found.append({"title": title, "artists": artists, "day": s["day"], "genre": genre_of, "score": None, "isHold": False})
            continue
        score = search_score(query, title, artists)
        if score:
            found.append({"title": title, "artists": artists, "day": s["day"], "genre": genre_of, "score": score, "isHold": False})
    if day or genre:
        return sorted(found, key=lambda r: -r["day"])
    for h in holds:
        title = h["title"].strip()
        if not title:
            continue
        score = search_score(query, title, (h["artists"] or "").strip())
        if score:
            found.append({"title": title, "artists": (h["artists"] or "").strip(), "note": (h["note"] or "").strip(),
                          "score": score, "isHold": True})
    return sorted(found, key=lambda r: (-r["score"], r["isHold"], collation(r["title"])))


# ---- polling ---------------------------------------------------------------------------------------

class Poller:
    """Asks Telegram for messages, one at a time, and keeps going whatever happens. The offset is
    saved before an update is handled: one that crashes the bot is skipped next time rather than
    added twice, as the script's webhook, which always answered OK, also did."""

    def __init__(self, store, bot, name="bot", offset_key="offset", switch="webhook-off"):
        self.store = store
        self.bot = bot
        self.name = name  # in the log
        self.offset_key = offset_key  # each bot keeps its own place in its own updates
        self.switch = switch  # the xrnins.py command that moves its messages here
        self.status = {"state": "starting", "since": now_ms(), "lastPoll": None, "error": ""}
        self.clock = time.monotonic
        self.trouble = None  # while polls don't get through: {"since", "tries", "said"}
        # A chat it can't answer is said once it starts, not first after a poll that worked.
        problem = bot.chat.problem()
        if problem:
            self.note(*problem)

    def note(self, state, error="", back=""):
        if self.status["state"] != state or self.status["error"] != error:
            self.status = {**self.status, "state": state, "since": now_ms(), "error": error}
            log(": ".join(part for part in (self.name, state, error, back) if part))

    def unanswered(self, state, error):
        """A poll that didn't get through, or that Telegram was too busy for. About once an hour each
        bot's connection is reset as it opens, and the next try works; so it is tried again at once,
        and said, in the log and the status, only once it has lasted TROUBLE_S. Returns how long to
        wait before the next try."""
        now = self.clock()
        if self.trouble is None:
            self.trouble = {"since": now, "tries": 0, "said": False}
        t = self.trouble
        if not t["said"] and now - t["since"] >= TROUBLE_S:
            t["said"] = True
            self.note(state, error)
        t["tries"] += 1
        return POLL_AGAIN_S[min(t["tries"], len(POLL_AGAIN_S)) - 1]

    def answered(self):
        """Telegram answered: the trouble is over. "back after 12 min" if it had been said, else ""."""
        t, self.trouble = self.trouble, None
        return f"back after {round((self.clock() - t['since']) / 60)} min" if t and t["said"] else ""

    def once(self):
        """One getUpdates; returns how long to wait before the next."""
        offset = int_or(self.store.meta(self.offset_key), 0)
        # After one that failed, Telegram answers at once instead of holding it: that it's back is
        # known then, not when a whole poll has gone by.
        hold = 0 if self.trouble else POLL_S
        r = self.bot.tg.call("getUpdates", {"offset": offset, "timeout": hold,
                                            "allowed_updates": ["message", "callback_query"]}, timeout=hold + 15)
        if r is None:
            return self.unanswered("unreachable", f"Telegram didn't answer ({self.bot.tg.lost})")
        code, said = r.get("error_code"), r.get("description", "")
        if not r.get("ok") and isinstance(code, int) and (code == 429 or code >= 500):
            wait = int_or((r.get("parameters") or {}).get("retry_after"), 0)
            return max(wait, self.unanswered("refused", f"{code}: {said}"))
        back = self.answered()
        if not r.get("ok"):
            # Telegram answers 409 both while a webhook is set and while another process polls with
            # the same token (a copy left running under PID 1 after its supervisor died); only its
            # description tells them apart, and webhook-off does nothing for the second.
            if code == 409 and "webhook" in said.lower():
                self.note("webhook", "Telegram still sends this bot's messages elsewhere (the Apps Script). "
                                     f"Run `xrnins.py {self.switch}` to move them here.")
                return 30
            if code == 409:
                self.note("twice", f"another copy of the bot is taking its messages; stop the old process ({said})")
                return 30
            self.note("refused", f"{code}: {said}")
            return 300 if code in (401, 404) else 30
        self.status["lastPoll"] = now_ms()
        for update in r.get("result") or []:
            uid = update.get("update_id")
            if isinstance(uid, int) and uid >= offset:
                self.store.set_meta(self.offset_key, uid + 1)
                self.bot.handle(update)
        # After the updates, which may have come from another chat.
        self.note(*self.bot.chat.state(), back=back)
        return 0

    def run(self):
        while True:
            try:
                wait = self.once()
            except Exception as e:  # noqa: BLE001 - the loop must outlive anything one poll does
                self.note("error", f"{type(e).__name__}: {e}")
                wait = 15
            if wait:
                time.sleep(wait)


# ---- the reminder ------------------------------------------------------------------------------------

class Reminder:
    """Once a day, at the hour /remind picked on the owner's clock, the song bot says so if no song has
    tomorrow's day number yet: a daily list lives on not missing a day. The day numbers are the
    covers' (Day 308 is 2 Dec). A server that was off at the hour says it when it's back, that day."""

    def __init__(self, store, bot, zone=None):
        self.store = store
        self.bot = bot
        self.zone = zone or load_zone(COVER_ZONE)

    def tick(self, now=None):
        """Says it if it's time; returns how long to wait before looking again."""
        hour = remind_hour(self.store)
        if hour is None:
            return 60
        if self.zone is None or self.bot.chat.problem():
            return 3600  # the poller and the cover bot already say why
        now = now or datetime.datetime.now(self.zone)
        tomorrow = cover_day(now.date()) + 1
        if now.hour < hour or int_or(self.store.meta("remind_day"), 0) >= tomorrow:
            return 60
        if not any(s["day"] == tomorrow and s["title"].strip() for s in self.store.songs()):
            r = self.bot.tg.call("sendMessage", {"chat_id": self.bot.chat.id, "text": f"⏰ Day {tomorrow} chưa có bài."})
            code = (r or {}).get("error_code")
            if r is None or code == 429 or (isinstance(code, int) and code >= 500):
                return 300
        self.store.set_meta("remind_day", tomorrow)
        return 60

    def run(self):
        while True:
            try:
                wait = self.tick()
            except Exception as e:  # noqa: BLE001 - like the bots, the loop outlives anything one tick does
                log(f"reminder: {type(e).__name__}: {e}")
                wait = 300
            time.sleep(wait)


# ---- the daily cover -------------------------------------------------------------------------------

def load_zone(name):
    """The time zone, or None when Python has no data for it: Termux's has none without the tzdata
    package, which deploy.sh installs."""
    try:
        from zoneinfo import ZoneInfo
        return ZoneInfo(name)
    except (ImportError, KeyError, ValueError, OSError):  # ZoneInfoNotFoundError is a KeyError
        return None


def cover_day(date):
    """The cover's number for a day: 263 on 18 Oct 2026, one more for each day since."""
    return COVER_EPOCH_DAY + (date - COVER_EPOCH).days


def cover_due(now):
    """The last day whose 2am cover should have gone by [now] (Sydney's clock), a quarter of an hour late."""
    return cover_day((now - datetime.timedelta(hours=COVER_AT[0], minutes=COVER_AT[1], seconds=COVER_LATE_S)).date())


def covers_off(folder, store, now=None):
    """What /api/status says of the covers when no Daily Story Bot is set up: None when there are no
    covers to send either (a server that never had the bot), else that they're due and nothing sends them."""
    zone = load_zone(COVER_ZONE)
    days = cover_days(folder) if folder else []
    if zone is None or not days:
        return None
    due = cover_due(now or datetime.datetime.now(zone))
    if days[-1] < due:
        return None
    return {"bot": {"state": "off", "error": 'no "covers" bot in bot.json'},
            "send": {"state": "off", "sent": int_or(store.meta("cover_day"), 0), "due": due, "last": days[-1]}}


def cover_file(day):
    return f"Day_{day}.png"


class Covers:
    """coverbot.gs, the Daily Story Bot: at 2am Sydney time it sends that day's cover to its one
    chat, and /sendnow sends it at once. The covers are covers/Day_<n>.png beside the songs, where
    the script searched a Drive folder. It's a bot of its own, with its own token, and only knows
    /start and /sendnow. Unlike the script it keeps a cover once sent (a year of them is 38 MB),
    and it notes the day it last sent, so a restart never sends one twice and a server that was off
    at 2am sends that day's when it's back."""

    def __init__(self, store, tg, allowed_chat, folder, zone=None):
        self.store = store
        self.tg = tg
        self.chat = Chat(allowed_chat, 'under "covers" in bot.json', "covers bot")
        self.folder = folder
        self.zone = zone or load_zone(COVER_ZONE)
        self.lock = threading.Lock()  # the 2am send and /sendnow, never both at once
        self.status = {"state": "starting", "since": now_ms(), "sent": int_or(store.meta("cover_day"), 0), "error": "",
                       "left": None}  # days of covers after the last one sent
        self.retry_after = 0  # seconds Telegram asked for before the next try (a 429's retry_after)
        self.failed = (None, 0)  # (day, tries) of the cover that hasn't gone yet

    def note(self, state, error=""):
        if self.status["state"] != state or self.status["error"] != error:
            self.status = {**self.status, "state": state, "since": now_ms(), "error": error}
            log(f"covers: {state}{': ' + error if error else ''}")

    def now(self):
        return datetime.datetime.now(self.zone)

    def send(self, text):
        self.tg.call("sendMessage", {"chat_id": self.chat.id, "text": text, "parse_mode": "HTML"})

    def send_cover(self, day, asked=False):
        """Day <day>'s cover to the chat. True once it's settled: sent, or no such cover or a
        refusal, both said in the chat as the script did. False when Telegram couldn't be reached
        or said to try later (a 429, or a 5xx: both came at 2am on 26 Nov 2026, and each settled
        the day as a refusal, so its cover never went), so the next try sends it. The chat hears of
        a try-later only when it [asked] (/sendnow)."""
        self.retry_after = 0
        name = cover_file(day)
        try:
            with open(os.path.join(self.folder, name), "rb") as f:
                content = f.read()
        except FileNotFoundError:
            # The script's warning showed its <b> tags as they were: it sent no parse_mode.
            self.send(f"⚠️ Không tìm thấy ảnh cho hôm nay: <b>{name}</b>\nBạn hãy chép thêm ảnh lên server nhé.")
            self.note("missing", f"no {name} in {self.folder}")
            return True
        r = self.tg.upload("sendPhoto", {"chat_id": self.chat.id, "caption": self.caption(day), "parse_mode": "HTML"},
                           "photo", name, content)
        if r is None:
            self.note("unreachable", "Telegram didn't answer")
            return False
        if not r.get("ok"):
            code, said = r.get("error_code"), r.get("description", "")
            later = code == 429 or (isinstance(code, int) and code >= 500)
            if asked or not later:
                self.send(f"❌ Lỗi khi gửi ảnh: {esc(said)}")
            self.note("refused", f"{code}: {said}")
            if later:
                self.retry_after = max(0, int_or((r.get("parameters") or {}).get("retry_after"), 0))
                return False
            return True
        self.note(*self.runway(day))
        return True

    def view(self, now=None):
        """Its status as /api/status gives it: with the day whose cover is due by now ("due", so a page
        can tell a cover that didn't go) and the last cover there is ("last")."""
        days = cover_days(self.folder)
        out = {**self.status, "last": days[-1] if days else None}
        if self.zone is not None:
            out["due"] = cover_due(now or self.now())
        return out

    def caption(self, day):
        """ "Day 308's cover · Title — Artist ▶": the cover and that day's song (the cover count and the
        song days are one count) in one message, with a link to the song's video when it has one that
        plays. Songs that would pass Telegram's 1,024 characters are left off."""
        tubes = self.store.youtube()
        said = f"Day {day}'s cover"
        for s in self.store.rows(f"SELECT {SONG_FIELDS} FROM songs WHERE day = ? ORDER BY id", (day,)):
            if not s["title"].strip():
                continue
            line = f"{esc(s['title'].strip())} — {esc(s['artists'].strip())}"
            tube = tubes.get(s["id"])
            if tube and tube["video"] and not tube["skip"] and not tube["note"]:
                line += f' <a href="https://www.youtube.com/watch?v={tube["video"]}">▶</a>'
            if len(said) + 3 + len(line) > COVER_CAPTION_MAX:
                break
            said += " · " + line
        return said

    def runway(self, day):
        """("ok",), or ("low", why) when the covers end within COVER_WARN_DAYS of Day <day>: the
        last one is Day 600 (20 Sep 2027), and nothing said so before the night one was missing.
        The log line is new each day, as the count goes down, and xrnhub's log page shows it."""
        last = max([d for d in cover_days(self.folder) if d >= day], default=day)
        self.status["left"] = last - day
        if last - day > COVER_WARN_DAYS:
            return ("ok",)
        ends = COVER_EPOCH + datetime.timedelta(days=last - COVER_EPOCH_DAY)
        return ("low", f"the covers end at Day {last} ({ends.day} {ends:%b %Y}), {last - day} days on")

    def settle(self, day, asked=False):
        """Sends Day <day>'s cover and notes it as done; False if it didn't go and is to be tried
        again."""
        with self.lock:
            if not self.send_cover(day, asked):
                return False
            self.store.set_meta("cover_day", day)
            self.status["sent"] = day
            return True

    def first_start(self, now=None):
        """The first time it runs, after 2am, the Apps Script has sent today's cover: it takes that
        as sent, and starts with tomorrow's. /sendnow still sends it."""
        if self.zone is None or self.store.meta("cover_day") is not None:
            return
        now = now or self.now()
        if (now.hour, now.minute) >= COVER_AT:
            day = cover_day(now.date())
            self.store.set_meta("cover_day", day)
            self.status["sent"] = day
            log(f"covers: first start, after 2am: Day {day}'s cover is taken as sent by the Apps Script")

    def tick(self, now=None):
        """Sends today's cover if it's past 2am in Sydney and it hasn't gone yet; returns how long
        to wait before looking again. The clock is read each minute, so the night the clocks go
        forward (no 2am) it goes at 3, and the night they go back (2am twice) it goes once."""
        if self.zone is None:
            self.note("nozone", f"Python has no time zone data for {COVER_ZONE}; pip install tzdata")
            return 3600
        # Sent to a chat that isn't one, Telegram's refusal settled the day and the cover never went.
        problem = self.chat.problem("sends no one a cover")
        if problem:
            self.note(*problem)
            return 3600
        now = now or self.now()
        day = cover_day(now.date())
        if (now.hour, now.minute) < COVER_AT or int_or(self.store.meta("cover_day"), 0) >= day:
            return 60
        if self.settle(day):
            self.failed = (None, 0)
            return 60
        tries = self.failed[1] + 1 if self.failed[0] == day else 1
        self.failed = (day, tries)
        return max(self.retry_after, min(COVER_RETRY_S << (tries - 1), COVER_RETRY_MAX_S))

    def run(self):
        while True:
            try:
                wait = self.tick()
            except Exception as e:  # noqa: BLE001 - like the poller, the loop outlives anything one send does
                self.note("error", f"{type(e).__name__}: {e}")
                wait = 300
            time.sleep(wait)

    def handle(self, update):
        msg = update.get("message") or {}
        if not msg.get("text"):
            return
        chat = str((msg.get("chat") or {}).get("id", ""))
        if not self.chat.lets_in(chat, update):
            return
        text = re.sub(r"^(/\w+)@\w+", r"\1", msg["text"].strip(), flags=re.ASCII)
        cmd = re.match(r"/(\w+)\b", text, flags=re.ASCII)
        command = cmd.group(1).lower() if cmd else None
        try:
            if command == "start":
                self.send("🌅 Daily Story Bot đã sẵn sàng!\nNhập lệnh /sendnow để bot lấy và gửi ảnh của ngày hôm nay ngay lập tức.")
            elif command == "sendnow":
                if self.zone is None:
                    self.send(f"⚠️ Server chưa có dữ liệu múi giờ {COVER_ZONE} (pip install tzdata).")
                    return
                self.send("⏳ Đang lấy ảnh, đợi chút nhé...")
                self.settle(cover_day(self.now().date()), asked=True)
        except Exception as err:  # noqa: BLE001 - as the song bot does: say so in the chat, keep going
            log(f"covers: update {update.get('update_id')}: {type(err).__name__}: {err}")
            self.tg.call("sendMessage", {"chat_id": chat, "text": f"❌ CRASH LOG:\n{type(err).__name__}: {err}"})


def covers_poller(store, covers):
    """The Daily Story Bot's own poller: its place in its own updates, and its own switch."""
    return Poller(store, covers, name="covers bot", offset_key="covers_offset", switch="webhook-off --covers")


def cover_days(folder):
    try:
        names = os.listdir(folder)
    except FileNotFoundError:
        return []
    return sorted(int(m.group(1)) for m in map(COVER_NAME.fullmatch, names) if m)


def covers_summary(folder, today):
    """How far the covers go from [today]'s, and what's missing on the way."""
    ahead = [d for d in cover_days(folder) if d >= today]
    if not ahead:
        return f"Covers: none from Day {today} (today) on, in {folder}"
    last = ahead[-1]
    runs_out = COVER_EPOCH + datetime.timedelta(days=last - COVER_EPOCH_DAY)
    said = f"Covers: Day {today} (today) to Day {last}, the last on {runs_out.day} {runs_out:%b %Y}"
    if ahead[0] != today:
        said += f"; today's ({cover_file(today)}) is missing"
    gaps = last - today + 1 - len(ahead) - (ahead[0] != today)
    if gaps:
        said += f"; {gaps} more missing before the last"
    return said


def add_covers(folder, source):
    """Copies each Day_<n>.png in [source] (a zip, as Drive downloads a folder, or a folder) into
    the covers folder, by its name alone, wherever the zip had it. Anything else is skipped: other
    names, macOS's ._ copies, files that aren't PNGs or are over Telegram's 10 MB."""
    os.makedirs(folder, mode=0o700, exist_ok=True)
    done = {"added": 0, "replaced": 0, "skipped": []}

    def keep(name, opener):
        base = name.replace("\\", "/").rsplit("/", 1)[-1]
        if not COVER_NAME.fullmatch(base):
            done["skipped"].append(name)
            return
        with opener() as f:
            content = f.read(COVER_MAX_BYTES + 1)
        if not content.startswith(PNG_SIGNATURE) or len(content) > COVER_MAX_BYTES:
            done["skipped"].append(name)
            return
        path = os.path.join(folder, base)
        done["replaced" if os.path.exists(path) else "added"] += 1
        tmp = f"{path}.{os.getpid()}.tmp"
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "wb") as f:
            f.write(content)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)

    if os.path.isdir(source):
        for name in sorted(os.listdir(source)):
            path = os.path.join(source, name)
            if os.path.isfile(path):
                keep(name, lambda p=path: open(p, "rb"))
    else:
        with zipfile.ZipFile(source) as z:
            for info in z.infolist():
                if not info.is_dir():
                    keep(info.filename, lambda i=info: z.open(i))
    return done


# ---- the YouTube playlist -----------------------------------------------------------------------------
#
# Every song as a video in one playlist on the owner's YouTube account, in day order, kept so as songs
# come, change and go. YouTube's Data API is the only way in, so it takes a Google Cloud project of
# the owner's with an OAuth client of the "TVs and Limited Input devices" kind: the server has no
# browser, and signs in with a code typed at google.com/device (`youtube-login`). The project gets
# 10,000 units a day, which a search spends 100 of and each playlist change 50: a new song a day costs
# 150, and the first fill of a few hundred goes in over a few days, newest songs first.

YT_SCOPE = "https://www.googleapis.com/auth/youtube"
YT_DEVICE_URL = "https://oauth2.googleapis.com/device/code"
YT_TOKEN_URL = "https://oauth2.googleapis.com/token"
YT_API = "https://www.googleapis.com/youtube/v3"
YT_COST = {"list": 1, "search": 100, "insert": 50, "update": 50, "delete": 50}
YT_BUDGET = 9000  # of the 10,000 units a day, leaving room for youtube-login and a slip in the count
YT_ZONE = "America/Los_Angeles"  # the quota starts again at midnight Pacific time
YT_CHECK_S = 6 * 3600  # with nothing to do, the playlist is read again this often, for changes made on YouTube
YT_RETRY_S = 900  # after YouTube couldn't be reached or failed
YT_BUSY_S = 300  # after YouTube stayed busy through every try of one call, doubling with each busy pass after
YT_BUSY_MAX_S = 3600  # to this at most
YT_BUSY_BUDGET = 1500  # of a day's units, the most spent on calls YouTube answers busy before each is tried only once
YT_REFUSED_IN_A_ROW = 3  # songs refused one after another, none going in between: the playlist's refusal, not theirs
# YouTube's reasons for refusing a change that are about the playlist or the sign-in, not the video: the
# pass ends on them, and no song is marked.
YT_PLAYLIST_REFUSALS = frozenset({
    "playlistNotFound", "playlistItemsNotAccessible", "playlistContainsMaximumNumberOfVideos", "playlistOperationUnsupported",
    "manualSortRequired", "invalidPlaylistItemPosition", "insufficientPermissions", "forbiddenPlaylist", "signin", "token"})
YT_TRIES = 3  # a call YouTube says to try again (409 "The operation was aborted", a 5xx on a read) gets this many
YT_PAUSE_S = 5  # before the second try, twice this before the third
YT_WRITE_GAP_S = 1.0  # at least this long between two changes to the playlist: changes close together get the 409
YT_RESULTS = 10  # a search's results to choose from; one search costs the same for 1 or 50
YT_ID = re.compile(r"[A-Za-z0-9_-]{11}")
YT_LIST_ID = re.compile(r"[A-Za-z0-9_-]{10,64}")
YT_DEFAULT_TITLE = "Song of the day"
# Words that make a video something other than the song itself, unless the song's own title has them.
YT_NOT_THE_SONG = ("cover", "karaoke", "beat", "remix", "nightcore", "sped up", "slowed", "reverb", "8d", "live",
                   "reaction", "lofi", "lo fi", "1 hour", "loop", "tutorial", "instrumental", "off vocal",
                   "parody", "mashup", "teaser", "trailer", "dance practice", "fanmade", "amv")
YT_FIELDS = ("video", "name", "channel", "query", "manual", "item", "skip", "note")


def fold_words(s):
    """Lower case, no accents, letters and numbers only, brackets kept: "Song (Cover)" stays a cover."""
    s = unicodedata.normalize("NFD", str(s or "").lower())
    s = "".join(c for c in s if not unicodedata.category(c).startswith("M")).replace("đ", "d")
    s = "".join(c if letter_number_or_space(c) else " " for c in s)
    return re.sub(r"\s+", " ", s).strip()


def song_query(song):
    """What's searched for a song: its title and artists, as they'd be typed into YouTube."""
    return f"{song['title']} {' '.join(split_artists(song['artists']))}".strip()


def video_score(song, rank, name, channel):
    """How likely a search result is the song itself: its title in the video's, its artist in the
    video's or the channel's name, an official channel, none of the words of a cover or a remix, and
    YouTube's own order to break ties."""
    want, got, chan = fold_words(song["title"]), fold_words(name), fold_words(channel)
    artists = [a for a in (fold_words(a) for a in split_artists(song["artists"])) if a]
    if contains_words(got, want):
        title = 1.0
    else:
        parts = [p for p in re.split(r"[-|/:()\[\]【】「」『』〈〉《》–—]", name) if p.strip()]
        title = max((similarity(p, song["title"]) for p in parts), default=0)
    artist = 1.0 if any(contains_words(got, a) or contains_words(chan, a) for a in artists) else 0.0
    official = chan.endswith(" topic") or "vevo" in chan or any(contains_words(chan, a) for a in artists)
    odd = sum(1 for w in YT_NOT_THE_SONG if contains_words(got, w) and not contains_words(want, w)
              and not (w == "instrumental" and song.get("genre") == "INST"))
    return 50 * title + 30 * artist + 10 * official - 40 * odd - 3 * rank


def video_id(text):
    """The video a link or an id names ("youtu.be/…", "watch?v=…", "/shorts/…", YouTube Music's),
    or None."""
    text = str(text or "").strip()
    if YT_ID.fullmatch(text):
        return text
    m = re.search(r"(?:[?&]v=|youtu\.be/|/shorts/|/embed/|/live/)([A-Za-z0-9_-]{11})(?![A-Za-z0-9_-])", text)
    return m.group(1) if m else None


YT_LINK = re.compile(r"(?:https?://)?(?:[A-Za-z0-9-]+\.)?(?:youtube\.com|youtu\.be|youtube-nocookie\.com)(?:/\S*)?", re.I)
YT_OEMBED = "https://www.youtube.com/oembed"
YT_READ_KEEP_S = 3600  # a video read for a link is remembered this long, for the song added from it
# What a video's name has around the song's title: bracketed or split off, they go.
YT_DECOR = ("official", "mv", "m v", "music video", "video", "audio", "lyric", "lyrics", "visualizer", "visualiser",
            "4k", "hd", "hq", "mp3", "vietsub", "engsub", "color coded", "remaster", "remastered")


def youtube_link(text):
    """The video a YouTube or YouTube Music link in [text] names; "" for a YouTube link that names
    none (a channel, a playlist); None when there's no YouTube link. A bare id isn't a link here: a
    title can be 11 letters."""
    m = YT_LINK.search(str(text or ""))
    if not m:
        return None
    return video_id(m.group(0)) or ""


def song_from_video(name, channel):
    """(title, artists) as a video's name and channel say them: "Artist - Title (Official MV)",
    "Artist「Title」", "TITLE | ARTIST | OFFICIAL MV", or a YouTube Music "Artist - Topic" channel with
    the title alone. A guess to be put right, which the bot and the page offer before adding."""
    name, channel = re.sub(r"\s+", " ", str(name or "")).strip(), re.sub(r"\s+", " ", str(channel or "")).strip()

    def decor(part):
        words = fold_words(part)
        return bool(words) and any(contains_words(words, w) for w in YT_DECOR)

    def clean(part):
        part = re.sub(r"[(\[【]([^()\[\]【】]*)[)\]】]", lambda m: " " if decor(m.group(1)) else m.group(0), part)
        part = re.sub(r"\s+(?:official\s+(?:music\s+video|mv|m/v|video|audio|lyric\s+video|visuali[sz]er)|mv|m/v)\s*$", "",
                      re.sub(r"\s+", " ", part), flags=re.I)
        return part.strip(" -–—|｜:\"'“”")

    topic = re.fullmatch(r"(.+?) - Topic", channel)
    singer = topic.group(1) if topic else re.sub(r"\s*(VEVO|Official( YouTube)?( Channel)?|- Topic)$", "", channel, flags=re.I).strip()
    if topic:
        return clean(name), singer
    quoted = re.match(r"(.*?)\s*[「『\"“](.+?)[」』\"”]", name)
    if quoted:
        return clean(quoted.group(2)), clean(quoted.group(1)) or singer
    parts = [clean(p) for p in re.split(r"\s+[-–—|｜]\s+|\s*[|｜]\s*", name)]
    parts = [p for p in parts if p and not decor(p)]
    if len(parts) >= 2:
        first, second = parts[0], parts[1]
        sung = fold_words(singer)
        if sung and contains_words(fold_words(second), sung) and not contains_words(fold_words(first), sung):
            return first, second  # "Title - Artist", as the channel's name tells
        return second, first
    return (parts[0] if parts else clean(name)), singer


def playlist_id(text):
    """The playlist a link or an id names, or None."""
    text = str(text or "").strip()
    m = re.search(r"[?&]list=([A-Za-z0-9_-]+)", text)
    found = m.group(1) if m else text
    return found if YT_LIST_ID.fullmatch(found) else None


def http_json(method, url, form=None, body=None, headers=None, timeout=30):
    """(status, answer) for a request to Google; status 0 when it couldn't be reached. The answer is
    {} when it wasn't a JSON object."""
    h = dict(headers or {})
    data = None
    if form is not None:
        data = urllib.parse.urlencode(form).encode()
        h["Content-Type"] = "application/x-www-form-urlencoded"
    elif body is not None:
        data = json.dumps(body, ensure_ascii=False).encode()
        h["Content-Type"] = "application/json"
    req = urllib.request.Request(url, data=data, headers=h, method=method)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            status, raw = r.status, r.read()
    except urllib.error.HTTPError as e:
        status = e.code
        try:
            raw = e.read()
        except (OSError, http.client.HTTPException):  # cut short: its code still says what it was
            raw = b""
    except (OSError, http.client.HTTPException) as e:  # HTTPException: an answer cut short, for one
        return 0, {"error": {"message": f"{type(e).__name__}: {e}"}}
    try:
        doc = json.loads(raw) if raw else {}
    except ValueError:
        doc = {}
    return status, doc if isinstance(doc, dict) else {}


class YouTubeError(Exception):
    """A call YouTube refused or never answered. [reason] is YouTube's (quotaExceeded,
    playlistNotFound, videoNotFound, …), or "signin" when the sign-in no longer works, or
    "unreachable"."""

    def __init__(self, status, reason, message=""):
        super().__init__(f"{status} {reason}{': ' + message if message else ''}")
        self.status, self.reason, self.message = status, reason, message

    @property
    def busy(self):
        """YouTube said to try again: a 409 (the playlist was being changed already, and this change
        was dropped, not made), or a server error or no answer. Only the 409 is safe to repeat for
        a change: after a 5xx the change may have been made."""
        return self.status == 409 or self.status == 0 or self.status >= 500

    @property
    def maybe_made(self):
        """Whether a change YouTube answered so may have been made all the same: a 5xx, or no answer."""
        return self.busy and self.status != 409

    @property
    def quota(self):
        return self.reason in ("quotaExceeded", "dailyLimitExceeded", "rateLimitExceeded", "userRateLimitExceeded")

    @property
    def refused(self):
        """Whether YouTube turned a change down for good, for a reason that may be the video's own (a
        4xx that isn't about the sign-in, the quota, a busy playlist or the playlist itself)."""
        return (400 <= self.status < 500 and self.status not in (401, 409, 429) and not self.quota
                and self.reason not in YT_PLAYLIST_REFUSALS)


class YouTubeApi:
    """YouTube's Data API as the owner: an access token from the refresh token youtube-login got,
    renewed when it runs out."""

    def __init__(self, client_id, client_secret, refresh_token, http=http_json):
        self.client_id, self.client_secret, self.refresh_token = client_id, client_secret, refresh_token
        self.http = http
        self.access, self.expires = None, 0.0

    def token(self):
        if self.access and time.monotonic() < self.expires - 60:
            return self.access
        status, doc = self.http("POST", YT_TOKEN_URL, form={
            "client_id": self.client_id, "client_secret": self.client_secret,
            "refresh_token": self.refresh_token, "grant_type": "refresh_token"})
        if status == 200 and isinstance(doc.get("access_token"), str):
            self.access = doc["access_token"]
            self.expires = time.monotonic() + int_or(str(doc.get("expires_in", "")), 3600)
            return self.access
        said = str(doc.get("error_description") or doc.get("error") or "")
        if doc.get("error") in ("invalid_grant", "invalid_client", "unauthorized_client", "deleted_client"):
            raise YouTubeError(status, "signin", said)
        raise YouTubeError(status, "unreachable" if not status else "token", said or "no answer")

    def request(self, method, path, params=None, body=None):
        for attempt in (1, 2):
            status, doc = self.http(method, f"{YT_API}/{path}?{urllib.parse.urlencode(params or {})}", body=body,
                                    headers={"Authorization": f"Bearer {self.token()}"})
            if status == 401 and attempt == 1:
                self.access = None  # taken back early; one new token, once
                continue
            break
        if 200 <= status < 300:
            return doc
        err = doc.get("error") if isinstance(doc.get("error"), dict) else {}
        found = err.get("errors") if isinstance(err.get("errors"), list) else []
        reason = (found[0].get("reason") if found and isinstance(found[0], dict) else None) or err.get("status") or "error"
        raise YouTubeError(status, "unreachable" if not status else str(reason), str(err.get("message") or ""))


class OutOfQuota(Exception):
    pass


class Playlist:
    """Keeps the playlist as the songs are: each song's video found by a search (or set on the page),
    put in at its day's place, moved when its day changes and taken out when the song goes. It works
    newest song first, so a new song is in the day it's added even while older ones are still going
    in, and stops for the day when the day's units are spent.

    The songs are what the playlist follows, with three exceptions. A video taken out of the playlist
    on YouTube stays out (the page shows the song left out, and can put it back). A video already in
    the playlist when it's first used is taken as its song's rather than added twice. And anything
    else put in the playlist by hand is left where it is."""

    def __init__(self, store, api, playlist, budget=YT_BUDGET, zone=None):
        self.store = store
        self.api = api
        self.playlist = playlist
        self.budget = budget
        self.zone = zone or load_zone(YT_ZONE) or datetime.timezone(datetime.timedelta(hours=-8))
        self.items = None  # [{"id", "video"}] in the playlist's order, as last read and since changed
        self.unsure = set()  # items whose removal YouTube may have made, though it answered a 5xx or nothing
        self.refused = []  # [(song, video, note)] marked one after another with nothing going in between
        self.read_at = 0.0
        self.manual_sort = True  # False once YouTube says the playlist isn't in its own order
        self.pause = time.sleep
        self.last_write = 0.0  # time.monotonic() of the last change sent
        self.busy_passes = 0  # passes in a row that ended with YouTube busy
        self.status = {"state": "starting", "since": now_ms(), "error": "", "playlist": playlist, "inList": 0, "songs": 0}

    def note(self, state, error=""):
        if self.status["state"] != state or self.status["error"] != error:
            self.status = {**self.status, "state": state, "since": now_ms(), "error": error}
            log(f"youtube: {state}{': ' + error if error else ''}")

    # The units spent today, Pacific time, kept in meta so a restart doesn't start the count again: all
    # of them (yt_quota), and those YouTube answered busy (yt_busy).
    def today(self):
        return datetime.datetime.now(self.zone).date().isoformat()

    def used(self, key="yt_quota"):
        try:
            doc = json.loads(self.store.meta(key, "{}"))
        except ValueError:
            doc = {}
        return doc.get("used", 0) if isinstance(doc, dict) and doc.get("day") == self.today() else 0

    def add_used(self, key, units):
        with self.store.lock:  # the bot and the page read videos through it too, from their own threads
            self.store.set_meta(key, json.dumps({"day": self.today(), "used": self.used(key) + units}))

    def spend(self, kind):
        if self.used() + YT_COST[kind] > self.budget:
            raise OutOfQuota()
        self.add_used("yt_quota", YT_COST[kind])

    def busy_spent(self):
        """Whether today's share of units for busy answers is gone: then a call is tried once a pass."""
        return self.used("yt_busy") >= YT_BUSY_BUDGET

    def until_reset(self):
        now = datetime.datetime.now(self.zone)
        midnight = datetime.datetime.combine(now.date() + datetime.timedelta(days=1), datetime.time(), now.tzinfo)
        return max(60, int((midnight - now).total_seconds()) + 300)

    def call(self, kind, method, path, params=None, body=None):
        """YouTube's answer, with today's units counted. Changes are sent a second apart, and a call
        YouTube says to try again is tried again after a few seconds (a change only after a 409,
        which means it wasn't made), until the day's share for busy answers is spent."""
        for attempt in range(1, YT_TRIES + 1):
            self.spend(kind)
            if method != "GET":
                self.pause(max(0.0, self.last_write + YT_WRITE_GAP_S - time.monotonic()))
                self.last_write = time.monotonic()
            try:
                return self.api.request(method, path, params, body)
            except YouTubeError as e:
                if e.quota:
                    self.store.set_meta("yt_quota", json.dumps({"day": self.today(), "used": self.budget}))
                    raise OutOfQuota() from e
                if e.busy:
                    self.add_used("yt_busy", YT_COST[kind])
                again = e.busy and (method == "GET" or e.status == 409) and not self.busy_spent()
                if not again or attempt == YT_TRIES:
                    if method in ("POST", "PUT") and (e.maybe_made or e.reason == "invalidPlaylistItemPosition"):
                        # A video may have gone in or moved: the playlist is read again before the
                        # next change, and a video that went in is then found, not put in twice. (Or
                        # the playlist is shorter than last read: videos were taken out on YouTube.)
                        self.items = None
                    raise
                self.pause(YT_PAUSE_S * attempt)

    # ---- what YouTube has --------------------------------------------------------------------------

    def read(self):
        items, page, odd = [], None, set()
        while True:
            params = {"part": "contentDetails,status", "playlistId": self.playlist, "maxResults": 50}
            if page:
                params["pageToken"] = page
            doc = self.call("list", "GET", "playlistItems", params)
            for it in doc.get("items") or []:
                if isinstance(it, dict) and isinstance(it.get("id"), str):
                    details = it.get("contentDetails") if isinstance(it.get("contentDetails"), dict) else {}
                    items.append({"id": it["id"], "video": str(details.get("videoId") or "")})
                    # "Private video" or "Deleted video" in the playlist: not public or unlisted, no date.
                    privacy = (it.get("status") or {}).get("privacyStatus") if isinstance(it.get("status"), dict) else None
                    if privacy not in ("public", "unlisted") or not details.get("videoPublishedAt"):
                        odd.add(it["id"])
            page = doc.get("nextPageToken")
            if not page:
                break
        self.items = items
        self.read_at = time.monotonic()
        # A song whose video is no longer there was taken out on YouTube: it stays out. Unless the
        # keeper was taking it out itself, and YouTube answered with a 5xx or nothing but did it.
        there = {it["id"] for it in items}
        for sid, row in self.store.youtube().items():
            if row["item"] and row["item"] not in there and row["item"] in self.unsure:
                self.store.set_youtube(sid, item="")
            elif row["item"] and row["item"] not in there:
                self.store.set_youtube(sid, item="", skip=1)
                log(f"youtube: song {sid} was taken out of the playlist on YouTube; it stays out")
        self.unsure.clear()
        self.find_gone(odd)

    def find_gone(self, odd):
        """Songs whose videos were made private or deleted after they went in: marked as unavailable,
        so their ▶ goes, their items come out of the playlist, and they wait for a new video as one
        that couldn't go in does. YouTube is asked about the videos whose items look so ([odd]), and
        those it no longer shows are the gone ones (an owner's own private video it still shows)."""
        listed = {it["id"]: it["video"] for it in self.items}
        suspects = {sid: row for sid, row in self.store.youtube().items()
                    if row["item"] in odd and listed.get(row["item"]) == row["video"] and row["video"]
                    and not row["note"] and not row["skip"]}
        if not suspects:
            return
        videos, seen = sorted({row["video"] for row in suspects.values()}), set()
        for i in range(0, len(videos), 50):
            doc = self.call("list", "GET", "videos", {"part": "status", "id": ",".join(videos[i:i + 50])})
            seen |= {it.get("id") for it in doc.get("items") or [] if isinstance(it, dict)}
        for sid, row in suspects.items():
            if row["video"] in seen or self.moved_on(sid, row):
                continue
            self.store.set_youtube(sid, note="unavailable")
            log(f"youtube: song {sid}'s video was made private or deleted; it comes out of the playlist")

    def search(self, song, query):
        doc = self.call("search", "GET", "search", {"part": "snippet", "type": "video", "maxResults": YT_RESULTS, "q": query})
        best = None
        for rank, it in enumerate(doc.get("items") or []):
            vid = ((it or {}).get("id") or {}).get("videoId")
            sn = (it or {}).get("snippet") or {}
            if not isinstance(vid, str) or not YT_ID.fullmatch(vid) or sn.get("liveBroadcastContent") in ("live", "upcoming"):
                continue
            name, channel = html.unescape(str(sn.get("title") or "")), html.unescape(str(sn.get("channelTitle") or ""))
            score = video_score(song, rank, name, channel)
            if best is None or score > best[0]:
                best = (score, {"video": vid, "name": name, "channel": channel})
        return best[1] if best else None

    def look_up(self, video):
        """A video's name and channel, for one set by hand; None when YouTube has no such video."""
        doc = self.call("list", "GET", "videos", {"part": "snippet", "id": video})
        found = [it for it in doc.get("items") or [] if isinstance(it, dict)]
        if not found:
            return None
        sn = found[0].get("snippet") or {}
        return {"name": str(sn.get("title") or ""), "channel": str(sn.get("channelTitle") or "")}

    # ---- changing it -------------------------------------------------------------------------------

    def remove(self, item):
        try:
            self.call("delete", "DELETE", "playlistItems", {"id": item})
        except YouTubeError as e:
            if e.maybe_made:  # tried again next pass, unless a read of the playlist finds it gone first
                self.unsure.add(item)
            if e.status != 404:  # already gone
                raise
        self.items = [it for it in self.items if it["id"] != item]

    def place(self, key, owners, songs, items=None):
        """Where in [items] (the playlist) a song sorting at [key] goes: before the first of the songs'
        videos that sorts after it, or after the last of them. None (the end) when it has none of them."""
        last = None
        for i, it in enumerate(self.items if items is None else items):
            sid = owners.get(it["id"])
            if sid is None:
                continue
            if sort_key(songs[sid]) > key:
                return i
            last = i
        return None if last is None else last + 1

    def insert(self, video, position):
        snippet = {"playlistId": self.playlist, "resourceId": {"kind": "youtube#video", "videoId": video}}
        if position is not None and self.manual_sort:
            snippet["position"] = position
        try:
            doc = self.call("insert", "POST", "playlistItems", {"part": "snippet"}, {"snippet": snippet})
        except YouTubeError as e:
            if e.reason != "manualSortRequired" or "position" not in snippet:
                raise
            # Sorted on YouTube by date or popularity: it goes in where YouTube puts it.
            self.manual_sort = False
            del snippet["position"]
            doc = self.call("insert", "POST", "playlistItems", {"part": "snippet"}, {"snippet": snippet})
        item = str(doc.get("id") or "")
        at = len(self.items) if "position" not in snippet else snippet["position"]
        self.items.insert(at, {"id": item, "video": video})
        return item

    def owners(self, songs):
        """{playlist item: song id} for the songs' videos in the playlist."""
        return {row["item"]: sid for sid, row in self.store.youtube().items() if row["item"] and sid in songs}

    def settle(self, song, songs):
        """Gets one song's video into the playlist at its place, searching for it first if need be."""
        sid = song["id"]
        row = self.store.youtube_row(sid) or {**{k: "" for k in YT_FIELDS}, "manual": 0, "skip": 0}
        listed = {it["id"]: it["video"] for it in self.items}
        if row["item"] and row["item"] not in listed:
            row = self.store.set_youtube(sid, item="")
        query = song_query(song)
        if row["note"] and not row["manual"] and row["query"] != query:
            row = self.store.set_youtube(sid, note="")  # renamed since its video went: search again
        if row["skip"] or row["note"]:
            if row["item"]:  # left out on the page, or its video can't go in: out of the playlist too
                self.remove(row["item"])
                self.store.set_youtube(sid, item="")
            return
        if not row["manual"] and row["query"] != query:
            found = self.search(song, query) or {"video": "", "name": "", "channel": ""}
            if self.moved_on(sid, row):
                return
            row = self.store.set_youtube(sid, query=query, **found)
        elif row["manual"] and row["video"] and not row["name"]:
            found = self.look_up(row["video"])
            if self.moved_on(sid, row):
                return
            row = self.store.set_youtube(sid, **found) if found else self.store.set_youtube(sid, note="unavailable")
            if not found:
                return
        if row["item"] and listed.get(row["item"]) != row["video"]:
            self.remove(row["item"])  # its video changed
            row = self.store.set_youtube(sid, item="")
        if not row["video"] or row["item"]:
            return
        owners = self.owners(songs)
        mine = next((it["id"] for it in self.items if it["video"] == row["video"] and it["id"] not in owners), None)
        if mine:  # already in the playlist, put there by hand or before a restart
            self.store.set_youtube(sid, item=mine)
            return
        try:
            item = self.insert(row["video"], self.place(sort_key(song), owners, songs))
        except YouTubeError as e:
            if not e.refused:
                raise
            self.refuse(sid, row["video"], e)
            return
        self.refused = []
        self.store.set_youtube(sid, item=item)
        log(f"youtube: Day {song['day']} is in the playlist")

    def refuse(self, sid, video, e):
        """Marks a song whose video YouTube won't take with why (! on the page), so the pass carries on
        with the rest, and the song isn't tried again till it or its video changes. Several refused in
        a row, with none going in between, are taken for the playlist refusing everything: those
        marked are tried again later, and the pass ends."""
        if e.reason == "videoNotFound":  # deleted, or made private by whoever uploaded it: the video's for sure
            self.store.set_youtube(sid, note="unavailable")
            log(f"youtube: song {sid}'s video can't go in: {e}")
            return
        run = self.refused + [(sid, video, e.reason)]
        if len(run) >= YT_REFUSED_IN_A_ROW:
            for other, was, note in self.refused:
                now = self.store.youtube_row(other)
                if now and now["video"] == was and now["note"] == note:
                    self.store.set_youtube(other, note="")
            self.refused = run[-YT_REFUSED_IN_A_ROW:]
            raise e
        self.refused = run
        self.store.set_youtube(sid, note=e.reason)
        log(f"youtube: song {sid}'s video was refused, so it's left out: {e}")

    def moved_on(self, sid, row):
        """Whether the page changed the song's video while YouTube was being asked about the old one:
        then what came back is about a video no longer wanted, and the next pass starts again."""
        now = self.store.youtube_row(sid)
        if now is None:
            return "at" in row  # it had a row, and the song has gone since
        return any(now[k] != row[k] for k in YT_FIELDS)

    def reorder(self, songs):
        """Moves the videos whose songs' days changed, as few as it can: those outside the longest run
        already in order."""
        if not self.manual_sort:
            return
        owners = self.owners(songs)
        ours = [it for it in self.items if it["id"] in owners]
        keys = [sort_key(songs[owners[it["id"]]]) for it in ours]
        kept = longest_rising(keys)
        settled = {ours[i]["id"] for i in kept}
        for i in sorted((i for i in range(len(ours)) if i not in kept), key=lambda i: keys[i]):
            it, key = ours[i], keys[i]
            rest = [x for x in self.items if x["id"] != it["id"]]
            at = self.place(key, {k: v for k, v in owners.items() if k in settled}, songs, rest)
            at = len(rest) if at is None else at
            self.call("update", "PUT", "playlistItems", {"part": "snippet"}, {"id": it["id"], "snippet": {
                "playlistId": self.playlist, "position": at, "resourceId": {"kind": "youtube#video", "videoId": it["video"]}}})
            rest.insert(at, it)
            self.items = rest
            settled.add(it["id"])

    def once(self):
        """One pass over every song; returns how long to wait before the next."""
        busy, self.busy_passes = self.busy_passes, 0
        try:
            self.sync()
        except OutOfQuota:
            self.count()
            self.note("quota")  # the rest goes in after midnight Pacific time
            return self.until_reset()
        except YouTubeError as e:
            self.count()
            if e.reason == "signin":
                self.note("signin", "the sign-in no longer works; run youtube-login again")
                return 3600
            if e.reason == "playlistNotFound":
                self.note("noplaylist", "the playlist is gone; run youtube-login again to choose or make one")
                return 3600
            if e.reason == "unreachable":
                self.note("unreachable", str(e))
                return YT_RETRY_S
            if e.busy:  # still busy after its tries: the pass picks up where it stopped, later each time
                self.busy_passes = busy + 1
                self.note("busy", str(e))
                if self.busy_spent():
                    return YT_BUSY_MAX_S
                return min(YT_BUSY_S * 2 ** busy, YT_BUSY_MAX_S)
            self.note("error", str(e))
            return YT_RETRY_S
        self.count()
        self.note("ok")
        return YT_CHECK_S

    def sync(self):
        songs = {s["id"]: s for s in self.store.songs() if s["title"].strip()}
        if self.items is None or time.monotonic() - self.read_at > YT_CHECK_S:
            self.read()
        for sid, row in self.store.youtube().items():
            if sid not in songs:  # the song's gone: so is its video
                if row["item"]:
                    self.remove(row["item"])
                self.store.drop_youtube(sid)
        for song in sorted(songs.values(), key=sort_key, reverse=True):
            self.settle(song, songs)
        self.reorder(songs)

    def count(self):
        songs = {s["id"] for s in self.store.songs() if s["title"].strip()}
        self.status["inList"] = sum(1 for sid, row in self.store.youtube().items() if row["item"] and sid in songs)
        self.status["songs"] = len(songs)

    def run(self):
        while True:
            try:
                wait = self.once()
            except Exception as e:  # noqa: BLE001 - like the bots, it outlives anything one pass does
                self.note("error", f"{type(e).__name__}: {e}")
                wait = YT_RETRY_S
            self.store.dirty.wait(wait)  # a song added, changed or deleted wakes it at once
            self.store.dirty.clear()


def sort_key(song):
    return (song["day"], song["id"])


def longest_rising(keys):
    """The indexes of a longest strictly rising run through [keys] (not necessarily adjacent)."""
    best, back = [1] * len(keys), [-1] * len(keys)
    for i in range(len(keys)):
        for j in range(i):
            if keys[j] < keys[i] and best[j] + 1 > best[i]:
                best[i], back[i] = best[j] + 1, j
    if not keys:
        return set()
    i = max(range(len(keys)), key=lambda k: best[k])
    out = set()
    while i != -1:
        out.add(i)
        i = back[i]
    return out


def youtube_view(row):
    """A song's video as the page shows it."""
    return {"video": row["video"], "name": row["name"], "channel": row["channel"], "manual": bool(row["manual"]),
            "skip": bool(row["skip"]), "note": row["note"], "inList": bool(row["item"]), "searched": bool(row["query"])}


class VideoReader:
    """Reads the video a pasted link names, for a song added from it: its name and channel, and the
    title and artists song_from_video makes of them. YouTube's oEmbed first, which takes no sign-in
    and spends none of the day's units; then, for a video oEmbed won't show (private, or not to be
    embedded) or when it can't be reached, the Data API's videos.list through the playlist's sign-in,
    1 unit of the day's budget. A video read is remembered for an hour, so the page's Add that follows
    knows its name."""

    def __init__(self, keeper=None, http=http_json):
        self.keeper = keeper
        self.http = http
        self.lock = threading.Lock()
        self.seen = {}  # video -> (time.monotonic() it was read, what was read)

    def read(self, video):
        """{video, name, channel, title, artists}; None when YouTube says there's no such video. Its
        name, title and artists are "" when it couldn't be read: the song's title is then typed, and
        the playlist reads the video's name later."""
        status, doc = self.http("GET", YT_OEMBED + "?" + urllib.parse.urlencode(
            {"url": f"https://www.youtube.com/watch?v={video}", "format": "json"}), timeout=15)
        found = None
        if status == 200 and isinstance(doc.get("title"), str):
            found = {"name": doc["title"], "channel": str(doc.get("author_name") or "")}
        gone = status in (400, 404)  # oEmbed's answer for an id that's no video
        if found is None and self.keeper is not None:
            try:
                found = self.keeper.look_up(video)
                gone = found is None
            except (OutOfQuota, YouTubeError) as e:
                log(f"youtube: reading {video} for a new song: {type(e).__name__} {e}")
        if found is None and gone:
            return None
        found = found or {"name": "", "channel": ""}
        title, artists = song_from_video(found["name"], found["channel"]) if found["name"] else ("", "")
        read = {"video": video, "name": found["name"], "channel": found["channel"], "title": title, "artists": artists}
        if found["name"]:
            with self.lock:
                now = time.monotonic()
                self.seen = {k: v for k, v in self.seen.items() if now - v[0] < YT_READ_KEEP_S}
                self.seen[video] = (now, read)
        return read

    def known(self, video):
        """{video, name, channel} as last read, within the hour; just {video} when it wasn't."""
        with self.lock:
            at, read = self.seen.get(video, (0, None))
        if read and time.monotonic() - at < YT_READ_KEEP_S:
            return {k: read[k] for k in ("video", "name", "channel")}
        return {"video": video}


def start_youtube(store, conf):
    """The playlist's keeper, in a thread, when bot.json has a "youtube" sign-in. None when it hasn't."""
    section = conf.get("youtube") if isinstance(conf.get("youtube"), dict) else {}
    if not section:
        return None
    need = ("client_id", "client_secret", "refresh_token", "playlist")
    if not all(isinstance(section.get(k), str) and section[k] for k in need) or not YT_LIST_ID.fullmatch(section["playlist"]):
        log('youtube: "youtube" in bot.json is missing part of its sign-in; run youtube-login')
        return None
    keeper = Playlist(store, YouTubeApi(section["client_id"], section["client_secret"], section["refresh_token"]),
                      section["playlist"])
    threading.Thread(target=keeper.run, daemon=True).start()
    return keeper


def youtube_login(config_path, ask=input, secret=getpass.getpass, say=print, http=http_json, sleep=time.sleep):
    """Signs the server in to the owner's YouTube account with a code typed at google.com/device, and
    picks the playlist: one already there, by its link, or a new one. Writes it all under "youtube"
    in bot.json, keeping the bots'."""
    path = os.path.expanduser(config_path)
    conf = read_config(path)
    old = conf.get("youtube") if isinstance(conf.get("youtube"), dict) else {}
    client_id = ask("OAuth client ID" + (" (Enter keeps the one there)" if old.get("client_id") else "") + ": ").strip() \
        or str(old.get("client_id") or "")
    client_secret = secret("Client secret" + (" (Enter keeps the one there)" if old.get("client_secret") else "") + ": ").strip() \
        or str(old.get("client_secret") or "")
    if not client_id or not client_secret:
        raise SystemExit("No client ID or secret; nothing was written.")
    status, doc = http("POST", YT_DEVICE_URL, form={"client_id": client_id, "scope": YT_SCOPE})
    if status != 200 or not doc.get("device_code"):
        said = doc.get("error_description") or doc.get("error") or "no answer"
        raise SystemExit(f"Google didn't give a code: {said}. The client must be of the kind "
                         '"TVs and Limited Input devices", in a project with the YouTube Data API v3 on.')
    say(f"On any phone or computer, open {doc.get('verification_url') or 'https://www.google.com/device'}, "
        f"type {doc.get('user_code')}, and allow it with the YouTube account the playlist is for.")
    wait = int_or(str(doc.get("interval", "")), 5)
    deadline = time.monotonic() + int_or(str(doc.get("expires_in", "")), 1800)
    while True:
        if time.monotonic() > deadline:
            raise SystemExit("The code ran out before it was typed; nothing was written. Run it again.")
        sleep(wait)
        status, token = http("POST", YT_TOKEN_URL, form={
            "client_id": client_id, "client_secret": client_secret, "device_code": doc["device_code"],
            "grant_type": "urn:ietf:params:oauth:grant-type:device_code"})
        if status == 200 and token.get("refresh_token"):
            break
        error = token.get("error")
        if error == "authorization_pending" or not status:
            continue
        if error == "slow_down":
            wait += 5
            continue
        raise SystemExit(f"Not signed in ({error or status}): {token.get('error_description') or 'refused'}. Nothing was written.")
    api = YouTubeApi(client_id, client_secret, token["refresh_token"], http=http)
    api.access, api.expires = token.get("access_token"), time.monotonic() + 3000
    link = ask("The playlist to keep: its link, or Enter to make a new one: ").strip()
    if link:
        chosen = playlist_id(link)
        if not chosen:
            raise SystemExit("That isn't a playlist link; nothing was written.")
        mine = api.request("GET", "channels", {"part": "id", "mine": "true"}).get("items") or [{}]
        found = api.request("GET", "playlists", {"part": "snippet", "id": chosen}).get("items") or []
        if not found:
            raise SystemExit("YouTube has no such playlist; nothing was written.")
        if (found[0].get("snippet") or {}).get("channelId") != mine[0].get("id"):
            raise SystemExit("That playlist isn't on the account you signed in with; nothing was written.")
        title = (found[0].get("snippet") or {}).get("title") or chosen
    else:
        title = ask(f"Its name (Enter for \"{YT_DEFAULT_TITLE}\"): ").strip()[:150] or YT_DEFAULT_TITLE
        privacy = ask("private, unlisted or public (Enter for private): ").strip().lower() or "private"
        if privacy not in ("private", "unlisted", "public"):
            raise SystemExit("That's none of private, unlisted or public; nothing was written.")
        made = api.request("POST", "playlists", {"part": "snippet,status"},
                           {"snippet": {"title": title}, "status": {"privacyStatus": privacy}})
        chosen = str(made.get("id") or "")
        if not YT_LIST_ID.fullmatch(chosen):
            raise SystemExit("YouTube made no playlist; nothing was written.")
    conf = read_config(path)  # as it is now, in case a bot was set meanwhile
    conf["youtube"] = {"client_id": client_id, "client_secret": client_secret,
                       "refresh_token": token["refresh_token"], "playlist": chosen}
    write_config(path, conf)
    say(f'Written under "youtube" in {config_path}. Restart xrnins and "{title}" fills in: '
        f"https://www.youtube.com/playlist?list={chosen}")


# ---- importing the sheet ---------------------------------------------------------------------------

XLSX = {"m": "http://schemas.openxmlformats.org/spreadsheetml/2006/main",
        "r": "http://schemas.openxmlformats.org/officeDocument/2006/relationships"}


def read_xlsx(path):
    """{sheet name: [(row number, [cell values])]} from an .xlsx, with only the standard library."""
    z = zipfile.ZipFile(path)
    m = "{%s}" % XLSX["m"]
    shared = []
    if "xl/sharedStrings.xml" in z.namelist():
        for si in ElementTree.fromstring(z.read("xl/sharedStrings.xml")).findall("m:si", XLSX):
            shared.append("".join(t.text or "" for t in si.iter(m + "t")))
    rels = {r.get("Id"): r.get("Target") for r in ElementTree.fromstring(z.read("xl/_rels/workbook.xml.rels"))}
    sheets = {}
    for s in ElementTree.fromstring(z.read("xl/workbook.xml")).find("m:sheets", XLSX):
        target = rels[s.get("{%s}id" % XLSX["r"])].lstrip("/")
        target = target if target.startswith("xl/") else "xl/" + target
        rows = []
        for row in ElementTree.fromstring(z.read(target)).iter(m + "row"):
            cells = {}
            for c in row.findall("m:c", XLSX):
                col = 0
                for ch in re.match(r"[A-Z]+", c.get("r")).group():
                    col = col * 26 + ord(ch) - 64
                v, kind = c.find("m:v", XLSX), c.get("t")
                if kind == "s" and v is not None:
                    value = shared[int(v.text)]
                elif kind == "inlineStr":
                    value = "".join(t.text or "" for t in c.iter(m + "t"))
                elif kind == "str" and v is not None:
                    value = v.text or ""
                elif v is not None:
                    try:
                        value = float(v.text)
                        value = int(value) if value.is_integer() else value
                    except ValueError:
                        value = v.text
                else:
                    value = None
                cells[col - 1] = value
            rows.append((int(row.get("r")), [cells.get(i) for i in range(max(cells) + 1)] if cells else []))
        sheets[s.get("name")] = rows
    return sheets


def cell(row, i):
    v = row[i] if i < len(row) else None
    return "" if v is None else str(v).strip()


def song_identity(song):
    """What makes two songs the same song across an import: the title and artists, as matching reads them."""
    return normalize_title(song["title"]), tuple(normalize_artist_list(song["artists"]))


def keep_videos(store, before, tubes):
    """After an import: each song's video (its row in the youtube table) given back to the same song,
    which the sheet may have put on another row, so under another id. The same song on the same day
    first, then on another day. A video whose song isn't in the file any more goes under an id no song
    has (below 0), so the playlist's keeper takes it out, as for a deleted song. Returns (kept, out)."""
    after = store.db.execute("SELECT id, title, artists, day FROM songs ORDER BY id").fetchall()
    store.db.execute("DELETE FROM youtube")
    left = {}  # identity -> [(old id, its day)] of the songs that had a video, not yet given back
    for sid in sorted(tubes):
        if sid in before:
            left.setdefault(song_identity(before[sid]), []).append((sid, before[sid]["day"]))
    given = {}
    for same_day in (True, False):
        for song in after:
            olds = left.get(song_identity(song)) or []
            match = next((o for o in olds if o[1] == song["day"] or not same_day), None)
            if song["id"] not in given and match:
                given[song["id"]] = tubes[match[0]]
                olds.remove(match)
    kept = {id(row) for row in given.values()}
    gone = [row for row in tubes.values() if id(row) not in kept]
    out = [row for row in gone if row["item"]]
    rows = [(sid, row) for sid, row in given.items()] + [(-n, row) for n, row in enumerate(out, 1)]
    for sid, row in rows:
        store.db.execute(f"INSERT INTO youtube(song, {', '.join(YT_FIELDS)}, at) VALUES(?, {', '.join('?' * len(YT_FIELDS))}, ?)",
                         (sid, *(row[k] for k in YT_FIELDS), row["at"]))
    return len(given), len(out)


def import_xlsx(store, path, replace=False):
    """Songs and OnHold from an export of the sheet. Each keeps its sheet row as its id, so the
    buttons on the script's old messages still find it, and its video, if the playlist found it one
    (see keep_videos). Returns what was read, for the report."""
    sheets = {name.lower(): rows for name, rows in read_xlsx(path).items()}
    if "songs" not in sheets:
        raise SystemExit("no Songs sheet in that file")
    with store.lock, store.db:
        have = store.db.execute("SELECT (SELECT COUNT(*) FROM songs) + (SELECT COUNT(*) FROM holds)").fetchone()[0]
        if have and not replace:
            raise SystemExit(f"{store.path} already holds {have} songs and holds; add --replace to start over from the file")
        before = {r["id"]: dict(r) for r in store.db.execute("SELECT id, title, artists, day FROM songs")}
        tubes = {r["song"]: dict(r) for r in store.db.execute("SELECT * FROM youtube")}
        store.db.execute("DELETE FROM songs")
        store.db.execute("DELETE FROM holds")
        store.db.execute("DELETE FROM sqlite_sequence WHERE name IN ('songs', 'holds')")
        stamp = now_ms()
        report = {"songs": 0, "holds": 0, "oddGenre": 0, "noDay": 0}
        for number, row in sheets["songs"]:
            title = cell(row, 0)
            if number < 2 or not title:
                continue
            day = row[2] if len(row) > 2 else None
            if isinstance(day, float):
                day = int(day)
            if not isinstance(day, int):
                day = int_or(cell(row, 2), 0)
                report["noDay"] += not cell(row, 2).lstrip("-").isdigit()
            genre = cell(row, 3).upper()
            report["oddGenre"] += genre not in GENRES
            store.db.execute("INSERT INTO songs(id, title, artists, day, genre, added, updated) VALUES(?,?,?,?,?,NULL,?)",
                             (number, title, cell(row, 1), day, genre, stamp))
            report["songs"] += 1
        for number, row in sheets.get("onhold", []):
            title = cell(row, 0)
            if number < 2 or not title:
                continue
            store.db.execute("INSERT INTO holds(id, title, artists, note, added, updated, pos) VALUES(?,?,?,?,NULL,?,?)",
                             (number, title, cell(row, 1), cell(row, 2), stamp, number))
            report["holds"] += 1
        report["videos"], report["videosOut"] = keep_videos(store, before, tubes)
    store.dirty.set()
    return report


# ---- signing in (as the sync servers do) ------------------------------------------------------------

# >>> xrn shared login, sha256 d9a75f11cf2257b0d5dab2130898b3c85242ae61455e340052b343e774ced20c >>>
# This block is one for every xrn server. Its master is shared/xrn_login.py in the home-server repo:
# change it there, then run shared/login-sync, which writes it here and puts its SHA-256 on the line
# above. A block edited here fails this repo's tests.
#
# What no guess can reach (a login cookie, a device token) is looked at before the count of wrong
# logins and never touches it. A password is the one thing worth guessing, so only that is counted,
# and the same wrong one once: see SharedLogin.reserve_guess.
import base64
import fcntl
import hashlib
import hmac
import ipaddress
import json
import math
import os
import re
import sys
import threading
import time
from typing import NamedTuple

AUTH_CACHE_S = 600  # a password found right needs no bcrypt (~0.3s on a phone) this long after it was last sent
FAIL_DELAY_S = 2  # how long a wrong login waits for its answer, as Radicale does
MAX_HELD = 8  # wrong logins made to wait at once, each a thread; any more are answered at once
FAIL_LIMIT = 10  # wrong logins from one address within FAIL_WINDOW_S, then 429 until they age out
FAIL_WINDOW_S = 15 * 60
SESSION_S = 30 * 86400
USER_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,63}")  # it names a folder in most servers
DEVICE_TOKEN = re.compile(r"xrndev_([0-9a-f]{8})_([A-Za-z0-9_-]{43})")
DEVICE_HASH = re.compile(r"[0-9a-f]{64}")
DEVICE_SEEN_S = 600  # when a device was last here is written down at most this often
DEVICE_SPARE = "0" * 64  # what a token whose id isn't listed is held against, so it takes as long


def client_address(handler):
    """Who a wrong login is counted for. Behind the local proxy (Funnel) that's the last
    X-Forwarded-For hop, the one the proxy added: anything before it came from the caller, who could
    make up a new address for every guess. Only trusted from a loopback peer, for the same reason."""
    peer = handler.client_address[0]
    forwarded = (handler.headers.get_all("X-Forwarded-For") or [""])[-1].split(",")[-1].strip()
    return guesser(forwarded if forwarded and peer in ("127.0.0.1", "::1") else peer)


def guesser(addr):
    """An IPv4 address as it is, an IPv6 one as its /64: a line comes with at least that many, so
    counted one by one its owner had a new address for every guess."""
    try:
        ip = ipaddress.ip_address(addr)
    except ValueError:
        return addr
    if ip.version == 4:
        return addr
    if ip.ipv4_mapped:
        return str(ip.ipv4_mapped)
    return f"{ipaddress.IPv6Address(int(ip) >> 64 << 64)}/64"


def basic_login(header):
    """(user, password) from `Authorization: Basic ...`, or (None, None)."""
    if not header or not header.startswith("Basic "):
        return None, None
    try:
        user, _, password = base64.b64decode(header[6:]).decode("utf-8").partition(":")
    except ValueError:  # also a bad base64 or UTF-8
        return None, None
    return user, password


def file_stamp(path):
    """Which version of a file this is, or None with no file: read again only when this changes."""
    try:
        st = os.stat(path)
    except FileNotFoundError:
        return None
    except OSError as e:
        return "unreadable", e.errno
    return st.st_ino, st.st_mtime_ns, st.st_size


def read_object(path):
    """The JSON object a file holds, {} with no file. OSError or ValueError when it can't be read."""
    try:
        with open(path, encoding="utf-8") as f:
            doc = json.load(f)
    except FileNotFoundError:
        return {}
    except RecursionError as e:
        raise ValueError("nested too deep") from e
    if not isinstance(doc, dict):
        raise ValueError("not a JSON object")
    return doc


def replace_object(path, doc):
    """Writes a JSON object whole to a new file, which then takes the old one's place."""
    tmp = f"{path}.{os.getpid()}.{threading.get_ident()}.tmp"
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(doc, f, separators=(",", ":"))
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
    except OSError:
        os.unlink(tmp)
        raise


def load_session_key(path):
    """The key that signs login cookies: random, made by whichever server starts first beside the
    users file, so each server that reads that file takes the others' cookies."""
    try:
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    except FileExistsError:
        pass
    else:
        with os.fdopen(fd, "wb") as f:
            f.write(os.urandom(32))
    for _ in range(50):  # another server may be writing it this very moment
        with open(path, "rb") as f:
            key = f.read()
        if len(key) >= 32:
            return key
        time.sleep(0.1)
    raise SystemExit(f"{path} is too short to sign with")


class SignedOut:
    """The cookies signed out on any server that shares the users file: signed-out.json beside it,
    {SHA-256 of the cookie: when it would have run out}. Every server refuses what it lists."""

    def __init__(self, path):
        self.path = path
        self.lock = threading.Lock()
        self.seen = None  # the file_stamp [listed] was read at
        self.said = None  # the fault last written to the log: a line for each, not for each request
        self.listed = {}

    def read(self):
        doc = read_object(self.path)
        return {k: v for k, v in doc.items() if isinstance(v, (int, float))}

    def complain(self, now, e):
        if self.said != (now, str(e)):
            self.said = (now, str(e))
            sys.stderr.write(f"{self.path} can't be read, so the sign-outs read before it hold: {e}\n")

    def hashes(self):
        """The list as the file has it now, so a sign-out on another server counts here from the
        next request. One that can't be read keeps the last list: the safe side here."""
        now = file_stamp(self.path)
        with self.lock:
            if now != self.seen:
                try:
                    self.listed = self.read()
                    self.seen = now
                except ValueError as e:
                    self.seen = now
                    self.complain(now, e)
                except OSError as e:  # the machine's trouble, not the file's: tried again next time
                    self.complain(now, e)
            return self.listed

    def add(self, entries):
        """Puts {sha256: when it runs out} on the list, dropping what has run out. Under a lock on
        signed-out.json.lock, and the file read again inside it, so two servers signing out at once
        both keep theirs."""
        lock = os.open(f"{self.path}.lock", os.O_RDWR | os.O_CREAT, 0o600)
        try:
            fcntl.flock(lock, fcntl.LOCK_EX)
            try:
                listed = self.read()
            except (OSError, ValueError) as e:
                with self.lock:
                    self.complain(file_stamp(self.path), e)
                    listed = self.listed
            now = time.time()
            kept = {k: v for k, v in {**listed, **entries}.items() if v >= now}  # run out: refused anyway
            replace_object(self.path, kept)
            with self.lock:
                self.seen, self.listed = file_stamp(self.path), kept
        finally:
            os.close(lock)  # and with it the flock


class DeviceTokens:
    """Device logins: `Authorization: Bearer xrndev_<id>_<secret>`, one per device, each for the
    services it names. The server's owner makes and revokes them in device-tokens.json, beside the
    users file, which no server writes:

        {"tokens": [{"id": "<8 hex>", "user": "alex", "device": "laptop",
                     "services": ["xrnloop", "xrnrule"], "sha256": "<SHA-256 of the secret, hex>",
                     "created": <unix seconds>}]}

    Only the secret's SHA-256 is kept, so a copy of the file signs no one in; the secret is 32
    random bytes, which no guessing reaches, so no bcrypt is paid per request. The file is read
    again whenever it (or the users file) changes, so a revoked token is refused from its next
    request on. One that can't be read lets no token in; the password still works. A token signs
    in as its user only while the users file lists them, and only to the services it names. When
    each was last used here goes to device-seen/<service>.json beside it, at most every
    DEVICE_SEEN_S, never on every request."""

    def __init__(self, users_path, service, old_names=()):
        folder = os.path.dirname(os.path.abspath(users_path))
        self.path = os.path.join(folder, "device-tokens.json")
        self.seen_path = os.path.join(folder, "device-seen", f"{service}.json")
        self.users_path = users_path
        self.names = {service, *old_names}  # a token naming any of them signs in here
        self.lock = threading.Lock()
        self.stamps = None  # the two files' stamps [tokens] was read at
        self.fault = None  # why the file couldn't be read then
        self.tokens = {}  # id -> entry, of users the users file lists
        self.seen = None  # id -> unix seconds, as device-seen/<service>.json has them

    def read(self):
        listed = read_object(self.path).get("tokens")
        if not isinstance(listed, list):
            raise ValueError("not a list of tokens")
        with open(self.users_path, encoding="utf-8") as f:
            users = {name for name, _, hashed in (line.strip().partition(":") for line in f) if hashed}
        tokens = {}
        for t in listed:
            if not isinstance(t, dict):
                continue
            token_id, user, services, digest = t.get("id"), t.get("user"), t.get("services"), t.get("sha256")
            if (isinstance(token_id, str) and isinstance(digest, str) and DEVICE_HASH.fullmatch(digest)
                    and isinstance(user, str) and USER_NAME.fullmatch(user) and user in users
                    and isinstance(services, list)):
                device = t.get("device")
                tokens[token_id] = {"user": user, "sha256": digest,
                                    "services": {s for s in services if isinstance(s, str)},
                                    "device": device if isinstance(device, str) else ""}
        return tokens

    def current(self):
        """The tokens as the files say now, read again only when one of them has changed."""
        stamps = (file_stamp(self.path), file_stamp(self.users_path))
        with self.lock:
            if stamps == self.stamps:
                return self.tokens
            said = self.fault
        tokens, fault = {}, None
        if stamps[0] is not None:
            try:
                tokens = self.read()
            except (OSError, ValueError) as e:
                fault = f"{self.path} can't be read, so no device token signs in: {e}"
                if isinstance(e, OSError):  # the machine's trouble, not the file's: tried again next time
                    stamps = None
                if stamps or fault != said:  # a line for each, not for each request
                    sys.stderr.write(fault + "\n")
        with self.lock:
            self.stamps, self.tokens, self.fault = stamps, tokens, fault
        return tokens

    def check(self, header):
        """(user, device, False) for a device token that signs in here, [device] the name it was made
        for, "" for none; (None, None, True) for a right one that is for other services only;
        (None, None, False) for anything else: no device token, or a wrong or revoked one."""
        m = DEVICE_TOKEN.fullmatch(header[7:].strip()) if header.startswith("Bearer ") else None
        if not m:
            return None, None, False
        token_id, secret = m.groups()
        entry = self.current().get(token_id)
        right = hmac.compare_digest(hashlib.sha256(secret.encode()).hexdigest(),
                                    entry["sha256"] if entry else DEVICE_SPARE)
        if not (entry and right):
            return None, None, False
        if not self.names & entry["services"]:
            return None, None, True
        self.note(token_id)
        return entry["user"], entry["device"], False

    def note(self, token_id):
        """Writes down that [token_id] was here now, if it last was DEVICE_SEEN_S ago or more."""
        now = int(time.time())
        with self.lock:
            if self.seen is None:
                try:
                    self.seen = {k: v for k, v in read_object(self.seen_path).items() if isinstance(v, int)}
                except (OSError, ValueError):
                    self.seen = {}
            if now - self.seen.get(token_id, 0) < DEVICE_SEEN_S:
                return
            # Revoked ones go; the file holds no more than the tokens there are.
            self.seen = {k: v for k, v in self.seen.items() if k in self.tokens}
            self.seen[token_id] = now
            try:
                os.makedirs(os.path.dirname(self.seen_path), mode=0o700, exist_ok=True)
                replace_object(self.seen_path, self.seen)
            except OSError as e:  # the login counts all the same
                sys.stderr.write(f"{self.seen_path} not written: {e}\n")


class LoginAnswer(NamedTuple):
    """What SharedLogin.check found: a user, or what to answer in place of what was asked for."""
    user: str | None = None
    device: str | None = None  # the name a device token was made for ("" when it has none), None for any other login
    code: int = 200
    text: str = ""
    headers: dict | None = None


class SharedLogin:
    """Who a request is from. [users_path] is the htpasswd file (bcrypt) the servers share; the
    cookies' key, their sign-outs and the device tokens lie beside it.

    service        what device-tokens.json calls this server; [old_names]: what it did before
    tokens_beside  the users file device-tokens.json lies beside and whose users it names, if another
    realm          what a browser's own password box says, the service unless given
    cookie         the login cookie's name, or None for a server no page signs in to
    client_header  the header a page sends with the cookie, which another site's page can't"""

    def __init__(self, users_path, service, *, old_names=(), tokens_beside=None, realm=None,
                 cookie="xrn_session", client_header="X-Xrn-Client"):
        folder = os.path.dirname(users_path)
        self.users_path = users_path
        self.service = service
        self.realm = realm or service
        self.cookie = cookie
        self.client_header = client_header
        self.devices = DeviceTokens(tokens_beside or users_path, service, old_names)
        if cookie:
            self.session_key = load_session_key(os.path.join(folder, "session.key"))
            self.signed_out = SignedOut(os.path.join(folder, "signed-out.json"))
        self.secret = os.urandom(32)  # what login_key is made with, this process's only
        self.fail_lock = threading.Lock()
        self.fail_settled = threading.Condition(self.fail_lock)  # a password being checked has been settled
        self.cache = {}  # login_key of a right password -> (user, users-file stamp, {address: until when})
        self.failures = {}  # address -> {login_key: (when, user name tried, users-file stamp)}, its recent wrong logins
        self.checking = {}  # address -> [login_key] of its logins being checked right now
        self.looked = {}  # address -> {login_key looked up with no place left: when}; see remembered()
        self.held = threading.BoundedSemaphore(MAX_HELD)
        self.said = None  # the users file's fault last written to the log

    # ---- who it is

    def check(self, handler, cookie_alone=False, also=None):
        """The LoginAnswer for the request a BaseHTTPRequestHandler is answering.

        cookie_alone  the cookie counts without the client's header: only for a GET that a browser
                      makes by itself, for a picture or a page
        also          a server's own kind of token: given the Authorization header, it answers
                      (user, None), (None, the text of a 403) or (None, None)"""
        header = handler.headers.get("Authorization")
        page = bool(self.cookie) and (cookie_alone or bool(handler.headers.get(self.client_header)))
        # A page has a sign-in form of its own: a challenge would pop up the browser's box.
        challenge = None if page else {"WWW-Authenticate": f'Basic realm="{self.realm}"'}
        required = LoginAnswer(code=401, text="login required", headers=challenge)
        if not header and page:
            user = self.check_session(handler.headers.get("Cookie"))
            fault = None if user else self.users()[1]
            return LoginAnswer(user) if user else self.unsure() if fault else required
        addr = client_address(handler)
        if not header:  # it guessed nothing, so it isn't held
            return self.too_many(addr) if self.locked_out(addr) else required

        if header.startswith("Bearer "):
            # Before the count: a token's 256-bit secret is out of any guesser's reach, so a right
            # one is never refused for the wrong logins others sent from its address (one app with an
            # old password locked out every device at home), and it settles nothing either.
            user, device, elsewhere = self.devices.check(header)
            if elsewhere:  # its secret was right: a 401 would say that it's wrong
                return LoginAnswer(code=403, text=f"this device's login doesn't reach {self.service}")
            if not user and also:
                user, outside = also(header)
                if outside:
                    return LoginAnswer(code=403, text=outside)
            if user:
                return LoginAnswer(user, device)
            if header.startswith("Bearer xrndev_") and self.devices.fault:
                self.hold()
                return self.unsure()

        name, password = basic_login(header)
        key = self.login_key(name, header if name is None else password)
        user, way = self.reserve_guess(addr, name, key)
        if user:
            return LoginAnswer(user)
        if way != "check":  # said and held alike whether the password was right or not
            self.hold()
            return self.too_many(addr) if way == "full" else required
        right, fault, stamp = None, None, None
        try:
            stamp = file_stamp(self.users_path)
            users, fault = self.users()
            if not fault:
                right = name is not None and self.check_password(users, name, password)
        finally:
            self.settle_guess(addr, name, right, key, stamp)
        if right:
            return LoginAnswer(name)
        self.hold()
        return self.unsure() if fault else required

    def too_many(self, addr):
        return LoginAnswer(code=429, text="too many wrong passwords; try again later",
                           headers={"Retry-After": str(self.retry_after(addr))})

    @staticmethod
    def unsure():
        """For a login that can't be checked: it may be right, and a 401 has a device drop it."""
        return LoginAnswer(code=503, text="logins can't be checked here now; yours may be right")

    def hold(self):
        """Holds the answer to a wrong login FAIL_DELAY_S, to slow a guesser down. Each is a thread,
        so past MAX_HELD they are answered at once, and the count is what stops a guesser."""
        if self.held.acquire(blocking=False):
            try:
                time.sleep(FAIL_DELAY_S)
            finally:
                self.held.release()

    # ---- passwords

    def users(self):
        """([(name, bcrypt hash)], None), or ([], why) when the users file can't say."""
        found, fault = [], None
        try:
            with open(self.users_path, encoding="utf-8") as f:
                lines = [line.strip().partition(":") for line in f]
            found = [(name, hashed) for name, _, hashed in lines if hashed]
            if not found:
                fault = f"{self.users_path} names no one"
        except (OSError, ValueError) as e:  # ValueError: bad UTF-8
            fault = f"{self.users_path} can't be read: {e}"
        if fault and fault != self.said:  # a line for each, not for each request
            sys.stderr.write(f"no login can be checked: {fault}\n")
        self.said = fault
        return found, fault

    def login_key(self, name, password):
        """What a login is remembered by, right or wrong ([name] None: no password, but a whole
        header): keyed, so no one can try passwords against it elsewhere."""
        return hmac.digest(self.secret, repr((name, password)).encode(), "sha256")

    @staticmethod
    def check_password(users, name, password):
        """Whether [password] is [name]'s, by bcrypt."""
        import bcrypt  # only needed once someone logs in

        if not USER_NAME.fullmatch(name):
            return False
        mine = [hashed for user, hashed in users if user == name]
        # A name that isn't there takes as long as a wrong password for one that is, or the time an
        # answer takes says which names exist. What the spare hash says is never used.
        for hashed in mine or [users[-1][1]]:
            try:
                if bcrypt.checkpw(password.encode(), hashed.encode()) and mine:
                    return True
            except ValueError:  # longer than bcrypt takes, or a line that holds no bcrypt hash
                pass
        return False

    # ---- the count of wrong passwords

    def recent_failures(self, addr, now):
        """This address's wrong logins within FAIL_WINDOW_S; older ones are forgotten. Under fail_lock."""
        recent = {k: f for k, f in self.failures.get(addr, {}).items() if now - f[0] < FAIL_WINDOW_S}
        if recent:
            self.failures[addr] = recent
        else:
            self.failures.pop(addr, None)
        return recent

    def recent_looks(self, addr, now):
        """The passwords looked up for this address with no place left (remembered). Under fail_lock."""
        recent = {k: t for k, t in self.looked.get(addr, {}).items() if now - t < FAIL_WINDOW_S}
        if recent:
            self.looked[addr] = recent
        else:
            self.looked.pop(addr, None)
        return recent

    def locked_out(self, addr):
        """Whether this address has used up its wrong logins for now."""
        with self.fail_lock:
            return len(self.recent_failures(addr, time.monotonic())) >= FAIL_LIMIT

    def retry_after(self, addr):
        """Seconds until the oldest of this address's wrong logins ages out."""
        with self.fail_lock:
            now = time.monotonic()
            recent = self.recent_failures(addr, now)
            oldest = min((when for when, _, _ in recent.values()), default=now - FAIL_WINDOW_S)
            return max(1, math.ceil(FAIL_WINDOW_S - (now - oldest)))

    def remembered(self, addr, key, place, now, today):
        """The user of a password already found right, which needs no guess, or None. Under fail_lock.
        [today]: the users file's stamp, which it was found right at if it is to count.

        With a place left any address may use what the last check found. With none (a lockout, or
        every place taken), a look here would answer a guesser at the speed of a hash, where bcrypt
        and the count allow ten tries. So then a password counts as known only at an address it was
        found right at, and only until FAIL_LIMIT different ones have been looked up there: a
        device goes on syncing while an app beside it repeats an old password, and a guesser
        behind the same address gets ten more tries in 15 minutes, not thousands."""
        looks = self.recent_looks(addr, now)
        user, stamp, until = self.cache.get(key, (None, None, {}))
        known = {a: t for a, t in until.items() if t > now and stamp == today}
        if user and not known:
            del self.cache[key]
        if known and (place or (addr in known and len(looks) < FAIL_LIMIT)):
            self.cache[key] = (user, stamp, {**known, addr: now + AUTH_CACHE_S})
            return user
        if not place and len(looks) < FAIL_LIMIT:
            self.looked.setdefault(addr, {}).setdefault(key, now)
        return None

    def reserve_guess(self, addr, name, key):
        """What to do with a login that has to be right to get in: (user, None) when its password
        was found right before, and otherwise (None, one of these).

        "check"  check it: it holds a place in the address's count until settle_guess. Counted only
                 afterwards, guesses sent at once all passed the limit while the first were still
                 in bcrypt. Being checked isn't being wrong, though: a login that finds no place
                 waits for one to be settled rather than being turned away, so two devices signing
                 in at once never lock each other out.
        "again"  this very login was wrong here within FAIL_WINDOW_S, and the users file hasn't
                 changed since: refused as it was then, neither checked nor counted again. That is
                 an app still sending the password from before a change, every minute and for days,
                 not someone guessing. Counted each time, it locked out every device beside it;
                 checked each time, it kept the phone at bcrypt. Only this address's own are known:
                 elsewhere the quicker answer would tell a guesser what someone else has tried.
        "full"   the address has used up its wrong logins."""
        with self.fail_settled:
            now = time.monotonic()
            if len(self.failures) > 10000 or len(self.looked) > 10000:  # a flood from many addresses
                for a in list(self.failures):
                    self.recent_failures(a, now)
                for a in list(self.looked):
                    self.recent_looks(a, now)
            while True:
                now = time.monotonic()
                today = file_stamp(self.users_path)
                wrong, checking = self.recent_failures(addr, now), self.checking.get(addr, [])
                full = len(wrong) >= FAIL_LIMIT
                place = len(wrong) + len(checking) < FAIL_LIMIT
                user, way = None, "full" if full else "check"
                if key in wrong and wrong[key][2] == today:
                    way = "full" if full else "again"
                else:
                    if name is not None:  # a token is never remembered, so looking for one tells nothing
                        user = self.remembered(addr, key, place, now, today)
                    if user:
                        way = None
                    elif not full and (key in checking or not place):
                        self.fail_settled.wait(1)
                        continue
                if way == "check":
                    self.checking[addr] = [*checking, key]
                if way != "full":  # it may have waited, and been looked up as it did
                    looks = self.looked.get(addr, {})
                    if looks.pop(key, None) and not looks:
                        del self.looked[addr]
                return user, way

    def settle_guess(self, addr, name, right, key, stamp):
        """A login reserve_guess had checked is [right], or wrong: that counts against the address,
        once for each login, from when it was first wrong, under the name it tried. A right one
        clears that name's mistakes from this address, and no one else's: a device signing in
        mustn't give a guesser behind the same address its guesses back. Either is remembered with
        the users file's [stamp] from before the check. None, a check that broke, settles nothing."""
        name = (name or "")[:64]
        if not stamp or stamp[0] == "unreadable":
            stamp = ()  # which no file has, so it is checked again
        with self.fail_settled:
            checking = self.checking.get(addr, [])
            if key in checking:
                checking.remove(key)
            if not checking:
                self.checking.pop(addr, None)
            now = time.monotonic()
            wrong = self.recent_failures(addr, now)
            if right is False:
                self.failures[addr] = {**wrong, key: (wrong[key][0] if key in wrong else now, name, stamp)}
            elif right:
                kept = {k: f for k, f in wrong.items() if f[1] != name}
                if kept:
                    self.failures[addr] = kept
                else:
                    self.failures.pop(addr, None)
                self.cache = {k: v for k, v in self.cache.items() if v[1] == stamp and max(v[2].values()) > now}
                if stamp:
                    until = self.cache[key][2] if key in self.cache else {}
                    self.cache[key] = (name, stamp, {**until, addr: now + AUTH_CACHE_S})
            self.fail_settled.notify_all()

    # ---- the login cookie

    def password_tag(self, user):
        """A fingerprint of [user]'s hash, so a new password ends the old sessions."""
        for name, hashed in self.users()[0]:
            if name == user:
                return hashlib.sha256(hashed.encode()).hexdigest()
        return None

    def session_mac(self, body, tag):
        return hmac.new(self.session_key, f"{body}|{tag}".encode(), hashlib.sha256).hexdigest()

    def make_session(self, user):
        """A login cookie's value for [user]: who, until when, and a signature over both."""
        who = base64.urlsafe_b64encode(user.encode()).decode().rstrip("=")
        tag = self.password_tag(user)
        expires = int(time.time()) + SESSION_S
        # A cookie is made from the name, the second it runs out and the password alone, so one made
        # in the second another was signed out would be that signed-out cookie. It runs out a second
        # later instead, which keeps the format every server reads.
        listed = self.signed_out.hashes()
        while True:
            body = f"{who}.{expires}"
            token = f"{body}.{self.session_mac(body, tag)}"
            if hashlib.sha256(token.encode()).hexdigest() not in listed:
                return token
            expires += 1

    def session_token(self, cookie_header):
        """The login cookie's value in a Cookie header, or ""."""
        token = ""
        for part in (cookie_header or "").split(";"):
            name, _, value = part.strip().partition("=")
            if name == self.cookie:
                token = value
        return token

    def check_session(self, cookie_header):
        """The user a request's login cookie names, if it's ours, unexpired, not signed out and the
        password unchanged."""
        token = self.session_token(cookie_header)
        try:
            who, expires, mac = token.split(".")
            user = base64.urlsafe_b64decode(who + "=" * (-len(who) % 4)).decode("utf-8")
            if int(expires) < time.time():
                return None
        except ValueError:  # also a bad base64 or UTF-8
            return None
        if not USER_NAME.fullmatch(user) or hashlib.sha256(token.encode()).hexdigest() in self.signed_out.hashes():
            return None
        tag = self.password_tag(user)
        if tag is None or not hmac.compare_digest(self.session_mac(f"{who}.{expires}", tag).encode(), mac.encode()):
            return None
        return user

    def end_session(self, cookie_header):
        """Signs out the session a request's cookie carries, on every server that takes it, until it
        would have run out anyway. The user it was, or None when it was no session of ours."""
        user = self.check_session(cookie_header)
        if not user:
            return None
        token = self.session_token(cookie_header)
        try:
            self.signed_out.add({hashlib.sha256(token.encode()).hexdigest(): int(token.split(".")[1])})
        except OSError as e:
            sys.stderr.write(f"sign-out not kept: {e!r}\n")
        return user

    def session_cookie(self, value, max_age):
        """The Set-Cookie that signs a browser in, or out with "" and 0. Path=/: the servers share a
        host, and a sign-in."""
        return f"{self.cookie}={value}; Path=/; Max-Age={max_age}; HttpOnly; Secure; SameSite=Strict"
# <<< xrn shared login <<<


class Login(SharedLogin):
    """The shared login, and who may see the songs: the first name in the users file."""

    def __init__(self, users_path):
        super().__init__(users_path, "xrnins")

    def names(self):
        found = []
        try:
            with open(self.users_path, encoding="utf-8") as f:
                for line in f:
                    name = line.strip().partition(":")[0]
                    if USER_NAME.fullmatch(name):
                        found.append(name)
        except OSError:
            pass
        return found


def from_another_site(headers):
    """Whether a write came from another site's page, which a browser holding the password would
    send it with."""
    site = (headers.get("Sec-Fetch-Site") or "").strip().lower()
    if site:
        return site in ("cross-site", "same-site")
    origin = (headers.get("Origin") or "").strip().lower()
    scheme, _, host = origin.partition("://")
    if scheme not in ("http", "https"):
        return False
    ours = [headers.get("Host") or "", *(headers.get("X-Forwarded-Host") or "").split(",")]
    key = lambda h: h.strip().lower().removesuffix(":443").removesuffix(":80")  # noqa: E731
    return key(host) not in {key(h) for h in ours if h.strip()}


# ---- the page's API ---------------------------------------------------------------------------------

class BadInput(ValueError):
    pass


def clean_text(doc, name, most, required):
    value = doc.get(name, "")
    if not isinstance(value, str):
        raise BadInput(f"{name} must be text")
    value = re.sub(r"\s+", " ", value).strip() if name != "note" else value.strip()
    if any(unicodedata.category(c) == "Cc" and c != "\n" for c in value):
        raise BadInput(f"{name} has control characters")
    # JSON takes "\ud800" on its own; SQLite can't store it, and failed outside this check.
    if any(unicodedata.category(c) == "Cs" for c in value):
        raise BadInput(f"{name} isn't valid text")
    if required and not value:
        raise BadInput(f"{name} is needed")
    if len(value) > most:
        raise BadInput(f"{name} is longer than {most} characters")
    return value


def clean_song(doc, partial_day=False):
    if not isinstance(doc, dict):
        raise BadInput("body must be an object")
    out = {"title": clean_text(doc, "title", MAX_TITLE, True), "artists": clean_text(doc, "artists", MAX_ARTISTS, True)}
    genre = parse_genre(doc.get("genre")) if isinstance(doc.get("genre"), str) else ""
    if not genre:
        raise BadInput("genre must be one of " + ", ".join(GENRES))
    out["genre"] = genre
    day = doc.get("day")
    if day is None and partial_day:
        out["day"] = None
    elif isinstance(day, bool) or not isinstance(day, int) or not -100000 < day < 1000000:
        raise BadInput("day must be a whole number")
    else:
        out["day"] = day
    return out


def clean_hold(doc):
    if not isinstance(doc, dict):
        raise BadInput("body must be an object")
    genre = doc.get("genre", "")
    if genre not in ("", None):
        genre = parse_genre(genre) if isinstance(genre, str) else ""
        if not genre:
            raise BadInput("genre must be empty or one of " + ", ".join(GENRES))
    return {"title": clean_text(doc, "title", MAX_TITLE, True), "artists": clean_text(doc, "artists", MAX_ARTISTS, False),
            "genre": genre or "", "note": clean_text(doc, "note", MAX_NOTE, False)}


class Handler(BaseHTTPRequestHandler):
    server_version = f"xrnins/{VERSION}"
    sys_version = ""
    protocol_version = "HTTP/1.1"
    # Headers and body go out as two writes. On a kept connection, Nagle's algorithm held the
    # second back until the caller's delayed ACK, 40 ms later: every request after the first.
    disable_nagle_algorithm = True
    timeout = 60
    app = None  # set by serve(): {"store", "login", "poller", "web"}
    served = 0  # requests answered on this connection

    def handle_one_request(self):
        """After the first request, waiting for the next is waiting on a kept-alive connection: a page
        or the laptop app holds an idle one open, and it's closed after `timeout`. One that times out
        with no new request begun has simply ended, so it closes without a word (http.server logged
        "Request timed out" for each, 131 of them on 18 Nov, as xrnhub's own log used to). A timeout
        on the first request, or partway through one, is still logged."""
        if self.served:
            try:
                begun = self.rfile.peek(1)
            except TimeoutError:
                begun = b""
            if not begun:
                self.close_connection = True
                return
        super().handle_one_request()
        self.served += 1

    def parse_request(self):
        self.body_read = False
        if not super().parse_request():
            return False
        if self.command not in ("GET", "HEAD", "OPTIONS") and from_another_site(self.headers):
            self.send(403, "refused: sent from another site's page")
            return False
        return True

    def log_message(self, fmt, *a):
        who = self.headers.get("X-Forwarded-For", self.client_address[0]) if getattr(self, "headers", None) else "-"
        line = f"{who} {fmt % a}"
        sys.stderr.write("".join(c if c.isprintable() else f"\\x{ord(c):02x}" for c in line) + "\n")

    def handle(self):
        # A caller hanging up, mid-upload or between requests, is the network, not a fault here:
        # a page closed, a phone losing its signal. One line says so; socketserver printed some 15
        # lines of traceback for each (118 on 15 and 16 Nov), which xrnhub's log page counts as
        # an error.
        try:
            super().handle()
        except ConnectionError as e:
            self.close_connection = True
            self.log_message("connection dropped: %s", type(e).__name__)

    def route(self):
        path = self.path.partition("?")[0]
        if path == PREFIX or path.startswith(PREFIX + "/"):
            path = path[len(PREFIX):] or "/"
        return path

    def send(self, code, body=b"", ctype="text/plain; charset=utf-8", headers=None, cache="no-store"):
        if isinstance(body, str):
            body = body.encode()
        packs = ctype.startswith(PACKED)
        if packs and len(body) > 1024 and "gzip" in (self.headers.get("Accept-Encoding") or ""):
            body = gzip.compress(body, 6)
            headers = {**(headers or {}), "Content-Encoding": "gzip"}
        self.send_response(code)
        self.send_header("Cache-Control", cache)
        for k, v in BASE_HEADERS.items():
            self.send_header(k, v)
        if code != 304:
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            if packs:
                self.send_header("Vary", "Accept-Encoding")
        for k, v in (headers or {}).items():
            self.send_header(k, v)
        if self.headers.get("Transfer-Encoding") or (
                self.headers.get("Content-Length") not in (None, "0") and not self.body_read):
            # Refused before reading it, or sent chunked, which body() never reads: left in the
            # pipe, it would pass for the next request.
            self.send_header("Connection", "close")
        self.end_headers()
        if self.command != "HEAD" and code != 304:
            self.wfile.write(body)

    def send_json(self, doc, code=200, headers=None):
        self.send(code, json.dumps(doc, ensure_ascii=False, separators=(",", ":")), "application/json; charset=utf-8", headers)

    def body(self):
        try:
            length = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            self.send(400, "bad Content-Length")
            return None
        if length <= 0 or length > MAX_BODY:
            self.send(413, "body missing or too large")
            return None
        raw = self.rfile.read(length)
        if len(raw) < length:
            # The connection closed part way: what came is no record, so it isn't read as one.
            self.close_connection = True
            self.send(400, "the upload stopped short")
            return None
        self.body_read = True
        try:
            return json.loads(raw)
        except (ValueError, RecursionError):  # RecursionError: nested deeper than the parser goes
            self.send(400, "body must be JSON")
            return None

    def owner(self):
        """The signed-in owner, or None once a refusal has been answered. The songs are one person's,
        the first in the users file; anyone else signed in gets 403."""
        login = self.app["login"]
        found = login.check(self)
        if not found.user:
            self.send(found.code, found.text, headers=found.headers)
            return None
        if found.user != next(iter(login.names()), None):
            self.send(403, "these songs are the server owner's")
            return None
        return found.user

    def expected(self):
        """The record version an If-Match names, or None once a 428 has been answered."""
        want = (self.headers.get("If-Match") or "").strip().removeprefix("W/").strip('"')
        if not want.isdigit():
            self.send(428, 'If-Match: "<updated>" required')
            return None
        return int(want)

    def do_HEAD(self):
        self.do_GET()

    def do_GET(self):
        path = self.route()
        if path == "/health":
            return self.send(200, "ok")
        if path in ("/api/data", "/api/status"):
            if not self.owner():
                return None
            store = self.app["store"]
            if path == "/api/status":
                status = dict(self.app["poller"].status) if self.app["poller"] else {"state": "off", "error": "no bot token"}
                if self.app.get("covers"):
                    covers, poller = self.app["covers"]
                    status["covers"] = {"bot": poller.status, "send": covers.view()}
                elif covers_off(self.app.get("coversFolder"), store):
                    status["covers"] = covers_off(self.app.get("coversFolder"), store)
                if self.app.get("youtube"):
                    status["youtube"] = self.app["youtube"].status
                return self.send_json(status)
            keeper = self.app.get("youtube")
            body = json.dumps({"genres": GENRES, "colors": GENRE_COLORS, "nextDay": store.next_day(),
                               "songs": store.songs(), "holds": store.holds(),
                               "playlist": keeper.playlist if keeper else None,
                               "youtube": {str(sid): youtube_view(row) for sid, row in store.youtube().items()}
                               if keeper else {}}, ensure_ascii=False, separators=(",", ":")).encode()
            # The page asks each time it's shown again, and there's seldom anything new.
            tag = {"ETag": '"' + hashlib.sha256(body).hexdigest()[:16] + '"'}
            if self.headers.get("If-None-Match") == tag["ETag"]:
                return self.send(304, headers=tag)
            return self.send(200, body, "application/json; charset=utf-8", tag)
        if path == "/api/video":
            if not self.owner():
                return None
            link = urllib.parse.parse_qs(self.path.partition("?")[2]).get("link", [""])[0]
            video = video_id(link) if len(link) <= 500 else None
            if not video:
                return self.send(400, "that isn't a YouTube video link")
            read = self.app.get("videos", VideoReader()).read(video)
            if read is None:
                return self.send(404, "YouTube has no such video")
            return self.send_json(read)
        if path.startswith("/api/"):
            return self.send(404, "not found")
        return self.serve_web(path)

    def do_POST(self):
        path = self.route()
        if path == "/session":
            # Only a password signs in: a cookie can't be stretched into a new one, and a device token
            # can't become a cookie, which every page here would take for 30 days.
            if not (self.headers.get("Authorization") or "").startswith("Basic "):
                return self.send(401, "login required")
            user = self.owner()
            if not user:
                return None
            cookie = self.app["login"].session_cookie(self.app["login"].make_session(user), SESSION_S)
            return self.send(200, '{"ok":true}', "application/json", {"Set-Cookie": cookie})
        tube = re.fullmatch(r"/api/youtube/([0-9]{1,12})", path)
        move = re.fullmatch(r"/api/holds/([0-9]{1,12})/move", path)
        if path not in ("/api/songs", "/api/holds") and not tube and not move:
            return self.send(404, "not found")
        if not self.owner():
            return None
        doc = self.body()
        if doc is None:
            return None
        store = self.app["store"]
        if tube:
            return self.set_video(int(tube.group(1)), doc)
        if move:
            return self.move_hold(int(move.group(1)), doc)
        try:
            if path == "/api/holds":
                h = clean_hold(doc)
                return self.send_json(store.add_hold(h["title"], h["artists"], h["note"], h["genre"]), 201)
            s = clean_song(doc, partial_day=True)
            from_hold = doc.get("fromHold")
            if from_hold is not None and (isinstance(from_hold, bool) or not isinstance(from_hold, int) or not store.hold(from_hold)):
                raise BadInput("fromHold names no OnHold entry")
            video = doc.get("video")
            if video is not None:
                if not isinstance(video, str) or len(video) > 500 or not video_id(video):
                    raise BadInput("video must be a YouTube video link")
                video = self.app.get("videos", VideoReader()).known(video_id(video))
            artists = canonical_artists(s["artists"], store.songs())
            return self.send_json(store.add_song(s["title"], artists, s["genre"], s["day"], from_hold, video), 201)
        except BadInput as e:
            return self.send(400, str(e))

    def do_PUT(self):
        table, rid = self.record_path()
        if table is None:
            return self.send(404, "not found")
        if not self.owner():
            return None
        expect = self.expected()
        if expect is None:
            return None
        doc = self.body()
        if doc is None:
            return None
        try:
            fields = clean_song(doc) if table == "songs" else clean_hold(doc)
        except BadInput as e:
            return self.send(400, str(e))
        return self.changed(self.app["store"].update(table, rid, fields, expect), table, rid)

    def do_DELETE(self):
        if self.route() == "/session":
            # Emptying the browser's cookie alone left any copy of it signing in for its full 30 days.
            self.app["login"].end_session(self.headers.get("Cookie"))
            return self.send(200, '{"ok":true}', "application/json", {"Set-Cookie": self.app["login"].session_cookie("", 0)})
        table, rid = self.record_path()
        if table is None:
            return self.send(404, "not found")
        if not self.owner():
            return None
        expect = self.expected()
        if expect is None:
            return None
        return self.changed(self.app["store"].delete(table, rid, expect), table, rid)

    def set_video(self, sid, doc):
        """A song's video, set by hand: {"video": "<link>"} puts that one in its place, {"video": ""}
        goes back to searching, {"skip": true} leaves the song out of the playlist."""
        store = self.app["store"]
        if not self.app.get("youtube"):
            return self.send(409, "no YouTube playlist is set up; run youtube-login")
        if store.song(sid) is None:
            return self.send(404, "no such song; it may have been deleted")
        if not isinstance(doc, dict) or set(doc) - {"video", "skip"} or len(doc) != 1:
            return self.send(400, 'send one of {"video": "<link>"}, {"video": ""} or {"skip": true}')
        if "skip" in doc:
            if doc["skip"] is not True:
                return self.send(400, "skip must be true")
            row = store.set_youtube(sid, skip=1, note="")
        elif not isinstance(doc["video"], str) or len(doc["video"]) > 500:
            return self.send(400, "video must be a link")
        elif not doc["video"].strip():
            row = store.set_youtube(sid, manual=0, query="", skip=0, note="")
        else:
            vid = video_id(doc["video"])
            if not vid:
                return self.send(400, "that isn't a YouTube video link")
            row = store.set_youtube(sid, video=vid, name="", channel="", manual=1, skip=0, note="")
        store.dirty.set()
        return self.send_json(youtube_view(row))

    def move_hold(self, hid, doc):
        """{"before": <id>} or {"after": <id>}: the hold dragged to its new place; the list as it is now."""
        if not isinstance(doc, dict) or len(doc) != 1 or not set(doc) <= {"before", "after"}:
            return self.send(400, 'send {"before": <id>} or {"after": <id>}')
        (side, other), = doc.items()
        if isinstance(other, bool) or not isinstance(other, int):
            return self.send(400, f"{side} must be an OnHold entry's id")
        order = self.app["store"].move_hold(hid, **{side: other})
        if order is None:
            return self.send(404, "no such OnHold entry; it may have been deleted")
        return self.send_json({"holds": order})

    def changed(self, result, table, rid):
        store = self.app["store"]
        if result is None:
            return self.send(404, "no such record; it may have been deleted")
        if result is False:
            current = store.song(rid) if table == "songs" else store.hold(rid)
            return self.send_json({"error": "changed since you read it", "current": current}, 412)
        return self.send_json(result if isinstance(result, dict) else {"ok": True})

    def record_path(self):
        m = re.fullmatch(r"/api/(songs|holds)/([0-9]{1,12})", self.route())
        return (m.group(1), int(m.group(2))) if m else (None, None)

    def serve_web(self, path):
        name = "index.html" if path in ("", "/") else path.lstrip("/")
        ctype = WEB_TYPES.get(os.path.splitext(name)[1])
        full = os.path.join(self.app["web"], name)
        if not WEB_NAME.fullmatch(name) or ctype is None or not os.path.isfile(full):
            return self.send(404, "not found")
        with open(full, "rb") as f:
            data = f.read()
        tag = '"' + hashlib.sha256(data).hexdigest()[:16] + '"'
        if self.headers.get("If-None-Match") == tag:
            return self.send(304, headers={"ETag": tag}, cache="no-cache")
        return self.send(200, data, ctype, {"ETag": tag}, cache="no-cache")


# ---- the command line ------------------------------------------------------------------------------

def read_config(path):
    try:
        with open(os.path.expanduser(path), encoding="utf-8") as f:
            doc = json.load(f)
    except OSError:
        return {}
    except ValueError:
        raise SystemExit(f"{path} isn't JSON") from None
    return doc if isinstance(doc, dict) else {}


def need_token(config_path, covers=False):
    conf = read_config(config_path)
    if covers:
        conf = conf.get("covers") if isinstance(conf.get("covers"), dict) else {}
    token = str(conf.get("token") or "").strip()
    if not token and covers:
        raise SystemExit(f'no "covers" bot in {config_path}; it holds {{..., "covers": {{"token": "...", "chat": "..."}}}}')
    if not token:
        raise SystemExit(f'no bot token in {config_path}; it holds {{"token": "...", "chat": "..."}}')
    return token, str(conf.get("chat") or "").strip()


def checked_bot(token, chat):
    """The token and chat a setup command was given, stripped, or SystemExit saying what's wrong
    with them. The chat is the number Telegram gives it: a "<your chat id>" pasted where it goes
    made the song bot ignore every message for three days."""
    token, chat = token.strip(), chat.strip()
    if not token:
        raise SystemExit("No token; nothing was written.")
    if not CHAT_ID.fullmatch(chat):
        raise SystemExit("The chat id is a number, such as 123456789 (a group's starts with -); nothing was written.")
    return token, chat


def set_song_bot(config_path, token, chat):
    """Puts the song bot's token and chat in bot.json, keeping the Daily Story Bot's."""
    token, chat = checked_bot(token, chat)
    path = os.path.expanduser(config_path)
    conf = read_config(path)
    covers = conf.get("covers") if isinstance(conf.get("covers"), dict) else {}
    if token == str(covers.get("token") or "").strip():
        raise SystemExit("That's the Daily Story Bot's token; the song bot has one of its own. Nothing was written.")
    conf["token"], conf["chat"] = token, chat
    write_config(path, conf)


def set_covers_bot(config_path, token, chat):
    """Puts the Daily Story Bot's token and chat under "covers" in bot.json, keeping the rest."""
    token, chat = checked_bot(token, chat)
    path = os.path.expanduser(config_path)
    conf = read_config(path)
    if token == str(conf.get("token") or "").strip():
        raise SystemExit("That's the song bot's token; the Daily Story Bot has one of its own. Nothing was written.")
    conf["covers"] = {"token": token, "chat": chat}
    write_config(path, conf)


def write_config(path, conf):
    """bot.json, whole, readable only by its owner: written beside it and moved in place."""
    tmp = f"{path}.{os.getpid()}.tmp"
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        json.dump(conf, f, ensure_ascii=False)
        f.write("\n")
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, path)


def start_covers(store, conf, data, song_token):
    """The Daily Story Bot, when bot.json has a "covers" bot: its 2am sends and its poller, each in
    a thread. None when there's none."""
    section = conf.get("covers") if isinstance(conf.get("covers"), dict) else {}
    token = str(section.get("token") or "").strip()
    if not token:
        return None
    if token == song_token:
        # One token polled twice is two copies of one bot, each told by Telegram the other is running.
        log('covers: the "covers" token is the song bot\'s; the Daily Story Bot has a token of its own')
        return None
    covers = Covers(store, Telegram(token), section.get("chat"), os.path.join(data, "covers"))
    covers.first_start()
    poller = covers_poller(store, covers)
    threading.Thread(target=covers.run, daemon=True).start()
    threading.Thread(target=poller.run, daemon=True).start()
    return covers, poller


class Server(ThreadingHTTPServer):
    daemon_threads = True
    # Five, the default, is fewer than the files a page asks for together: the rest waited a second
    # for their next try, or were cut off.
    request_queue_size = 128


def serve(args):
    store = Store(os.path.expanduser(args.data))
    conf = read_config(args.config)
    token = str(conf.get("token") or "").strip()
    poller = None
    if token:
        poller = Poller(store, Bot(store, Telegram(token), conf.get("chat")))
        threading.Thread(target=poller.run, daemon=True).start()
        threading.Thread(target=Reminder(store, poller.bot).run, daemon=True).start()
    else:
        log(f"no bot token in {args.config}: the page runs, the bot doesn't")
    keeper = start_youtube(store, conf)
    videos = VideoReader(keeper)
    if poller:
        poller.bot.videos = videos
    Handler.app = {"store": store, "login": Login(os.path.expanduser(args.users)), "poller": poller,
                   "covers": start_covers(store, conf, os.path.expanduser(args.data), token),
                   "youtube": keeper, "videos": videos, "web": os.path.expanduser(args.web),
                   "coversFolder": os.path.join(os.path.expanduser(args.data), "covers")}
    srv = Server((args.host, args.port), Handler)
    log(f"xrnins on http://{args.host}:{args.port}, data in {store.path}")
    srv.serve_forever()


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    here = os.path.dirname(os.path.abspath(__file__))
    if argv[:1] == ["import"]:
        p = argparse.ArgumentParser(prog="xrnins.py import")
        p.add_argument("file")
        p.add_argument("--data", required=True)
        p.add_argument("--replace", action="store_true", help="drop what's there first")
        a = p.parse_args(argv[1:])
        r = import_xlsx(Store(os.path.expanduser(a.data)), a.file, a.replace)
        print(f"Imported {r['songs']} songs and {r['holds']} OnHold entries.")
        if r["videos"] or r["videosOut"]:
            print(f"Videos: {r['videos']} kept with their songs, {r['videosOut']} of songs no longer there to come out of the playlist.")
        if r["oddGenre"] or r["noDay"]:
            print(f"Of the songs, {r['oddGenre']} have a genre the bot doesn't know and {r['noDay']} have no day; "
                  "they're kept, and the page shows them.")
        return
    if argv[:1] in (["check"], ["webhook-off"]):
        p = argparse.ArgumentParser(prog=f"xrnins.py {argv[0]}")
        p.add_argument("--config", required=True)
        p.add_argument("--covers", action="store_true", help='the Daily Story Bot ("covers" in bot.json), not the song bot')
        p.add_argument("--data", help="with check --covers: where the covers folder is, to say how far they go")
        a = p.parse_args(argv[1:])
        token, chat = need_token(a.config, a.covers)
        tg = Telegram(token)
        if argv[0] == "check":
            me = tg.call("getMe") or {}
            hook = (tg.call("getWebhookInfo") or {}).get("result") or {}
            if not me.get("ok"):
                raise SystemExit(f"Telegram refused the token: {me.get('description', 'no answer')}")
            url = (hook.get("url") or "").partition("?")[0]  # the rest is the script's key
            fault = Chat(chat, 'under "covers" in bot.json' if a.covers else "in bot.json", "").fault()
            who = f"no one: {fault}; `xrnins.py {'covers-bot' if a.covers else 'song-bot'}` sets it" if fault else chat
            print(f"Bot: @{me['result'].get('username')} · answers {who}")
            if url:
                print(f"Messages go to: {url} (the Apps Script) · {hook.get('pending_update_count', 0)} waiting")
            else:
                print("Messages go to: whoever asks, which is this server")
            if a.covers:
                zone = load_zone(COVER_ZONE)
                if zone is None:
                    print(f"Time zone: Python has no data for {COVER_ZONE}, so no cover goes out (pip install tzdata)")
                elif a.data:
                    today = cover_day(datetime.datetime.now(zone).date())
                    print(covers_summary(os.path.join(os.path.expanduser(a.data), "covers"), today))
            return
        r = tg.call("deleteWebhook", {"drop_pending_updates": False}) or {}
        if not r.get("ok"):
            raise SystemExit(f"Telegram didn't take it: {r.get('description', 'no answer')}")
        tg.call("setMyCommands", {"commands": COVER_COMMANDS if a.covers else COMMANDS})
        print("Done: Telegram stops posting to the Apps Script, and the bot here picks messages up within a minute.")
        return
    if argv[:1] == ["song-bot"]:
        p = argparse.ArgumentParser(prog="xrnins.py song-bot",
                                    description="asks for the song bot's token and chat, and puts them in bot.json")
        p.add_argument("--config", required=True)
        a = p.parse_args(argv[1:])
        os.makedirs(os.path.dirname(os.path.abspath(os.path.expanduser(a.config))), mode=0o700, exist_ok=True)
        set_song_bot(a.config, getpass.getpass("Song bot token: "), input("Chat id: "))
        print(f"Written in {a.config}. Restart xrnins to start the bot.")
        return
    if argv[:1] == ["covers-bot"]:
        p = argparse.ArgumentParser(prog="xrnins.py covers-bot",
                                    description="asks for the Daily Story Bot's token and chat, and puts them in bot.json")
        p.add_argument("--config", required=True)
        a = p.parse_args(argv[1:])
        set_covers_bot(a.config, getpass.getpass("Daily Story Bot token: "), input("Chat id: "))
        print(f'Written under "covers" in {a.config}. Restart xrnins to start the bot.')
        return
    if argv[:1] == ["youtube-login"]:
        p = argparse.ArgumentParser(prog="xrnins.py youtube-login",
                                    description="signs in to YouTube and picks the playlist the songs go in")
        p.add_argument("--config", required=True)
        a = p.parse_args(argv[1:])
        youtube_login(a.config)
        return
    if argv[:1] == ["covers"]:
        p = argparse.ArgumentParser(prog="xrnins.py covers", description="add covers: Day_<n>.png files, from a zip or a folder")
        p.add_argument("source", help="a zip (as Drive downloads a folder) or a folder")
        p.add_argument("--data", required=True)
        a = p.parse_args(argv[1:])
        folder = os.path.join(os.path.expanduser(a.data), "covers")
        r = add_covers(folder, a.source)
        print(f"Added {r['added']} covers, replaced {r['replaced']}." +
              (f" Skipped {len(r['skipped'])}: {', '.join(r['skipped'][:5])}{' …' if len(r['skipped']) > 5 else ''}" if r["skipped"] else ""))
        zone = load_zone(COVER_ZONE)
        if zone is not None:
            print(covers_summary(folder, cover_day(datetime.datetime.now(zone).date())))
        return
    p = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    p.add_argument("--version", action="version", version=f"xrnins {VERSION}")
    p.add_argument("--host", default="127.0.0.1")
    p.add_argument("--port", type=int, default=5239)
    p.add_argument("--data", required=True, help="where xrnins.sqlite lives")
    p.add_argument("--users", required=True, help="htpasswd file with bcrypt hashes, shared with the sync servers")
    p.add_argument("--config", required=True, help='bot.json: {"token": ..., "chat": ...}')
    p.add_argument("--web", default=os.path.join(here, "web"))
    serve(p.parse_args(argv))


if __name__ == "__main__":
    main()
