"""xrnins: the bot against a fake Telegram, the sheet import, and the page's API over HTTP.

Every song and name here is made up. Run: python3 -m unittest test_xrnins (from server/).
"""
import base64
import concurrent.futures
import datetime
import email.parser
import email.policy
import gzip
import hashlib
import html
import http.client
import io
import json
import os
import random
import re
import shutil
import socket
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import urllib.parse
import zipfile
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest import mock

import xrnins as x

CHAT, USER = "100", 7


class FakeTelegram:
    def __init__(self):
        self.calls = []
        self.updates = []
        self.answers = {}  # method -> what Telegram says to it (None: it couldn't be reached)
        self.lost = "ConnectionResetError: [Errno 104] Connection reset by peer"  # why a poll didn't reach it

    def call(self, method, payload=None, timeout=15):
        self.calls.append((method, payload or {}))
        if method == "getUpdates":
            return self.updates.pop(0) if self.updates else {"ok": True, "result": []}
        return self.answers.get(method, {"ok": True, "result": {}})

    def upload(self, method, fields, name, filename, content, timeout=60):
        self.calls.append((method, {**fields, name: (filename, content)}))
        return self.answers.get(method, {"ok": True, "result": {}})

    def sent(self, method=None):
        return [p for m, p in self.calls if method is None or m == method]

    def last_text(self):
        for m, p in reversed(self.calls):
            if "text" in p and m != "answerCallbackQuery":
                return p["text"]
        return None

    def last_buttons(self):
        for m, p in reversed(self.calls):
            if "reply_markup" in p:
                return [b["callback_data"] for row in p["reply_markup"]["inline_keyboard"] for b in row]
        return []

    def toasts(self):
        return [p["text"] for m, p in self.calls if m == "answerCallbackQuery"]


class CutShort:
    """What urlopen gives back when the connection drops part way through the answer."""
    status = 200

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def read(self):
        raise http.client.IncompleteRead(b'{"ok": tr', 90)


class Base(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.mkdtemp(prefix="xrnins-")
        self.addCleanup(shutil.rmtree, self.folder)
        self.store = x.Store(os.path.join(self.folder, "data"))
        self.tg = FakeTelegram()
        self.bot = x.Bot(self.store, self.tg, CHAT)
        self.next_id = 0

    def say(self, text, chat=CHAT):
        self.next_id += 1
        self.bot.handle({"update_id": self.next_id, "message": {"message_id": self.next_id, "chat": {"id": int(chat)},
                                                                "from": {"id": USER}, "text": text}})

    def tap(self, data, chat=CHAT, msg=500):
        self.next_id += 1
        self.bot.handle({"update_id": self.next_id, "callback_query": {
            "id": f"cb{self.next_id}", "data": data, "from": {"id": USER},
            "message": {"message_id": msg, "chat": {"id": int(chat)}}}})

    def song(self, title, artists, genre="VPOP", day=None):
        return self.store.add_song(title, artists, genre, day)

    def titles(self):
        return [s["title"] for s in self.store.songs()]


class Adding(Base):
    def test_three_lines_add_a_song_on_the_next_day(self):
        self.song("Old Song", "Someone", day=4)
        self.say("Paper Lanterns\nThe Made Up Band\nj-pop")
        added = self.store.songs()[-1]
        self.assertEqual((added["title"], added["artists"], added["genre"], added["day"]),
                         ("Paper Lanterns", "The Made Up Band", "JPOP", 5))
        self.assertIn("✅ Đã thêm bài mới", self.tg.last_text())
        self.assertIn("📅 Day 5 | JPOP", self.tg.last_text())
        self.assertEqual(self.tg.last_buttons(), ["undo_" + x.ref_of(added)])

    def test_two_lines_ask_for_the_genre_then_a_tap_adds_it(self):
        self.say("Night Bus\nAlex Example")
        self.assertIn("Chọn Genre:", self.tg.last_text())
        self.assertIn("add_INST", self.tg.last_buttons())
        self.tap("add_INST")
        self.assertEqual(self.titles(), ["Night Bus"])
        self.assertEqual(self.store.songs()[0]["genre"], "INST")
        self.assertIsNone(self.store.get_state(str(USER)))
        self.tap("add_INST")  # the same button again: the moment has passed
        self.assertEqual(self.tg.toasts()[-1], x.EXPIRED)
        self.assertEqual(len(self.store.songs()), 1)

    def test_one_line_asks_for_the_artist_first(self):
        self.say("Lonely Title")
        self.assertIn("Nhập Artist(s) cho", self.tg.last_text())
        self.say("Some Singer")
        self.assertIn("Chọn Genre:", self.tg.last_text())
        self.tap("add_USUK")
        self.assertEqual(self.store.songs()[0]["artists"], "Some Singer")

    def test_a_question_left_unanswered_for_an_hour_lapses(self):
        # Days after "Artist(s)?" went unanswered, a whole new song became that old title's artist.
        self.say("Lonely Title")
        later = x.now_ms() + (x.WAIT_KEEP_S + 5) * 1000
        with mock.patch.object(x, "now_ms", return_value=later):
            self.say("Fresh Song\nSomeone\nvpop")
        self.assertEqual(self.titles(), ["Fresh Song"])
        self.store.clear_state(str(USER))
        self.say("/hold")
        with mock.patch.object(x, "now_ms", return_value=x.now_ms() + (x.WAIT_KEEP_S + 5) * 1000):
            self.say("Another\nSomeone\nkpop")
        self.assertEqual((self.titles()[-1], self.store.holds()), ("Another", []))

    def test_a_likely_duplicate_asks_first_and_can_be_added_anyway(self):
        self.song("Đường Về Nhà", "Ca Sĩ Mẫu")
        self.say("Duong ve nha\nca si mau\nvpop")
        self.assertIn("⚠️ Bài này có vẻ đã tồn tại", self.tg.last_text())
        self.assertEqual(len(self.store.songs()), 1)
        self.tap("force_add")
        self.assertEqual(len(self.store.songs()), 2)

    def test_a_different_number_is_a_different_song(self):
        self.song("Journey Part 1", "Alex Example")
        self.say("Journey Part 2\nAlex Example\nmisc")
        self.assertEqual(len(self.store.songs()), 2)

    def test_an_artist_takes_the_spelling_already_used(self):
        self.song("First", "VSTRA, Ca Sĩ Mẫu")
        self.song("Second", "VSTRA")
        self.say("Third\nvstra\nkpop")
        self.assertEqual(self.store.songs()[-1]["artists"], "VSTRA")
        self.assertIn("bạn nhập: vstra", self.tg.last_text())

    def test_undo_removes_it_and_a_stale_button_finds_nothing(self):
        self.say("Gone Soon\nSomeone\nmisc")
        undo = self.tg.last_buttons()[0]
        self.tap(undo)
        self.assertEqual(self.titles(), [])
        self.assertIn("🗑️ Đã hoàn tác", self.tg.last_text())
        self.tap(undo)
        self.assertIn("Không tìm thấy", self.tg.toasts()[-1])

    def test_a_button_for_a_song_since_renamed_does_nothing(self):
        self.say("Before\nSomeone\nmisc")
        undo = self.tg.last_buttons()[0]
        s = self.store.songs()[0]
        self.store.update("songs", s["id"], {"title": "After"})
        self.tap(undo)
        self.assertEqual(self.titles(), ["After"])

    def test_a_mistyped_command_isnt_added_as_a_song(self):
        self.say("/serch something")
        self.assertEqual(self.titles(), [])
        self.assertIn("Không có lệnh này", self.tg.last_text())

    def test_a_command_that_only_starts_like_a_real_one_is_unknown(self):
        # "/adds Em" passed startswith("/add"), missed the ^/add\b strip, and became a title.
        for text in ("/adds Em", "/holdx Rain", "/searching day 2", "/statsx", "/cancelled"):
            self.say(text)
            self.assertIn("Không có lệnh này", self.tg.last_text(), text)
        self.assertEqual((self.titles(), self.store.holds(), self.store.get_state(str(USER))), ([], [], None))
        self.say("/ADD Night Bus\nAlex Example\nvpop")  # a real one, any case
        self.say("/Hold\nLater")
        self.assertEqual((self.titles(), [h["title"] for h in self.store.holds()]), (["Night Bus"], ["Later"]))

    def test_html_in_a_title_is_escaped(self):
        self.say("<b>&Co</b>\nA & B\nmisc")
        self.assertIn("&lt;b&gt;&amp;Co&lt;/b&gt;", self.tg.last_text())

    def test_a_line_longer_than_the_page_takes_is_refused(self):
        # A pasted paragraph became a title the page's Fix couldn't save, and its reply passed
        # Telegram's limit, so nothing was said at all.
        self.say("x" * 201 + "\nSomeone\nvpop")
        self.assertEqual(self.titles(), [])
        self.assertEqual(self.tg.last_text(), f"⚠️ Tên bài dài hơn {x.MAX_TITLE} ký tự.")
        self.say("Fine\n" + "a" * 301)
        self.assertIn(f"Artist dài hơn {x.MAX_ARTISTS}", self.tg.last_text())
        self.assertIsNone(self.store.get_state(str(USER)))
        self.say("Lonely Title")
        self.say("a" * 301)  # the answer to "Artist(s)?"
        self.assertIn(f"Artist dài hơn {x.MAX_ARTISTS}", self.tg.last_text())
        self.assertEqual(self.store.get_state(str(USER))["step"], "await_artist")
        self.say("/cancel")
        self.say("x" * 200 + "\nSomeone\nvpop")
        self.assertEqual(self.titles(), ["x" * 200])

    def test_a_hold_longer_than_the_page_takes_is_refused(self):
        self.say("/hold Later\nSomeone\n" + "n" * 1001)
        self.assertEqual(self.store.holds(), [])
        self.assertEqual(self.tg.last_text(), f"⚠️ Ghi chú dài hơn {x.MAX_NOTE} ký tự.")


class TelegramAnswers(unittest.TestCase):
    def refusal(self, method):
        body = json.dumps({"ok": False, "error_code": 400, "description": "Bad Request: message is too long"}).encode()
        err = x.urllib.error.HTTPError("https://api.telegram.org/", 400, "Bad Request", {}, None)
        err.read = lambda: body
        with mock.patch.object(x.urllib.request, "urlopen", side_effect=err), mock.patch.object(x, "log") as logged:
            answer = x.Telegram("token").call(method, {"chat_id": 1, "text": "hi"})
        return answer, [c.args[0] for c in logged.call_args_list]

    def test_a_refusal_is_logged_with_the_method_and_why(self):
        answer, lines = self.refusal("sendMessage")
        self.assertFalse(answer["ok"])
        self.assertEqual(lines, ["telegram sendMessage refused: 400: Bad Request: message is too long"])

    def test_a_refused_poll_is_left_to_the_poller(self):
        # The poller notes it once per change; logging every 30 s retry would bury everything else.
        self.assertEqual(self.refusal("getUpdates")[1], [])

    def test_a_poll_that_didnt_reach_telegram_is_left_to_the_poller_too(self):
        # A connection reset as it opened, about once an hour for each bot, wrote a "telegram
        # getUpdates: URLError" line that the next try made nothing of.
        reset = x.urllib.error.URLError(ConnectionResetError(104, "Connection reset by peer"))
        tg = x.Telegram("token")
        with mock.patch.object(x.urllib.request, "urlopen", side_effect=reset), mock.patch.object(x, "log") as logged:
            self.assertIsNone(tg.call("getUpdates", {}))
            self.assertEqual(logged.call_args_list, [])
            self.assertIn("Connection reset by peer", tg.lost)  # kept for the poller to say, if it lasts
            self.assertIsNone(tg.call("sendMessage", {}))  # a reply that never went is said at once
        self.assertIn("telegram sendMessage: URLError", logged.call_args_list[0].args[0])

    def test_an_answer_cut_short_is_no_answer(self):
        # A connection dropped part way through Telegram's answer raised http.client's
        # IncompleteRead, which isn't an OSError, so nothing caught it: a reply to a song ended as
        # "❌ CRASH LOG" in the chat, and a poll as the bot's "error" state.
        with mock.patch.object(x.urllib.request, "urlopen", return_value=CutShort()), mock.patch.object(x, "log") as logged:
            self.assertIsNone(x.Telegram("123:abc").call("sendMessage", {"chat_id": 1, "text": "hi"}))
        self.assertEqual([c.args[0] for c in logged.call_args_list],
                         ["telegram sendMessage: IncompleteRead: IncompleteRead(9 bytes read, 90 more expected)"])

    def test_a_refusal_cut_short_is_still_a_refusal(self):
        # The connection dropping while a 502's page was read raised out of the call: the song had
        # been added, and the chat got "❌ CRASH LOG" in place of its Undo button.
        for cut in (ConnectionResetError(104, "Connection reset by peer"), TimeoutError("timed out"),
                    http.client.IncompleteRead(b"<html>", 90)):
            err = x.urllib.error.HTTPError("https://api.telegram.org/", 502, "Bad Gateway", {}, None)
            err.read = mock.Mock(side_effect=cut)
            with mock.patch.object(x.urllib.request, "urlopen", side_effect=err), mock.patch.object(x, "log"):
                answer = x.Telegram("123:abc").call("sendMessage", {"chat_id": 1, "text": "hi"})
            self.assertEqual((answer["ok"], answer["error_code"]), (False, 502), cut)

    def test_the_token_never_reaches_the_log_or_the_status(self):
        # http.client refuses a URL with a space in it and says the URL in its refusal, token and
        # all; the poller wrote that to the log and to /api/status, which the page shows.
        folder = tempfile.mkdtemp(prefix="xrnins-")
        self.addCleanup(shutil.rmtree, folder)
        store = x.Store(folder)
        self.addCleanup(store.db.close)
        tg = x.Telegram("123:abc def")
        tg.base = "http://127.0.0.1:9"  # never reached: the URL is refused before anything connects
        with mock.patch.object(x, "log") as logged:
            poller = x.Poller(store, x.Bot(store, tg, CHAT))
            at = [0.0]
            poller.clock = lambda: at[0]
            poller.once()
            at[0] = 600.0
            poller.once()
        said = json.dumps([c.args[0] for c in logged.call_args_list] + [poller.status])
        self.assertIn("InvalidURL", said)
        self.assertNotIn("abc def", said)
        self.assertEqual(poller.status["state"], "unreachable")


class Holding(Base):
    def test_hold_then_add_it_and_clear_only_the_closest_hold(self):
        self.say("/hold\n")
        self.say("Rainy Window\nAlex Example\nfind the cover")
        self.store.add_hold("Rainy Windows", "", "")
        holds = self.store.holds()
        self.assertEqual(len(holds), 2)
        self.say("Rainy Window\nAlex Example\nusuk")
        self.assertIn("đang nằm trong OnHold", self.tg.last_text())
        unhold = self.tg.last_buttons()[1]
        self.assertTrue(unhold.startswith("unhold_"))
        self.tap(unhold)
        self.assertEqual([h["title"] for h in self.store.holds()], ["Rainy Windows"])
        self.assertIn("Đã dọn dẹp khỏi OnHold", self.tg.last_text())

    def test_holding_a_song_already_added_asks_first(self):
        self.song("Kept", "Someone", day=9)
        self.say("/hold Kept")
        self.assertIn("đã có trong Songs (Day 9 | VPOP)", self.tg.last_text())
        self.assertEqual(self.store.holds(), [])
        self.tap("force_hold")
        self.assertEqual(len(self.store.holds()), 1)

    def test_the_onhold_list_pages_deletes_with_a_confirmation_and_adds(self):
        for i in range(10):
            self.store.add_hold(f"Held {i}", "Someone" if i else "", "")
        self.tap("stats_onhold")
        self.assertIn("OnHold List (10 bài) — Trang 1/2", self.tg.last_text())
        self.assertIn("holdp_1", self.tg.last_buttons())
        first = x.ref_of(self.store.holds()[0])
        self.tap(f"hdel_0_{first}")
        self.assertIn("Bấm ✅ để xác nhận", self.tg.last_text())
        self.tap(f"hdelok_0_{first}")
        self.assertEqual(len(self.store.holds()), 9)
        self.assertIn("Đã xoá khỏi OnHold: Held 0", self.tg.toasts()[-1])
        self.tap(f"hdelok_0_{first}")  # gone already
        self.assertIn("đã thay đổi", self.tg.toasts()[-1])
        self.tap(f"hadd_0_{x.ref_of(self.store.holds()[0])}")
        self.assertIn("Chọn Genre:", self.tg.last_text())


    def test_a_held_song_with_its_genre_is_added_at_once(self):
        self.store.add_hold("Paper Lanterns", "Mai Linh", "", "VPOP")
        self.store.add_hold("Low Tide", "", "", "USUK")
        self.tap("stats_onhold")
        self.assertIn("👤 Mai Linh | VPOP", self.tg.last_text())
        self.tap(f"hadd_0_{x.ref_of(self.store.holds()[0])}")
        self.assertEqual([(s["title"], s["genre"]) for s in self.store.songs()], [("Paper Lanterns", "VPOP")])
        self.assertIn("unhold_", " ".join(self.tg.last_buttons()))
        self.tap(f"hadd_0_{x.ref_of(self.store.holds()[1])}")  # no artist yet: asked for, as before
        self.assertIn("Nhập Artist(s)", self.tg.last_text())


class OldHolds(unittest.TestCase):
    def test_holds_from_before_genres_keep_their_order(self):
        folder = tempfile.mkdtemp(prefix="xrnins-")
        self.addCleanup(shutil.rmtree, folder)
        os.makedirs(os.path.join(folder, "data"))
        db = sqlite3.connect(os.path.join(folder, "data", "xrnins.sqlite"))
        db.execute("CREATE TABLE holds(id INTEGER PRIMARY KEY AUTOINCREMENT, title TEXT NOT NULL, artists TEXT NOT NULL DEFAULT '', "
                   "note TEXT NOT NULL DEFAULT '', added INTEGER, updated INTEGER NOT NULL)")
        db.executemany("INSERT INTO holds(id, title, updated) VALUES(?,?,1)", [(7, "Seven"), (3, "Three")])
        db.commit()
        db.close()
        store = x.Store(os.path.join(folder, "data"))
        store.add_hold("New", "", "")
        self.assertEqual([(h["title"], h["genre"]) for h in store.holds()], [("Three", ""), ("Seven", ""), ("New", "")])
        store.db.close()
        self.assertEqual([h["title"] for h in x.Store(os.path.join(folder, "data")).holds()], ["Three", "Seven", "New"])


class Searching(Base):
    def setUp(self):
        super().setUp()
        self.song("Em Của Ngày Hôm Qua", "Ca Sĩ Mẫu", "VPOP", 1)
        self.song("Remember Me", "Alex Example", "USUK", 2)
        self.song("Blue Hour", "Ca Sĩ Mẫu, Alex Example", "INST", 3)

    def test_a_word_matches_whole_words_only(self):
        self.say("/search em")
        text = self.tg.last_text()
        self.assertIn("Em Của Ngày Hôm Qua", text)
        self.assertNotIn("Remember Me", text)

    def test_by_artist_by_day_and_by_genre(self):
        self.say("/search ca si mau")
        self.assertIn("Blue Hour", self.tg.last_text())
        self.say("/search day 2")
        self.assertIn("Remember Me", self.tg.last_text())
        self.assertNotIn("%", self.tg.last_text())
        self.say("/search instrumental")
        self.assertIn("Blue Hour", self.tg.last_text())

    def test_the_bots_name_after_a_command_is_ignored(self):
        self.say("/search@example_song_bot remember")
        self.assertIn("Remember Me", self.tg.last_text())

    def test_pages_turn_while_the_search_is_kept(self):
        for i in range(8):
            self.song(f"Mau Song {i}", "Ca Sĩ Mẫu", "VPOP", 10 + i)
        self.say("/search vpop")
        self.assertIn("(Trang 1/2)", self.tg.last_text())
        turn = self.tg.last_buttons()[0]
        self.tap(turn)
        self.assertIn("(Trang 2/2)", self.tg.last_text())
        with mock.patch.object(x, "now_ms", return_value=x.now_ms() + (x.SEARCH_KEEP_S + 5) * 1000):
            self.tap(turn)
        self.assertIn("đã hết hạn", self.tg.last_text())

    def test_a_second_search_reads_no_title_again(self):
        # Each song's title and artists, and the words searched for, were folded again for every
        # song at every search, page turn and duplicate check.
        for n in range(20):
            self.song(f"Mưa Đêm {n}", f"Ánh {n % 5}")
        self.say("/search mưa đêm")
        first = self.tg.last_text()
        real = x.unicodedata.normalize
        with mock.patch.object(x.unicodedata, "normalize", side_effect=real) as folded:
            self.say("/search mưa đêm")
        self.assertEqual(self.tg.last_text(), first)
        self.assertEqual(folded.call_count, 0)

    def test_the_edits_between_two_strings_are_counted_as_the_script_did(self):
        def cell_by_cell(a, b):
            row = list(range(len(a) + 1))
            for i, y in enumerate(b, 1):
                was, row[0] = row[0], i
                for j, z in enumerate(a, 1):
                    was, row[j] = row[j], min(row[j] + 1, row[j - 1] + 1, was + (y != z))
            return row[-1]

        rand = random.Random(5)
        made = [("", ""), ("", "abc"), ("abc", ""), ("kitten", "sitting"), ("mua dem", "mua ngam dem")]
        for letters, longest in (("ab", 8), ("abcde ", 25), ("夜さđăab", 90)):
            for _ in range(150):
                a = "".join(rand.choice(letters) for _ in range(rand.randint(0, longest)))
                cut = rand.randint(0, len(a))
                made.append((a, rand.choice((a[:cut] + rand.choice(letters) + a[cut + 1:], a[cut:] + a[:cut]))))
        for a, b in made:
            self.assertEqual(x.levenshtein(a, b), cell_by_cell(a, b), (a, b))

    def test_every_answer_fits_in_one_telegram_message(self):
        # Telegram refuses a message over 4,096 characters, and the chat hears nothing. The OnHold
        # list cut each note to 100; the search listed them whole, five a page, each up to 1,000.
        for i in range(5):
            self.store.add_hold(f"Paper Lanterns {i + 1}", "Alex Example", "n" * x.MAX_NOTE)
        self.say("/search paper lanterns")
        shown = html.unescape(re.sub(r"<[^>]+>", "", self.tg.last_text()))
        self.assertIn("Paper Lanterns 1", shown)
        self.assertLessEqual(len(shown), 4096)
        # The longest search a message can hold, which finds nothing, said back whole.
        self.say("/search " + "q" * (4096 - len("/search ")))
        shown = html.unescape(re.sub(r"<[^>]+>", "", self.tg.last_text()))
        self.assertIn("Không tìm thấy", shown)
        self.assertLessEqual(len(shown), 4096)


class Stats(Base):
    def test_the_header_and_leaderboards(self):
        for i in range(7):
            self.song(f"V{i}", "Ca Sĩ Mẫu", "VPOP", i + 1)
        self.song("Last", "Alex Example, Ca Sĩ Mẫu", "JPOP", 8)
        self.store.add_hold("Waiting", "", "")
        self.say("/stats")
        self.assertIn("🎵 8 bài · 🔖 1 OnHold", self.tg.last_text())
        self.assertIn("Day 8: <b>Last</b>", self.tg.last_text())
        self.tap("stats_genre")
        # 1 of 8 is 12.5%: JavaScript's Math.round makes it 13, Python's round() would say 12.
        self.assertIn("2. JPOP       1 bài  13% ███", self.tg.last_text())
        self.tap("stats_artist")
        self.assertIn("1. Ca Sĩ Mẫu\n    ████████ 8 bài", self.tg.last_text())
        self.tap("statg_JPOP")
        self.assertIn("Artist Leaderboard — JPOP", self.tg.last_text())


class FakeOEmbed:
    """YouTube's oEmbed as VideoReader asks it: {video: (status, answer)}, 200 with the video's name and
    channel by default, and every video asked about written down."""

    def __init__(self, **answers):
        self.answers = answers  # video -> (status, doc)
        self.names = {}  # video -> (name, channel)
        self.asked = []

    def __call__(self, method, url, form=None, body=None, headers=None, timeout=30):
        assert method == "GET" and url.startswith(x.YT_OEMBED + "?"), url
        video = x.video_id(urllib.parse.parse_qs(url.partition("?")[2])["url"][0])
        self.asked.append(video)
        if video in self.answers:
            return self.answers[video]
        if video in self.names:
            return 200, {"title": self.names[video][0], "author_name": self.names[video][1], "type": "video"}
        return 400, {}


class AddingFromALink(Base):
    """A YouTube or YouTube Music link pasted to the bot: the song's title and artist read from its
    video, which is the song's from the start."""

    def setUp(self):
        super().setUp()
        self.addCleanup(self.store.db.close)
        self.oembed = FakeOEmbed()
        self.oembed.names = {"madeup00001": ("Mai Linh - Paper Lanterns (Official MV)", "Mai Linh Official"),
                             "madeup00002": ("Low Tide", "The Gulls - Topic")}
        self.bot.videos = x.VideoReader(http=self.oembed)

    def tube(self, song):
        return self.store.youtube_row(song["id"])

    def test_a_link_offers_the_title_and_artist_asks_the_genre_and_keeps_the_video(self):
        self.say("https://youtu.be/madeup00001?si=madeup")
        said = self.tg.last_text()
        self.assertIn("🎵 <b>Paper Lanterns</b>\n👤 Mai Linh\n▶ Mai Linh - Paper Lanterns (Official MV)", said)
        self.assertIn("add_VPOP", self.tg.last_buttons())
        self.assertEqual(self.titles(), [])
        self.tap("add_VPOP")
        song = self.store.songs()[0]
        self.assertEqual((song["title"], song["artists"], song["genre"], song["day"]), ("Paper Lanterns", "Mai Linh", "VPOP", 1))
        row = self.tube(song)
        self.assertEqual((row["video"], row["manual"], row["name"], row["channel"], row["query"]),
                         ("madeup00001", 1, "Mai Linh - Paper Lanterns (Official MV)", "Mai Linh Official", ""))
        self.assertIn("✅ Đã thêm bài mới", self.tg.last_text())
        self.assertIn("▶ Mai Linh - Paper Lanterns (Official MV)", self.tg.last_text())

    def test_a_youtube_music_link_with_lines_after_it_adds_at_once(self):
        self.say("https://music.youtube.com/watch?v=madeup00002&si=x\nLow Tide (Live)\nThe Gulls\nusuk")
        song = self.store.songs()[0]
        self.assertEqual((song["title"], song["artists"], song["genre"]), ("Low Tide (Live)", "The Gulls", "USUK"))
        self.assertEqual(self.tube(song)["video"], "madeup00002")
        self.say("/add https://youtu.be/madeup00001")
        self.assertIn("<b>Paper Lanterns</b>", self.tg.last_text())

    def test_lines_typed_while_the_genre_is_asked_put_the_guess_right_and_keep_the_video(self):
        self.say("https://www.youtube.com/watch?v=madeup00001")
        self.say("Paper Lanterns (Acoustic)\nMai Linh, Sam Sample")
        self.assertIn("<b>Paper Lanterns (Acoustic)</b>\n👤 Mai Linh, Sam Sample\n▶", self.tg.last_text())
        self.tap("add_VPOP")
        song = self.store.songs()[0]
        self.assertEqual((song["title"], song["artists"]), ("Paper Lanterns (Acoustic)", "Mai Linh, Sam Sample"))
        self.assertEqual(self.tube(song)["video"], "madeup00001")
        # Without a link first, the same lines are a new song, as they always were.
        self.say("Another One\nAlex Example")
        self.tap("add_VPOP")
        self.assertIsNone(self.tube(self.store.songs()[-1]))

    def test_a_link_to_no_video_adds_nothing(self):
        self.say("https://www.youtube.com/@madeupchannel")
        self.assertEqual(self.tg.last_text(), "⚠️ Link này không có video.")
        self.say("https://youtu.be/madeup09999")
        self.assertEqual(self.tg.last_text(), "⚠️ Không tìm thấy video này trên YouTube.")
        self.say("Alex Example")  # no question is waiting: a new song, as ever
        self.assertIn("Nhập Artist(s) cho:\n🎵 <b>Alex Example</b>", self.tg.last_text())
        self.assertEqual(self.titles(), [])

    def test_youtube_out_of_reach_asks_for_the_title_and_keeps_the_video(self):
        self.oembed.answers["madeup00003"] = (0, {"error": {"message": "TimeoutError"}})
        self.say("https://youtu.be/madeup00003")
        self.assertEqual(self.tg.last_text(), "Nhập Tên bài ⏎ Artist(s) cho:\n▶ madeup00003")
        self.say("Glass Garden\nAoi Sora\njpop")
        song = self.store.songs()[0]
        self.assertEqual((song["title"], song["artists"], song["genre"]), ("Glass Garden", "Aoi Sora", "JPOP"))
        row = self.tube(song)
        self.assertEqual((row["video"], row["manual"], row["name"]), ("madeup00003", 1, ""))  # the playlist reads its name

    def test_a_video_already_a_songs_is_asked_about_first(self):
        first = self.song("Paper Lanterns", "Mai Linh", day=4)
        self.store.set_youtube(first["id"], video="madeup00001", manual=1)
        self.say("https://youtu.be/madeup00001\nPaper Lanterns (Remix)\nMai Linh\nvpop")
        self.assertIn("⚠️ Bài này có vẻ đã tồn tại", self.tg.last_text())
        self.assertIn("📅 Day 4", self.tg.last_text())
        self.tap("force_add")
        added = self.store.songs()[-1]
        self.assertEqual((added["title"], self.tube(added)["video"]), ("Paper Lanterns (Remix)", "madeup00001"))

    def test_a_title_of_eleven_letters_isnt_taken_for_a_video(self):
        self.say("Butterflies\nAlex Example\nvpop")
        self.assertEqual(self.titles(), ["Butterflies"])
        self.assertEqual(self.oembed.asked, [])


class ReadingAVideo(unittest.TestCase):
    def test_a_videos_name_and_channel_give_the_title_and_artists(self):
        for name, channel, want in [
            ("Mai Linh - Paper Lanterns (Official MV)", "Mai Linh Official", ("Paper Lanterns", "Mai Linh")),
            ("Paper Lanterns", "Mai Linh - Topic", ("Paper Lanterns", "Mai Linh")),  # YouTube Music
            ("AOI SORA「Glass Garden」Official Music Video", "AOI SORA", ("Glass Garden", "AOI SORA")),
            ("PAPER LANTERNS | MAI LINH | OFFICIAL MUSIC VIDEO", "Mai Linh", ("PAPER LANTERNS", "MAI LINH")),
            ("MAI LINH | PAPER LANTERNS | OFFICIAL MV", "Mai Linh", ("PAPER LANTERNS", "MAI LINH")),
            ("The Gulls – Low Tide [Lyric Video]", "TheGullsVEVO", ("Low Tide", "The Gulls")),
            ('"Low Tide" Official Audio', "The Gulls", ("Low Tide", "The Gulls")),
            ('Mai Linh "Paper Lanterns" M/V', "Someone Else", ("Paper Lanterns", "Mai Linh")),
            ("Bitwise - Tin Robot (4K Remaster)", "Bitwise", ("Tin Robot", "Bitwise")),
            ("Low Tide (feat. Sam Sample) (Remix)", "The Gulls", ("Low Tide (feat. Sam Sample) (Remix)", "The Gulls")),
            ("Video Games", "Alex Example", ("Video Games", "Alex Example")),
        ]:
            self.assertEqual(x.song_from_video(name, channel), want, name)

    def test_a_youtube_link_is_a_link_not_eleven_letters(self):
        for text in ("https://youtu.be/madeup00001?si=x", "https://music.youtube.com/watch?v=madeup00001&si=1",
                     "look: youtube.com/watch?v=madeup00001", "https://m.youtube.com/shorts/madeup00001"):
            self.assertEqual(x.youtube_link(text), "madeup00001", text)
        for text in ("https://www.youtube.com/@madeup", "https://www.youtube.com/playlist?list=PLmadeup0000001"):
            self.assertEqual(x.youtube_link(text), "", text)
        for text in ("Butterflies", "madeup00001", "https://example.com/watch?v=madeup00001"):
            self.assertIsNone(x.youtube_link(text), text)

    def test_oembed_first_then_the_data_api_within_the_days_units(self):
        folder = tempfile.mkdtemp(prefix="xrnins-read-")
        self.addCleanup(shutil.rmtree, folder)
        store = x.Store(folder)
        self.addCleanup(store.db.close)
        yt = FakeYouTube()
        yt.videos["madeup00005"] = ("Alex Example - Private Song", "Alex Example")
        keeper = x.Playlist(store, yt, PLAYLIST, zone=datetime.timezone.utc)
        oembed = FakeOEmbed(madeup00005=(401, {}), madeup00006=(401, {}))
        oembed.names["madeup00004"] = ("Alex Example - Public Song", "Alex Example")
        reader = x.VideoReader(keeper, http=oembed)
        # oEmbed knows it: no sign-in, and none of the day's units.
        self.assertEqual(reader.read("madeup00004")["title"], "Public Song")
        self.assertEqual((keeper.used(), yt.calls), (0, []))
        # oEmbed won't show it (private, or not to be embedded): the Data API, 1 unit.
        self.assertEqual(reader.read("madeup00005")["title"], "Private Song")
        self.assertEqual((keeper.used(), yt.count("GET", "videos")), (1, 1))
        # Neither has it.
        self.assertIsNone(reader.read("madeup00006"))
        self.assertIsNone(reader.read("madeup00007"))
        # The day's units spent: what oEmbed says is all there is.
        keeper.budget = keeper.used()
        with mock.patch.object(x, "log"):
            self.assertEqual(reader.read("madeup00006"), {"video": "madeup00006", "name": "", "channel": "", "title": "", "artists": ""})
        # A video read is known for the song added next; one not read is just its id.
        self.assertEqual(reader.known("madeup00004"), {"video": "madeup00004", "name": "Alex Example - Public Song", "channel": "Alex Example"})
        self.assertEqual(reader.known("madeup00008"), {"video": "madeup00008"})


class Reminding(Base):
    """Once a day, at an hour the owner picks with /remind, the song bot says so if tomorrow has no song."""

    def setUp(self):
        super().setUp()
        self.reminder = x.Reminder(self.store, self.bot, SYDNEY)
        self.clock = mock.patch.object(self.bot, "now", return_value=at("2026-11-19 01:00"))  # noon on the 19th
        self.clock.start()
        self.addCleanup(self.clock.stop)

    def reminders(self):
        return [p["text"] for p in self.tg.sent("sendMessage") if p["text"].startswith("⏰ Day")]

    def test_it_is_off_till_an_hour_is_picked(self):
        self.assertEqual(self.reminder.tick(at("2026-11-19 10:00")), 60)
        self.assertEqual(self.reminders(), [])

    def test_at_the_hour_picked_it_says_tomorrow_has_no_song_once(self):
        # 19 Nov is Day 295, so tomorrow is Day 296.
        self.say("/remind 21")
        self.assertEqual(self.store.meta("remind_hour"), "21")
        self.assertIn("21:00", self.tg.last_text())
        self.song("Today's", "Alex Example", day=295)
        self.reminder.tick(at("2026-11-19 09:59"))  # 8:59pm in Sydney
        self.assertEqual(self.reminders(), [])
        self.reminder.tick(at("2026-11-19 10:00"))
        self.assertEqual(self.reminders(), ["⏰ Day 296 chưa có bài."])
        self.assertEqual(self.tg.sent("sendMessage")[-1]["chat_id"], CHAT)
        self.reminder.tick(at("2026-11-19 10:01"))
        self.reminder.tick(at("2026-11-19 12:30"))
        self.assertEqual(len(self.reminders()), 1)
        # The next evening, Day 297 has a song by then: nothing is said.
        self.song("Tomorrow's", "Alex Example", day=296)
        self.song("Day after", "Alex Example", day=297)
        self.reminder.tick(at("2026-11-20 10:00"))
        self.assertEqual(len(self.reminders()), 1)
        self.assertEqual(self.store.meta("remind_day"), "297")

    def test_a_server_that_was_off_at_the_hour_says_it_when_back_the_same_day(self):
        self.say("/remind 21")
        self.reminder.tick(at("2026-11-19 12:00"))  # 11pm
        self.assertEqual(self.reminders(), ["⏰ Day 296 chưa có bài."])

    def test_an_hour_already_past_today_starts_tomorrow(self):
        with mock.patch.object(self.bot, "now", return_value=at("2026-11-19 11:30")):  # 10:30pm
            self.say("/remind 21")
        self.reminder.tick(at("2026-11-19 11:31"))
        self.assertEqual(self.reminders(), [])
        self.reminder.tick(at("2026-11-20 10:00"))
        self.assertEqual(self.reminders(), ["⏰ Day 297 chưa có bài."])

    def test_the_hour_is_picked_with_buttons_and_turned_off(self):
        self.say("/remind")
        self.assertIn("remind_21", self.tg.last_buttons())
        self.assertIn("remind_off", self.tg.last_buttons())
        self.assertEqual(len(self.tg.last_buttons()), 25)
        self.tap("remind_7")
        self.assertEqual(self.store.meta("remind_hour"), "7")
        self.assertIn("07:00", self.tg.last_text())
        self.tap("remind_off")
        self.assertEqual(self.store.meta("remind_hour"), "")
        self.reminder.tick(at("2026-11-19 22:00"))
        self.assertEqual(self.reminders(), [])
        self.say("/remind 25")
        self.assertEqual(self.store.meta("remind_hour"), "")
        self.say("/remind off")
        self.assertEqual(self.store.meta("remind_hour"), "")

    def test_telegram_out_of_reach_is_tried_again(self):
        self.say("/remind 21")
        self.tg.answers["sendMessage"] = None
        self.assertEqual(self.reminder.tick(at("2026-11-19 10:00")), 300)
        del self.tg.answers["sendMessage"]
        self.reminder.tick(at("2026-11-19 10:05"))
        self.assertEqual(self.reminders(), ["⏰ Day 296 chưa có bài."] * 2)  # the one that failed, then the one that went
        self.reminder.tick(at("2026-11-19 10:06"))
        self.assertEqual(len(self.reminders()), 2)

    def test_with_no_chat_it_reminds_no_one(self):
        bot = x.Bot(self.store, self.tg, "")
        self.store.set_meta("remind_hour", 21)
        self.assertEqual(x.Reminder(self.store, bot, SYDNEY).tick(at("2026-11-19 10:00")), 3600)
        self.assertEqual(self.reminders(), [])


class Guarding(Base):
    def test_another_chat_is_ignored(self):
        self.say("Sneaky\nSomeone\nvpop", chat="999")
        self.tap("stats_genre", chat="999")
        self.assertEqual(self.titles(), [])
        self.assertEqual(self.tg.calls, [])

    def test_no_chat_in_bot_json_answers_no_one(self):
        # An empty "chat" (Enter at the setup prompt, or the key lost) once let anyone add, list and delete.
        self.bot = x.Bot(self.store, self.tg, "")
        with mock.patch.object(x, "log") as logged:
            self.say("Sneaky\nSomeone\nvpop", chat="999")
            self.tap("stats_genre", chat="999")
        self.assertEqual(self.titles(), [])
        self.assertEqual(self.tg.calls, [])
        lines = [c.args[0] for c in logged.call_args_list]
        self.assertEqual(len(lines), 2)
        self.assertIn('no "chat"', lines[0])
        self.assertIn("999", lines[0])
        self.assertNotIn("Sneaky", " ".join(lines))  # what was sent stays out of the log

    def test_the_status_says_when_no_chat_is_set(self):
        poller = x.Poller(self.store, x.Bot(self.store, self.tg, " "))
        poller.once()
        self.assertEqual(poller.status["state"], "nochat")

    def test_messages_from_another_chat_are_logged_and_the_status_isnt_ok_till_its_own_chat_speaks(self):
        # A chat id that is a number, but another chat's, dropped every message as quietly as
        # "<your chat id>" did: nothing in the log, and the status said ok.
        poller = x.Poller(self.store, self.bot)
        message = lambda uid, chat, text: {"update_id": uid, "message": {  # noqa: E731
            "message_id": uid, "chat": {"id": chat}, "from": {"id": USER}, "text": text}}
        self.tg.updates = [{"ok": True, "result": [message(5, 4242, "Song\nSomeone\nvpop")]},
                           {"ok": True, "result": []}]
        with mock.patch.object(x, "log") as logged:
            poller.once()
            poller.once()  # an empty poll since doesn't make it ok again
        self.assertEqual(self.titles(), [])
        self.assertEqual(poller.status["state"], "otherchat")
        self.assertIn("chat 4242", poller.status["error"])
        self.assertIn(f"in bot.json is {CHAT}", poller.status["error"])
        lines = [c.args[0] for c in logged.call_args_list]
        self.assertIn(f'bot: update 5 from chat 4242 ignored: the "chat" in bot.json is {CHAT}', lines)
        self.assertTrue(any(line.startswith("bot: otherchat: ") for line in lines), lines)
        self.assertNotIn("Song", " ".join(lines))  # what was sent stays out of the log
        self.tg.updates = [{"ok": True, "result": [message(6, int(CHAT), "/start")]}]
        with mock.patch.object(x, "log"):
            poller.once()
        self.assertEqual(poller.status["state"], "ok")

    def test_the_cover_bot_says_so_too(self):
        covers = x.Covers(self.store, self.tg, CHAT, os.path.join(self.folder, "covers"), x.load_zone(x.COVER_ZONE))
        poller = x.covers_poller(self.store, covers)
        self.tg.updates = [{"ok": True, "result": [{"update_id": 3, "message": {
            "message_id": 3, "chat": {"id": 4242}, "from": {"id": USER}, "text": "/sendnow"}}]}]
        with mock.patch.object(x, "log") as logged:
            poller.once()
        self.assertEqual(poller.status["state"], "otherchat")
        self.assertIn('under "covers" in bot.json', poller.status["error"])
        self.assertIn("covers bot: update 3 from chat 4242 ignored", "\n".join(c.args[0] for c in logged.call_args_list))
        self.assertEqual(self.tg.sent("sendPhoto"), [])

    def test_a_chat_that_isnt_a_chat_id_is_said_at_start_and_stays_in_the_status(self):
        # 18-21 Nov 2026: bot.json's "chat" held a pasted "<your chat id>". Any chat that wasn't empty
        # counted as set, so the bot ignored every message while its log and its status said ok.
        with mock.patch.object(x, "log") as logged:
            poller = x.Poller(self.store, x.Bot(self.store, self.tg, "<your chat id>"))
            started = poller.status["state"]
            self.tg.updates = [{"ok": True, "result": [{"update_id": 9, "message": {
                "message_id": 1, "chat": {"id": int(CHAT)}, "from": {"id": USER}, "text": "Song\nSomeone\nvpop"}}]}]
            poller.once()
        self.assertEqual((started, poller.status["state"]), ("badchat", "badchat"))
        self.assertIn('"<your chat id>"', poller.status["error"])
        self.assertEqual(self.titles(), [])
        lines = [c.args[0] for c in logged.call_args_list]
        self.assertTrue(lines[0].startswith("bot: badchat: "), lines)  # said once it starts, before any poll
        self.assertIn(f"bot: update 9 from chat {CHAT} ignored", "\n".join(lines))

    def test_a_chat_id_is_a_number_or_nothing(self):
        for chat in (CHAT, "-1001234567890", " 100 ", 100, -42):
            self.assertIsNone(x.Chat(chat, "in bot.json", "bot").problem(), chat)
        self.assertEqual(x.Chat("", "in bot.json", "bot").problem()[0], "nochat")
        for chat in ("<your chat id>", "12 34", "-", "1-2", "@a_channel", "100.0", "+100", "1" * 21):
            self.assertEqual(x.Chat(chat, "in bot.json", "bot").problem()[0], "badchat", chat)

    def test_check_says_when_the_chat_isnt_a_chat_id(self):
        path = os.path.join(self.folder, "bot.json")
        with open(path, "w") as f:
            json.dump({"token": "song:token", "chat": "<your chat id>"}, f)
        self.tg.answers = {"getMe": {"ok": True, "result": {"username": "example_song_bot"}},
                           "getWebhookInfo": {"ok": True, "result": {"url": ""}}}
        out = io.StringIO()
        with mock.patch.object(x, "Telegram", return_value=self.tg), mock.patch("sys.stdout", out):
            x.main(["check", "--config", path])
        self.assertIn('answers no one: the "chat" in bot.json is "<your chat id>", which isn\'t a chat id', out.getvalue())

    def test_a_crash_is_reported_in_the_chat(self):
        with mock.patch.object(self.bot, "try_add", side_effect=RuntimeError("boom")):
            self.say("A\nB\nvpop")
        self.assertEqual(self.tg.last_text(), "❌ CRASH LOG:\nRuntimeError: boom")

    def test_every_tapped_button_is_answered(self):
        self.tap("something_old")
        self.assertEqual(self.tg.toasts(), ["⚠️ Nút này đã cũ, hãy mở lại menu."])


class Polling(Base):
    def watched(self, make=None):
        """A poller on a clock of the test's own, after a poll that worked: (poller, clock, lines)."""
        poller = make() if make else x.Poller(self.store, self.bot)
        at = [1000.0]
        poller.clock = lambda: at[0]
        patch = mock.patch.object(x, "log")
        logged = patch.start()
        self.addCleanup(patch.stop)
        poller.once()
        lines = lambda: [c.args[0] for c in logged.call_args_list]  # noqa: E731
        self.assertEqual(poller.status["state"], "ok")
        return poller, at, lines

    def test_a_lost_connection_the_next_try_mends_is_neither_said_nor_shown(self):
        # 27 Dec 2026: about once an hour a poll's connection was reset as it opened, the next one
        # worked, and each time the log said "bot: unreachable" and then "bot: ok" a minute later,
        # with the page's banner saying so between them. The same for the covers bot.
        covers = x.Covers(self.store, self.tg, CHAT, os.path.join(self.folder, "covers"), x.load_zone(x.COVER_ZONE))
        for make in (None, lambda: x.covers_poller(self.store, covers)):
            with self.subTest(make=make):
                poller, at, lines = self.watched(make)
                before = lines()
                for answer in (None, {"ok": False, "error_code": 502, "description": "Bad Gateway"}):
                    self.tg.updates = [answer]
                    self.assertEqual(poller.once(), 0, "tried again at once")
                    self.assertEqual(poller.status["state"], "ok")
                    at[0] += 1
                    self.assertEqual(poller.once(), 0)
                    self.assertEqual(poller.status["state"], "ok")
                    at[0] += 3600
                self.assertEqual(lines(), before)

    def test_trouble_that_lasts_is_said_once_and_once_when_its_over(self):
        poller, at, lines = self.watched()
        before = lines()
        waits = []
        end = at[0] + 1200
        while at[0] < end:
            # Out of reach, then a busy answer: one trouble, whatever each try says.
            self.tg.updates = [None if len(waits) % 3 else {"ok": False, "error_code": 502, "description": "Bad Gateway"}]
            waits.append(poller.once())
            if at[0] < 1000 + 290:
                self.assertEqual(poller.status["state"], "ok", "not before it has lasted five minutes")
            at[0] += max(waits[-1], 1)
        self.assertEqual(waits[0], 0)
        self.assertEqual(waits, sorted(waits), "each wait no shorter than the one before")
        self.assertLessEqual(max(waits), 30)
        said = lines()[len(before):]
        self.assertEqual(len(said), 1, said)
        self.assertRegex(said[0], r"^bot: (unreachable|refused): ")
        self.assertIn(poller.status["state"], ("unreachable", "refused"))
        poller.once()
        self.assertEqual(poller.status["state"], "ok")
        said = lines()[len(before):]
        self.assertEqual(said[1:], ["bot: ok: back after 20 min"])

    def test_a_try_after_a_failure_doesnt_hold_so_its_known_at_once_that_its_back(self):
        # The state said unreachable for the whole 50 s of the poll that was, by then, connected.
        poller, at, lines = self.watched()
        self.assertEqual(self.tg.sent("getUpdates")[-1]["timeout"], x.POLL_S)
        self.tg.updates = [None]
        poller.once()
        poller.once()
        self.assertEqual(self.tg.sent("getUpdates")[-1]["timeout"], 0)
        poller.once()
        self.assertEqual(self.tg.sent("getUpdates")[-1]["timeout"], x.POLL_S)

    def test_a_message_waiting_through_the_trouble_is_handled_once(self):
        poller, at, lines = self.watched()
        self.store.set_meta("offset", 60)
        self.tg.updates = [None, None, {"ok": True, "result": [
            {"update_id": 60, "message": {"message_id": 1, "chat": {"id": 100}, "from": {"id": USER}, "text": "One\nA\nvpop"}}]}]
        for _ in range(4):
            poller.once()
        self.assertEqual([p["offset"] for p in self.tg.sent("getUpdates")][-4:], [60, 60, 60, 61])
        self.assertEqual(self.titles(), ["One"])

    def test_a_refusal_that_wont_pass_is_said_at_once(self):
        poller, at, lines = self.watched()
        self.tg.updates = [{"ok": False, "error_code": 401, "description": "Unauthorized"}]
        self.assertEqual(poller.once(), 300)
        self.assertEqual(poller.status["state"], "refused")
        self.assertEqual(lines()[-1], "bot: refused: 401: Unauthorized")

    def test_a_poll_told_to_wait_waits_that_long(self):
        poller, at, lines = self.watched()
        self.tg.updates = [{"ok": False, "error_code": 429, "description": "Too Many Requests: retry after 21",
                            "parameters": {"retry_after": 21}}]
        self.assertEqual(poller.once(), 21)

    def test_updates_are_handled_in_order_and_the_offset_kept(self):
        poller = x.Poller(self.store, self.bot)
        self.tg.updates = [{"ok": True, "result": [
            {"update_id": 41, "message": {"message_id": 1, "chat": {"id": 100}, "from": {"id": USER}, "text": "One\nA\nvpop"}},
            {"update_id": 42, "message": {"message_id": 2, "chat": {"id": 100}, "from": {"id": USER}, "text": "Two\nB\nvpop"}},
        ]}]
        self.assertEqual(poller.once(), 0)
        self.assertEqual(self.titles(), ["One", "Two"])
        self.assertEqual(self.store.meta("offset"), "43")
        poller.once()
        self.assertEqual(self.tg.sent("getUpdates")[-1]["offset"], 43)

    def test_an_update_that_crashes_is_not_handled_twice(self):
        poller = x.Poller(self.store, self.bot)
        self.tg.updates = [{"ok": True, "result": [{"update_id": 5, "message": {"chat": {"id": 100}}}]}]
        poller.once()
        self.assertEqual(self.store.meta("offset"), "6")

    def test_a_webhook_still_set_is_said_plainly(self):
        poller = x.Poller(self.store, self.bot)
        self.tg.updates = [{"ok": False, "error_code": 409, "description": "Conflict: can't use getUpdates method while "
                                                                             "webhook is active; use deleteWebhook to delete the webhook first"}]
        self.assertEqual(poller.once(), 30)
        self.assertEqual(poller.status["state"], "webhook")
        self.assertIn("webhook-off", poller.status["error"])

    def test_a_second_copy_of_the_bot_is_not_taken_for_the_webhook(self):
        # Telegram answers 409 to both; a copy left running under PID 1 was told to run webhook-off.
        poller = x.Poller(self.store, self.bot)
        self.tg.updates = [{"ok": False, "error_code": 409, "description": "Conflict: terminated by other getUpdates "
                                                                             "request; make sure that only one bot instance is running"}]
        self.assertEqual(poller.once(), 30)
        self.assertEqual(poller.status["state"], "twice")
        self.assertNotIn("webhook", poller.status["error"])


SYDNEY = x.load_zone("Australia/Sydney")
PNG = x.PNG_SIGNATURE + b"a made-up cover "


def at(utc):
    """A UTC time ("2026-11-18 15:00") as Sydney's clock reads it."""
    return datetime.datetime.fromisoformat(utc + "+00:00").astimezone(SYDNEY)


class Covering(unittest.TestCase):
    """coverbot.gs's Daily Story Bot: today's cover at 2am Sydney time, and /sendnow."""

    def setUp(self):
        self.folder = tempfile.mkdtemp(prefix="xrnins-covers-")
        self.addCleanup(shutil.rmtree, self.folder)
        self.store = x.Store(os.path.join(self.folder, "data"))
        self.dir = os.path.join(self.folder, "data", "covers")
        os.makedirs(self.dir)
        self.tg = FakeTelegram()
        self.covers = x.Covers(self.store, self.tg, CHAT, self.dir, SYDNEY)
        self.next_id = 0

    def cover(self, day):
        with open(os.path.join(self.dir, f"Day_{day}.png"), "wb") as f:
            f.write(PNG + str(day).encode())

    def photos(self):
        return [p["caption"] for p in self.tg.sent("sendPhoto")]

    def say(self, text, chat=CHAT, now=None):
        self.next_id += 1
        with mock.patch.object(self.covers, "now", return_value=now or at("2026-11-19 01:00")):
            self.covers.handle({"update_id": self.next_id, "message": {
                "message_id": self.next_id, "chat": {"id": int(chat)}, "from": {"id": USER}, "text": text}})

    def test_the_day_counts_on_from_the_scripts_start(self):
        self.assertEqual(x.cover_day(datetime.date(2026, 10, 18)), 263)
        self.assertEqual(x.cover_day(datetime.date(2026, 11, 19)), 295)
        self.assertEqual(x.cover_day(datetime.date(2027, 9, 20)), 600)

    def test_todays_cover_goes_at_2am_sydney_time_and_once(self):
        self.cover(295)
        self.covers.tick(at("2026-11-18 14:59"))  # 1:59am on the 19th, in daylight saving (UTC+11)
        self.assertEqual(self.photos(), [])
        self.covers.tick(at("2026-11-18 15:00"))
        self.assertEqual(self.photos(), ["Day 295's cover"])
        sent = self.tg.sent("sendPhoto")[0]
        self.assertEqual((sent["chat_id"], sent["photo"]), (CHAT, ("Day_295.png", PNG + b"295")))
        self.covers.tick(at("2026-11-18 15:01"))
        self.covers.tick(at("2026-11-19 03:00"))  # 2pm, the same day
        self.assertEqual(self.photos(), ["Day 295's cover"])
        self.assertEqual(self.store.meta("cover_day"), "295")

    def test_2am_moves_with_daylight_saving(self):
        day = x.cover_day(datetime.date(2027, 6, 10))
        self.cover(day)
        self.covers.tick(at("2027-06-09 15:30"))  # 1:30am in winter (UTC+10)
        self.assertEqual(self.photos(), [])
        self.covers.tick(at("2027-06-09 16:00"))
        self.assertEqual(self.photos(), [f"Day {day}'s cover"])

    def test_the_nights_the_clocks_change_send_one_cover_each(self):
        spring, autumn = x.cover_day(datetime.date(2026, 10, 4)), x.cover_day(datetime.date(2027, 4, 4))
        self.cover(spring)
        self.cover(autumn)
        # 4 Oct 2026 has no 2am: 1:59 is followed by 3:00.
        self.covers.tick(at("2026-10-03 15:59"))
        self.assertEqual(self.photos(), [])
        self.covers.tick(at("2026-10-03 16:00"))
        self.assertEqual(self.photos(), [f"Day {spring}'s cover"])
        # 4 Apr 2027 has two: 2:00 in daylight saving, and an hour later 2:00 again.
        self.covers.tick(at("2027-04-03 15:00"))
        self.covers.tick(at("2027-04-03 16:00"))
        self.assertEqual(self.photos(), [f"Day {spring}'s cover", f"Day {autumn}'s cover"])

    def test_the_cover_comes_with_its_days_song_and_its_video(self):
        # The cover count and the song days are one count: Day 295 is 19 Nov in both.
        self.cover(295)
        self.cover(296)
        self.store.add_song("Glass <Garden>", "Alex Example, Sam Sample", "VPOP", 294)
        one = self.store.add_song("Paper & Lanterns", "Alex Example", "VPOP", 295)
        self.store.set_youtube(one["id"], video="madeup00001", name="Paper Lanterns", item="item1")
        self.covers.tick(at("2026-11-18 15:00"))
        sent = self.tg.sent("sendPhoto")[-1]
        self.assertEqual(sent["parse_mode"], "HTML")
        self.assertEqual(sent["caption"], "Day 295's cover · Paper &amp; Lanterns — Alex Example "
                                          '<a href="https://www.youtube.com/watch?v=madeup00001">▶</a>')
        # Two songs on one day both come; one left out of the playlist, or whose video is gone, has no ▶.
        two = self.store.add_song("Low Tide", "Sam Sample", "USUK", 296)
        three = self.store.add_song("High Tide", "Sam Sample", "USUK", 296)
        self.store.set_youtube(two["id"], video="madeup00002", skip=1)
        self.store.set_youtube(three["id"], video="madeup00003", note="unavailable")
        self.covers.tick(at("2026-11-19 15:00"))
        self.assertEqual(self.photos()[-1], "Day 296's cover · Low Tide — Sam Sample · High Tide — Sam Sample")

    def test_a_long_caption_stops_before_telegrams_limit(self):
        self.cover(295)
        for i in range(5):
            self.store.add_song(f"{i}" + "t" * 199, "a" * 300, "VPOP", 295)
        self.covers.tick(at("2026-11-18 15:00"))
        caption = self.photos()[0]
        self.assertLessEqual(len(caption), x.COVER_CAPTION_MAX)
        self.assertEqual(caption.count(" — "), 1)

    def test_a_server_down_at_2am_sends_todays_when_back_and_never_an_old_one(self):
        self.cover(294)
        self.cover(295)
        self.store.set_meta("cover_day", 293)
        self.covers.tick(at("2026-11-18 23:00"))  # 10am on the 19th
        self.assertEqual(self.photos(), ["Day 295's cover"])

    def test_a_missing_cover_is_said_once_with_its_name_in_bold(self):
        self.covers.tick(at("2026-11-18 15:00"))
        self.covers.tick(at("2026-11-18 16:00"))
        said = self.tg.sent("sendMessage")
        self.assertEqual(len(said), 1)
        # The script sent this without parse_mode, so the chat saw the <b> tags themselves.
        self.assertEqual(said[0]["parse_mode"], "HTML")
        self.assertIn("<b>Day_295.png</b>", said[0]["text"])
        self.assertEqual(self.covers.status["state"], "missing")
        self.cover(296)
        self.covers.tick(at("2026-11-19 15:00"))
        self.assertEqual(self.photos(), ["Day 296's cover"])

    def test_telegram_out_of_reach_is_tried_again(self):
        self.cover(295)
        self.tg.answers["sendPhoto"] = None
        self.assertEqual(self.covers.tick(at("2026-11-18 15:00")), 300)
        self.assertIsNone(self.store.meta("cover_day"))
        del self.tg.answers["sendPhoto"]
        self.covers.tick(at("2026-11-18 15:05"))
        self.assertEqual(self.photos(), ["Day 295's cover", "Day 295's cover"])  # the one that failed, then the one that went
        self.assertEqual(self.store.meta("cover_day"), "295")
        self.assertEqual(self.tg.sent("sendMessage"), [])

    def test_a_refused_photo_is_said_once(self):
        self.cover(295)
        self.tg.answers["sendPhoto"] = {"ok": False, "error_code": 400, "description": "Bad Request: <IMAGE_PROCESS_FAILED>"}
        self.covers.tick(at("2026-11-18 15:00"))
        self.covers.tick(at("2026-11-18 15:01"))
        said = [p["text"] for p in self.tg.sent("sendMessage")]
        self.assertEqual(said, ["❌ Lỗi khi gửi ảnh: Bad Request: &lt;IMAGE_PROCESS_FAILED&gt;"])

    def test_try_later_from_telegram_is_tried_again_not_taken_as_sent(self):
        # A 429 or a 502 at 2am was said in the chat and settled the day, as a refusal does, so
        # that day's cover never went. Both came on one night.
        self.cover(295)
        self.tg.answers["sendPhoto"] = {"ok": False, "error_code": 429, "description": "Too Many Requests: retry after 5",
                                        "parameters": {"retry_after": 5}}
        with mock.patch.object(x, "log"):
            self.assertEqual(self.covers.tick(at("2026-11-18 15:00")), 300)
            self.assertIsNone(self.store.meta("cover_day"))
            self.tg.answers["sendPhoto"] = {"ok": False, "error_code": 502, "description": "Bad Gateway"}
            self.assertEqual(self.covers.tick(at("2026-11-18 15:05")), 600)  # each try waits longer
            self.assertIsNone(self.store.meta("cover_day"))
        del self.tg.answers["sendPhoto"]
        self.assertEqual(self.covers.tick(at("2026-11-18 15:15")), 60)
        self.assertEqual(self.photos(), ["Day 295's cover"] * 3)
        self.assertEqual(self.store.meta("cover_day"), "295")
        self.assertEqual(self.tg.sent("sendMessage"), [])  # the chat hears nothing of the tries

    def test_the_wait_between_tries_grows_to_half_an_hour_or_what_telegram_asks(self):
        self.cover(295)
        self.tg.answers["sendPhoto"] = {"ok": False, "error_code": 500, "description": "Internal Server Error"}
        with mock.patch.object(x, "log"):
            waits = [self.covers.tick(at(f"2026-11-18 {15 + i}:00")) for i in range(5)]
            self.assertEqual(waits, [300, 600, 1200, 1800, 1800])
            self.tg.answers["sendPhoto"] = {"ok": False, "error_code": 429, "description": "Too Many Requests: retry after 7200",
                                            "parameters": {"retry_after": 7200}}
            self.assertEqual(self.covers.tick(at("2026-11-18 21:00")), 7200)
            # The next day starts again from five minutes.
            self.cover(296)
            self.tg.answers["sendPhoto"] = {"ok": False, "error_code": 503, "description": "Service Unavailable"}
            self.assertEqual(self.covers.tick(at("2026-11-19 15:00")), 300)

    def test_the_last_month_of_covers_is_warned_of_each_day(self):
        # The covers end at Day 600 (20 Sep 2027), and nothing said so before the night one was
        # missing. From 30 days before the last, each day's send says how far they go.
        for day in (569, 570, 571, 600):
            self.cover(day)
        with mock.patch.object(x, "log") as logged:
            self.covers.tick(at("2027-08-19 16:00"))  # 2am on 20 Aug: Day 569, 31 days before
            self.assertEqual(self.covers.status["state"], "ok")
            self.assertEqual(self.covers.status["left"], 31)
            self.covers.tick(at("2027-08-20 16:00"))  # Day 570
            self.assertEqual(self.covers.status["state"], "low")
            self.assertEqual(self.covers.status["left"], 30)
            self.covers.tick(at("2027-08-21 16:00"))  # Day 571
        self.assertEqual([c.args[0] for c in logged.call_args_list], [
            "covers: ok",
            "covers: low: the covers end at Day 600 (20 Sep 2027), 30 days on",
            "covers: low: the covers end at Day 600 (20 Sep 2027), 29 days on",
        ])
        self.assertEqual(self.photos(), ["Day 569's cover", "Day 570's cover", "Day 571's cover"])
        self.assertEqual(self.tg.sent("sendMessage"), [])  # a line in the log for the hub, nothing in the chat

    def test_sendnow_says_a_try_later_and_2am_still_sends_the_day(self):
        self.cover(295)
        self.tg.answers["sendPhoto"] = {"ok": False, "error_code": 502, "description": "Bad Gateway"}
        with mock.patch.object(x, "log"):
            self.say("/sendnow")
        self.assertEqual(self.tg.last_text(), "❌ Lỗi khi gửi ảnh: Bad Gateway")
        self.assertIsNone(self.store.meta("cover_day"))
        del self.tg.answers["sendPhoto"]
        self.covers.tick(at("2026-11-18 15:00"))
        self.assertEqual(self.photos(), ["Day 295's cover"] * 2)
        self.assertEqual(self.store.meta("cover_day"), "295")

    def test_sendnow_sends_at_once_and_2am_then_leaves_the_day_alone(self):
        self.cover(295)
        self.say("/sendnow")  # 1am on the 19th: the day is already Day 295's
        self.assertEqual(self.photos(), ["Day 295's cover"])
        self.covers.tick(at("2026-11-18 15:00"))
        self.assertEqual(self.photos(), ["Day 295's cover"])
        self.say("/sendnow@example_story_bot")  # asked again, it goes again
        self.assertEqual(self.photos(), ["Day 295's cover"] * 2)

    def test_it_answers_only_its_chat_and_its_own_commands(self):
        self.cover(295)
        self.say("/sendnow", chat="999")
        self.say("/sendnowplease")
        self.say("Day 295")
        self.assertEqual(self.tg.calls, [])
        self.say("/start")
        self.assertTrue(self.tg.last_text().startswith("🌅 Daily Story Bot đã sẵn sàng!"))

    def test_with_no_chat_it_sends_no_one_anything(self):
        covers = x.Covers(self.store, self.tg, "", self.dir, SYDNEY)
        self.cover(295)
        covers.tick(at("2026-11-18 15:00"))
        self.assertEqual(self.tg.calls, [])
        self.assertEqual(covers.status["state"], "nochat")

    def test_a_chat_that_isnt_a_chat_id_gets_no_cover_and_the_day_stays_unsent(self):
        # Sent to "<your chat id>", Telegram's refusal settled the day: the cover was never sent.
        covers = x.Covers(self.store, self.tg, "<your chat id>", self.dir, SYDNEY)
        self.cover(295)
        with mock.patch.object(x, "log"):
            covers.tick(at("2026-11-18 15:00"))
        self.assertEqual(self.tg.calls, [])
        self.assertEqual(covers.status["state"], "badchat")
        self.assertIsNone(self.store.meta("cover_day"))

    def test_without_time_zone_data_it_sends_nothing_and_says_why(self):
        self.cover(295)
        with mock.patch.object(x, "load_zone", return_value=None):
            covers = x.Covers(self.store, self.tg, CHAT, self.dir)
        covers.tick()
        self.assertEqual(self.tg.calls, [])
        self.assertEqual(covers.status["state"], "nozone")
        self.assertIn("tzdata", covers.status["error"])

    def test_the_first_start_after_2am_leaves_todays_to_the_apps_script(self):
        # The day of the switch, the script has sent today's already; the server mustn't send it again.
        self.cover(295)
        self.cover(296)
        self.covers.first_start(at("2026-11-19 04:00"))  # 3pm on the 19th
        self.covers.tick(at("2026-11-19 04:01"))
        self.assertEqual(self.photos(), [])
        self.covers.tick(at("2026-11-19 15:00"))  # 2am on the 20th
        self.assertEqual(self.photos(), ["Day 296's cover"])
        self.covers.first_start(at("2026-11-20 04:00"))  # a restart after that changes nothing
        self.assertEqual(self.store.meta("cover_day"), "296")

    def test_a_first_start_before_2am_sends_that_day(self):
        self.cover(295)
        self.covers.first_start(at("2026-11-18 14:00"))  # 1am on the 19th
        self.covers.tick(at("2026-11-18 15:00"))
        self.assertEqual(self.photos(), ["Day 295's cover"])

    def test_its_poller_keeps_its_own_place_and_names_its_own_switch(self):
        self.store.set_meta("offset", 7)  # the song bot's
        poller = x.covers_poller(self.store, self.covers)
        self.tg.updates = [{"ok": True, "result": [{"update_id": 30, "message": {
            "message_id": 1, "chat": {"id": int(CHAT)}, "from": {"id": USER}, "text": "/start"}}]}]
        poller.once()
        self.assertEqual((self.store.meta("covers_offset"), self.store.meta("offset")), ("31", "7"))
        self.tg.updates = [{"ok": False, "error_code": 409, "description": "Conflict: can't use getUpdates method while "
                                                                             "webhook is active; use deleteWebhook to delete the webhook first"}]
        poller.once()
        self.assertIn("xrnins.py webhook-off --covers", poller.status["error"])

    def test_a_covers_token_thats_the_song_bots_starts_nothing(self):
        conf = {"token": "same", "chat": CHAT, "covers": {"token": "same", "chat": CHAT}}
        with mock.patch.object(x, "log"), mock.patch.object(x.threading, "Thread") as thread:
            self.assertIsNone(x.start_covers(self.store, conf, os.path.join(self.folder, "data"), "same"))
        thread.assert_not_called()


class CoverBotSetting(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.mkdtemp(prefix="xrnins-coverbot-")
        self.addCleanup(shutil.rmtree, self.folder)
        self.path = os.path.join(self.folder, "bot.json")
        with open(self.path, "w") as f:
            json.dump({"token": "song:token", "chat": CHAT}, f)

    def test_it_goes_under_covers_and_keeps_the_song_bot(self):
        x.set_covers_bot(self.path, " story:token ", f" {CHAT}\n")
        with open(self.path) as f:
            self.assertEqual(json.load(f), {"token": "song:token", "chat": CHAT,
                                            "covers": {"token": "story:token", "chat": CHAT}})
        self.assertEqual(os.stat(self.path).st_mode & 0o777, 0o600)

    def test_a_wrong_chat_or_the_song_bots_token_writes_nothing(self):
        for token, chat in (("story:token", "me"), ("song:token", CHAT), ("", CHAT)):
            with self.assertRaises(SystemExit):
                x.set_covers_bot(self.path, token, chat)
        with open(self.path) as f:
            self.assertNotIn("covers", json.load(f))


class SongBotSetting(unittest.TestCase):
    """`song-bot`, the song bot's setup: it asks for the token and the chat, as covers-bot does."""

    def setUp(self):
        self.folder = tempfile.mkdtemp(prefix="xrnins-songbot-")
        self.addCleanup(shutil.rmtree, self.folder)
        self.path = os.path.join(self.folder, "bot.json")

    def test_it_writes_the_song_bot_and_keeps_the_cover_bot(self):
        with open(self.path, "w") as f:
            json.dump({"token": "old:token", "chat": "1", "covers": {"token": "story:token", "chat": CHAT}}, f)
        x.set_song_bot(self.path, " song:token ", f" {CHAT}\n")
        with open(self.path) as f:
            self.assertEqual(json.load(f), {"token": "song:token", "chat": CHAT,
                                            "covers": {"token": "story:token", "chat": CHAT}})
        self.assertEqual(os.stat(self.path).st_mode & 0o777, 0o600)

    def test_a_first_bot_json_is_made_owner_only(self):
        x.set_song_bot(self.path, "song:token", CHAT)
        with open(self.path) as f:
            self.assertEqual(json.load(f), {"token": "song:token", "chat": CHAT})
        self.assertEqual(os.stat(self.path).st_mode & 0o777, 0o600)

    def test_a_chat_that_isnt_a_chat_id_or_the_cover_bots_token_writes_nothing(self):
        with open(self.path, "w") as f:
            json.dump({"covers": {"token": "story:token", "chat": CHAT}}, f)
        for token, chat in (("song:token", "<your chat id>"), ("song:token", ""), ("song:token", "12 34"),
                            ("story:token", CHAT), ("", CHAT)):
            with self.assertRaises(SystemExit):
                x.set_song_bot(self.path, token, chat)
        with open(self.path) as f:
            self.assertEqual(json.load(f), {"covers": {"token": "story:token", "chat": CHAT}})

    def test_the_command_asks_for_both(self):
        with mock.patch.object(x.getpass, "getpass", return_value="song:token"), \
                mock.patch("builtins.input", return_value=CHAT), mock.patch("sys.stdout", io.StringIO()):
            x.main(["song-bot", "--config", self.path])
        with open(self.path) as f:
            self.assertEqual(json.load(f), {"token": "song:token", "chat": CHAT})


class CoverUpload(unittest.TestCase):
    """The photo goes to Telegram as a form with the file in it, as the script's blob did."""

    def test_the_fields_and_the_file_arrive_whole(self):
        seen = {}

        class Telegram(BaseHTTPRequestHandler):
            def do_POST(self):
                seen["path"] = self.path
                seen["type"] = self.headers["Content-Type"]
                seen["body"] = self.rfile.read(int(self.headers["Content-Length"]))
                body = b'{"ok": true, "result": {"message_id": 1}}'
                self.send_response(200)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *a):
                pass

        srv = ThreadingHTTPServer(("127.0.0.1", 0), Telegram)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        self.addCleanup(srv.server_close)
        self.addCleanup(srv.shutdown)
        tg = x.Telegram("123:abc")
        tg.base = f"http://127.0.0.1:{srv.server_address[1]}"
        content = PNG + bytes(range(256)) + b"\r\n--"  # every byte, and what looks like a boundary's start
        answer = tg.upload("sendPhoto", {"chat_id": CHAT, "caption": "Day 295's cover"}, "photo", "Day_295.png", content)
        self.assertTrue(answer["ok"])
        self.assertEqual(seen["path"], "/bot123:abc/sendPhoto")
        form = email.parser.BytesParser(policy=email.policy.HTTP).parsebytes(
            b"Content-Type: " + seen["type"].encode() + b"\r\n\r\n" + seen["body"])
        parts = {p.get_param("name", header="content-disposition"): p for p in form.iter_parts()}
        self.assertEqual(parts["chat_id"].get_payload(decode=True), CHAT.encode())
        self.assertEqual(parts["caption"].get_payload(decode=True), b"Day 295's cover")
        self.assertEqual(parts["photo"].get_filename(), "Day_295.png")
        self.assertEqual(parts["photo"].get_content_type(), "image/png")
        self.assertEqual(parts["photo"].get_payload(decode=True), content)


class AddingCovers(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.mkdtemp(prefix="xrnins-addcovers-")
        self.addCleanup(shutil.rmtree, self.folder)
        self.dir = os.path.join(self.folder, "data", "covers")

    def zip_of(self, files):
        path = os.path.join(self.folder, "covers.zip")
        with zipfile.ZipFile(path, "w") as z:
            for name, content in files.items():
                z.writestr(name, content)
        return path

    def test_a_drive_zip_goes_into_the_folder_by_name(self):
        source = self.zip_of({
            "output_stories/Day_294.png": PNG + b"294",
            "output_stories/Day_295.png": PNG + b"295",
            "__MACOSX/output_stories/._Day_295.png": b"\x00\x05\x16\x07",
            "output_stories/notes.txt": b"made up",
            "output_stories/Day_296.png": b"not a png",
            "../../Day_297.png": PNG + b"297",  # a name with a path lands in the folder, nowhere else
        })
        r = x.add_covers(self.dir, source)
        self.assertEqual((r["added"], r["replaced"], len(r["skipped"])), (3, 0, 3))
        self.assertEqual(sorted(os.listdir(self.dir)), ["Day_294.png", "Day_295.png", "Day_297.png"])
        with open(os.path.join(self.dir, "Day_295.png"), "rb") as f:
            self.assertEqual(f.read(), PNG + b"295")
        self.assertEqual(os.stat(os.path.join(self.dir, "Day_295.png")).st_mode & 0o777, 0o600)
        self.assertFalse(os.path.exists(os.path.join(self.folder, "Day_297.png")))
        self.assertEqual(x.add_covers(self.dir, source)["replaced"], 3)

    def test_a_folder_works_too_and_an_oversized_file_is_skipped(self):
        src = os.path.join(self.folder, "src")
        os.makedirs(src)
        for name, content in {"Day_300.png": PNG, "Day_301.png": PNG + b"x" * x.COVER_MAX_BYTES}.items():
            with open(os.path.join(src, name), "wb") as f:
                f.write(content)
        r = x.add_covers(self.dir, src)
        self.assertEqual((r["added"], r["skipped"]), (1, ["Day_301.png"]))

    def test_the_summary_says_how_far_the_covers_go(self):
        os.makedirs(self.dir)
        for day in (290, 295, 296, 298):
            open(os.path.join(self.dir, f"Day_{day}.png"), "wb").close()
        self.assertEqual(x.covers_summary(self.dir, 295),
                         "Covers: Day 295 (today) to Day 298, the last on 22 Nov 2026; 1 more missing before the last")
        self.assertEqual(x.covers_summary(self.dir, 294),
                         "Covers: Day 294 (today) to Day 298, the last on 22 Nov 2026; today's (Day_294.png) is missing; "
                         "1 more missing before the last")
        self.assertEqual(x.covers_summary(self.dir, 299), f"Covers: none from Day 299 (today) on, in {self.dir}")


class DeployClone(unittest.TestCase):
    """deploy.sh in a throwaway clone of this repo, with an ssh that only notes it was called."""

    def setUp(self):
        import subprocess
        self.run_ = subprocess.run
        self.folder = tempfile.mkdtemp(prefix="xrnins-deploy-")
        self.addCleanup(shutil.rmtree, self.folder)
        repo = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        self.clone = os.path.join(self.folder, "repo")
        subprocess.run(["git", "clone", "-q", repo, self.clone], check=True)
        shutil.copy(os.path.join(repo, "server", "deploy.sh"), os.path.join(self.clone, "server"))  # as it is now
        # deploy.sh runs the tests first; these would run this test again.
        with open(os.path.join(self.clone, "server", "test_xrnins.py"), "w") as f:
            f.write("import unittest\n\n\nclass Stand(unittest.TestCase):\n    def test_in(self):\n        pass\n")
        bin_ = os.path.join(self.folder, "bin")
        os.makedirs(bin_)
        self.calls = os.path.join(self.folder, "ssh-calls")
        with open(os.path.join(bin_, "ssh"), "w") as f:
            f.write(f'#!/bin/sh\necho "$*" >> {self.calls}\ncat >/dev/null\nexit 1\n')
        os.chmod(os.path.join(bin_, "ssh"), 0o755)
        self.env = {**os.environ, "PATH": bin_ + os.pathsep + os.environ["PATH"]}

    def deploy(self, *args):
        # Its own stdin, not the test runner's, which the stand-in ssh would otherwise wait on.
        r = self.run_(["sh", os.path.join(self.clone, "server", "deploy.sh"), *args], env=self.env,
                      stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=60)
        return r.returncode, r.stdout + r.stderr, os.path.exists(self.calls)


class Deploying(DeployClone):
    def test_uncommitted_changes_to_what_goes_up_are_refused(self):
        # It copied the working tree as it was: a half-done edit went live with no commit naming it.
        with open(os.path.join(self.clone, "web", "app.js"), "a") as f:
            f.write("// half done\n")
        code, said, reached = self.deploy("somehost")
        self.assertEqual((code, reached), (1, False), said)
        self.assertIn("web/app.js", said)
        code, said, reached = self.deploy("--force", "somehost")
        self.assertTrue(reached, said)  # past the check, to the (stub) server
        self.assertIn("with uncommitted changes", said)

    def test_a_clean_tree_goes_up_and_says_which_commit(self):
        head = self.run_(["git", "-C", self.clone, "rev-parse", "--short", "HEAD"], capture_output=True, text=True).stdout.strip()
        code, said, reached = self.deploy("somehost")
        self.assertTrue(reached, said)
        self.assertIn(f"at {head}", said)


class APhone(DeployClone):
    """deploy.sh against a made-up phone: ssh runs each command here, in a home and a $PREFIX of its
    own, with sv, curl, tailscale, pip and python as stand-ins. What it writes there is read back."""

    FAKES = {
        "ssh": '#!/bin/sh\nshift\nexec sh -c "$*"\n',
        # runit's sv: a service it is told about must be there.
        "sv": """#!/bin/sh
echo "sv $*" >> "$HOME/calls"
while [ "${1#-}" != "$1" ]; do
    if [ "$1" = -w ]; then shift; fi
    shift
done
shift
for service; do
    case $service in
        /*) [ -d "$service" ] || exit 1 ;;
        *) [ -d "$SVDIR/$service" ] || exit 1 ;;
    esac
done
exit 0
""",
        # The program answers ok, except /xrnins/health while $HOME/other-on-port says another
        # program holds the port.
        "curl": """#!/bin/sh
for a; do url=$a; done
case $url in */xrnins/health) [ -e "$HOME/other-on-port" ] && { printf 'not found'; exit 0; } ;; esac
printf ok
""",
        # Funnel's paths, one "<path> <target>" a line in $HOME/funnel.
        "tailscale": """#!/bin/sh
echo "tailscale $*" >> "$HOME/calls"
paths=$HOME/funnel
touch "$paths"
case "$*" in
    "funnel status") echo "Funnel on"; cat "$paths" ;;
    "funnel --bg --set-path "*)
        grep -v "^$4 " "$paths" > "$paths.new" || true
        echo "$4 $5" >> "$paths.new"
        mv "$paths.new" "$paths" ;;
    *) exit 1 ;;
esac
""",
        "pip": "#!/bin/sh\nexit 0\n",
        # The bots' check at the end: never Telegram from here.
        "python": '#!/bin/sh\necho "python $*" >> "$HOME/calls"\necho "Bot: @made_up_bot"\n',
    }

    def setUp(self):
        super().setUp()
        self.home = os.path.join(self.folder, "home")
        self.prefix = os.path.join(self.folder, "usr")
        self.service = os.path.join(self.prefix, "var", "service")
        os.makedirs(self.home)
        os.makedirs(self.service)
        for name, body in self.FAKES.items():
            path = os.path.join(self.folder, "bin", name)
            with open(path, "w") as f:
                f.write(body)
            os.chmod(path, 0o755)
        self.env.update(HOME=self.home, PREFIX=self.prefix)
        self.guard(0)

    def guard(self, exits):
        """A stand-in for home-server's sv-guard on the phone, which notes it ran and exits [exits]."""
        bin_ = os.path.join(self.home, ".local", "bin")
        os.makedirs(bin_, exist_ok=True)
        with open(os.path.join(bin_, "sv-guard"), "w") as f:
            f.write(f'#!/bin/sh\necho "sv-guard $*" >> "$HOME/started"\necho "sv-guard $*" >> "$HOME/calls"\n'
                    f'exit {exits}\n')
        os.chmod(os.path.join(bin_, "sv-guard"), 0o755)

    def run_script(self, guard_exit):
        """The service's run script, run as runsv would, with sv-guard exiting [guard_exit] and a
        python that only notes how it was started."""
        self.guard(guard_exit)
        with open(os.path.join(self.folder, "bin", "python"), "w") as f:
            f.write('#!/bin/sh\necho "python $1" >> "$HOME/started"\n')
        os.chmod(os.path.join(self.folder, "bin", "python"), 0o755)
        started = os.path.join(self.home, "started")
        if os.path.exists(started):
            os.remove(started)
        r = self.run_(["sh", os.path.join(self.service, "xrnins", "run")], env=self.env, capture_output=True,
                      text=True, timeout=30)
        with open(started) as f:
            return r.returncode, f.read().splitlines()


class DeployingToAPhone(APhone):
    def test_a_new_service_clears_a_leftover_copy_off_its_port_before_it_starts(self):
        # Every other service's run script calls sv-guard just before its exec line; this one
        # didn't, so a copy left behind by a dead runsv held port 5239 and the new one crashed
        # once a second.
        code, said, _ = self.deploy("phone")
        self.assertEqual(code, 0, said)
        with open(os.path.join(self.service, "xrnins", "run")) as f:
            run = f.read()
        program = f"{self.home}/xrnins/xrnins.py"
        self.assertIn(f"{self.home}/.local/bin/sv-guard 5239 {program} || exit 1\nexec python {program} \\\n", run)
        self.assertEqual(self.run_script(0), (0, [f"sv-guard 5239 {program}", f"python {program}"]))
        self.assertEqual(self.run_script(1), (1, [f"sv-guard 5239 {program}"]))  # the port's taken: not started

    def test_a_new_service_writes_its_own_log_script(self):
        # It copied xrnwallet-sync's, so it failed on a phone without that service, and would
        # once xrnwallet-sync is renamed xrnwal-sync.
        code, said, _ = self.deploy("phone")
        self.assertEqual(code, 0, said)
        log_dir = f"{self.prefix}/var/log/sv/xrnins"
        with open(os.path.join(self.service, "xrnins", "log", "run")) as f:
            self.assertEqual(f.read(), f'#!{self.prefix}/bin/sh\nmkdir -p "{log_dir}"\nexec svlogd -tt "{log_dir}"\n')
        self.assertEqual(os.stat(os.path.join(self.service, "xrnins", "log", "run")).st_mode & 0o777, 0o755)
        self.assertEqual(sorted(os.listdir(self.service)), ["xrnins"])  # no half-built copy left

    def test_a_phone_without_sv_guard_gets_no_service(self):
        os.remove(os.path.join(self.home, ".local", "bin", "sv-guard"))
        code, said, _ = self.deploy("phone")
        self.assertEqual(code, 1, said)
        self.assertIn("phone/install-sv-guard", said)
        self.assertEqual(os.listdir(self.service), [])

    def test_an_update_restarts_the_service_and_leaves_its_run_script_alone(self):
        self.assertEqual(self.deploy("phone")[0], 0)
        run = os.path.join(self.service, "xrnins", "run")
        with open(run, "a") as f:
            f.write("# kept\n")
        code, said, _ = self.deploy("phone")
        self.assertEqual(code, 0, said)
        with open(run) as f:
            self.assertTrue(f.read().endswith("# kept\n"))
        with open(os.path.join(self.home, "calls")) as f:
            self.assertIn("sv restart xrnins", f.read().splitlines())

    SONG_TOKEN, COVER_TOKEN = "1234567890:made-up-song-bot-token", "9876543210:made-up-cover-bot-token"

    @staticmethod
    def write(path, text, mode=None):
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w") as f:
            f.write(text)
        if mode is not None:
            os.chmod(path, mode)

    @staticmethod
    def read(path):
        with open(path) as f:
            return f.read()

    def phone_calls(self):
        path = os.path.join(self.home, "calls")
        return self.read(path).splitlines() if os.path.exists(path) else []

    def a_server(self):
        """A phone as an earlier run left it: the songs (the latest in the -wal file), the covers,
        bot.json with both bots, and a page file the repo has since dropped."""
        data = os.path.join(self.home, "xrnins", "data")
        self.write(os.path.join(data, "xrnins.sqlite"), "the songs")
        self.write(os.path.join(data, "xrnins.sqlite-wal"), "the latest songs")
        self.write(os.path.join(data, "covers", "Day_300.png"), "a cover")
        self.write(os.path.join(self.home, ".config", "xrnins", "bot.json"), json.dumps(
            {"token": self.SONG_TOKEN, "chat": "100", "covers": {"token": self.COVER_TOKEN, "chat": "200"}}), 0o600)
        self.assertEqual(self.deploy("phone")[0], 0)
        self.write(os.path.join(self.home, "xrnins", "web", "dropped.js"), "a file the repo no longer has\n")

    def test_an_update_keeps_the_songs_the_covers_and_bot_json(self):
        self.a_server()
        songs = os.path.join(self.home, "xrnins", "data", "xrnins.sqlite")
        self.write(songs, "the songs and one more")
        code, said, _ = self.deploy("phone")
        self.assertEqual(code, 0, said)
        data = os.path.join(self.home, "xrnins", "data")
        self.assertEqual(sorted(os.listdir(data)), ["covers", "xrnins.sqlite", "xrnins.sqlite-wal"])
        self.assertEqual(self.read(songs), "the songs and one more")
        self.assertEqual(self.read(os.path.join(data, "xrnins.sqlite-wal")), "the latest songs")
        self.assertEqual(self.read(os.path.join(data, "covers", "Day_300.png")), "a cover")
        # The page is this repo's, whole.
        self.assertFalse(os.path.exists(os.path.join(self.home, "xrnins", "web", "dropped.js")))
        self.assertIn('<base href="/xrnins/">', self.read(os.path.join(self.home, "xrnins", "web", "index.html")))
        bot = os.path.join(self.home, ".config", "xrnins", "bot.json")
        self.assertEqual(json.loads(self.read(bot))["covers"]["token"], self.COVER_TOKEN)
        self.assertEqual(os.stat(bot).st_mode & 0o777, 0o600)
        self.assertEqual(sorted(os.listdir(self.service)), ["xrnins"])
        # Both bots are checked.
        program = f"{self.home}/xrnins/xrnins.py"
        self.assertIn(f"python {program} check --config {bot}", self.phone_calls())
        self.assertIn(f"python {program} check --covers --config {bot} --data {data}", self.phone_calls())
        did = said.split("What it did:")[1]
        for line in ("restarted xrnins with this program", "/health and /xrnins/health", "published /xrnins"):
            self.assertIn(line, did)

    def test_the_bots_tokens_are_never_printed(self):
        self.a_server()
        code, said, _ = self.deploy("phone")
        self.assertEqual(code, 0, said)
        for token in (self.SONG_TOKEN, self.COVER_TOKEN):
            for where, text in (("its output", said), ("the phone's commands", "\n".join(self.phone_calls())),
                                ("the run script", self.read(os.path.join(self.service, "xrnins", "run")))):
                self.assertNotIn(token.partition(":")[2], text, where)

    def test_a_fresh_phone_gets_its_path(self):
        code, said, _ = self.deploy("phone")
        self.assertEqual(code, 0, said)
        self.assertEqual(self.read(os.path.join(self.home, "funnel")).splitlines(), ["/xrnins http://127.0.0.1:5239"])
        self.assertIn("installed the xrnins service, on port 5239", said)

    def test_failing_tests_change_nothing(self):
        with open(os.path.join(self.clone, "server", "test_xrnins.py"), "w") as f:
            f.write("import unittest\n\n\nclass Stand(unittest.TestCase):\n    def test_out(self):\n        self.fail()\n")
        code, said, _ = self.deploy("phone")
        self.assertEqual(code, 1)
        self.assertIn("The tests failed", said)
        self.assertFalse(os.path.exists(os.path.join(self.home, "xrnins")))
        self.assertEqual(os.listdir(self.service), [])
        self.assertEqual(self.phone_calls(), [])

    def test_another_program_on_the_port_is_not_taken_for_this_one(self):
        # It answers /health as this one does, but not /xrnins/health.
        self.write(os.path.join(self.home, "other-on-port"), "")
        code, said, _ = self.deploy("phone")
        self.assertEqual(code, 1)
        self.assertIn("It answers /health but not /xrnins/health, so it isn't this program", said)
        self.assertFalse([c for c in self.phone_calls() if c.startswith("tailscale funnel --bg")])


def write_xlsx(path, sheets):
    """A minimal .xlsx: {name: {row number: [values]}}, strings inline."""
    def col(i):
        name = ""
        i += 1
        while i:
            i, r = divmod(i - 1, 26)
            name = chr(65 + r) + name
        return name

    with zipfile.ZipFile(path, "w") as z:
        names = list(sheets)
        z.writestr("xl/workbook.xml", '<workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" '
                   'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships"><sheets>'
                   + "".join(f'<sheet name="{n}" sheetId="{i + 1}" r:id="rId{i + 1}"/>' for i, n in enumerate(names))
                   + "</sheets></workbook>")
        z.writestr("xl/_rels/workbook.xml.rels", '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
                   + "".join(f'<Relationship Id="rId{i + 1}" Target="worksheets/sheet{i + 1}.xml"/>' for i in range(len(names)))
                   + "</Relationships>")
        for i, n in enumerate(names):
            rows = ""
            for number, values in sorted(sheets[n].items()):
                cells = ""
                for c, v in enumerate(values):
                    ref = f"{col(c)}{number}"
                    if isinstance(v, (int, float)):
                        cells += f'<c r="{ref}"><v>{v}</v></c>'
                    elif v is not None:
                        cells += f'<c r="{ref}" t="inlineStr"><is><t>{v}</t></is></c>'
                rows += f'<row r="{number}">{cells}</row>'
            z.writestr(f"xl/worksheets/sheet{i + 1}.xml",
                       f'<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"><sheetData>{rows}</sheetData></worksheet>')


class Importing(Base):
    def sheet(self):
        path = os.path.join(self.folder, "export.xlsx")
        write_xlsx(path, {
            "Dashboard": {1: ["Music Dashboard"]},
            "Songs": {1: [None, "Artist(s)", "Day No", "Genre"], 2: ["Early One", "Someone", -5, "VPOP"],
                      3: ["Second", "Alex Example", 1, "usuk"], 5: ["After A Gap", "Someone", 2, "Rock"]},
            "Onhold": {1: ["Title", "Artist(s)", "Note"], 2: ["Maybe", "", "check the key"]},
        })
        return path

    def test_rows_keep_their_sheet_row_as_their_id(self):
        report = x.import_xlsx(self.store, self.sheet())
        self.assertEqual((report["songs"], report["holds"], report["oddGenre"]), (3, 1, 1))
        self.assertEqual([(s["id"], s["title"], s["day"], s["genre"]) for s in self.store.songs()],
                         [(2, "Early One", -5, "VPOP"), (3, "Second", 1, "USUK"), (5, "After A Gap", 2, "ROCK")])
        self.assertEqual(self.store.holds()[0]["note"], "check the key")
        self.assertEqual(self.store.next_day(), 3)  # days below 1 don't count, as in the script
        self.assertEqual(self.song("New", "X")["id"], 6)

    def test_a_button_the_script_sent_still_works(self):
        x.import_xlsx(self.store, self.sheet())
        # The script's undo_<sheet row>_<hash of the title>.
        self.tap(f"undo_3_{x.short_hash('Second', 8)}")
        self.assertEqual(self.titles(), ["Early One", "After A Gap"])

    def test_it_wont_import_over_songs_without_being_told(self):
        x.import_xlsx(self.store, self.sheet())
        with self.assertRaises(SystemExit):
            x.import_xlsx(self.store, self.sheet())
        self.song("Extra", "X")
        x.import_xlsx(self.store, self.sheet(), replace=True)
        self.assertEqual(len(self.store.songs()), 3)


# ---- the YouTube playlist -----------------------------------------------------------------------------

PLAYLIST = "PLmadeup0000001"


class FakeYouTube:
    """YouTube's Data API as the playlist's keeper uses it: one playlist in memory, searches answered
    from a table of made-up videos, and every call written down."""

    def __init__(self):
        self.items = []  # [{"id", "video"}], in the playlist's order
        self.results = {}  # what's searched -> [(video, title, channel)], YouTube's order
        self.videos = {}  # video -> (title, channel), for videos.list
        self.gone = set()  # videos YouTube no longer has, or has made private: no one else can see them
        self.privacy = {}  # video -> its privacy as a playlist item says it, when not "public"
        self.refuse = {}  # video -> the YouTubeError an insert of it raises
        self.fail = {}  # (method, path) -> the YouTubeError it raises
        self.calls = []
        self.made = 0

    def request(self, method, path, params=None, body=None):
        params = params or {}
        self.calls.append((method, path, params, body))
        if (method, path) in self.fail:
            raise self.fail[(method, path)]
        if (method, path) == ("GET", "playlistItems"):
            if params["playlistId"] != PLAYLIST:
                raise x.YouTubeError(404, "playlistNotFound")
            start = int(params.get("pageToken") or 0)
            doc = {"items": [self.item(it) for it in self.items[start:start + 50]]}
            if start + 50 < len(self.items):
                doc["nextPageToken"] = str(start + 50)
            return doc
        if (method, path) == ("GET", "search"):
            return {"items": [{"id": {"kind": "youtube#video", "videoId": v}, "snippet": {"title": t, "channelTitle": c, "liveBroadcastContent": "none"}}
                              for v, t, c in self.results.get(params["q"], [])]}
        if (method, path) == ("GET", "videos"):
            known = {v: (t, c) for found in self.results.values() for v, t, c in found}
            known.update(self.videos)
            return {"items": [{"id": v, "snippet": {"title": known[v][0], "channelTitle": known[v][1]},
                               "status": {"privacyStatus": self.privacy.get(v, "public")}}
                              for v in params["id"].split(",") if v in known and v not in self.gone]}
        if (method, path) == ("POST", "playlistItems"):
            snippet = body["snippet"]
            video = snippet["resourceId"]["videoId"]
            if video in self.gone:
                raise x.YouTubeError(404, "videoNotFound", "Video not found.")
            if video in self.refuse:
                raise self.refuse[video]
            self.made += 1
            item = {"id": f"item{self.made}", "video": video}
            at = snippet.get("position")
            self.items.insert(len(self.items) if at is None else at, item)
            return {"id": item["id"]}
        if (method, path) == ("DELETE", "playlistItems"):
            found = [it for it in self.items if it["id"] == params["id"]]
            if not found:
                raise x.YouTubeError(404, "playlistItemNotFound")
            self.items.remove(found[0])
            return {}
        if (method, path) == ("PUT", "playlistItems"):
            found = next(it for it in self.items if it["id"] == body["id"])
            self.items.remove(found)
            self.items.insert(body["snippet"]["position"], found)
            return {"id": found["id"]}
        raise AssertionError(f"not a call the keeper makes: {method} {path}")

    def item(self, it):
        """A playlist item as YouTube lists it: a video gone private or deleted since has no date it
        was published, and a privacy other than public."""
        privacy = self.privacy.get(it["video"], "public")
        details = {"videoId": it["video"]}
        if privacy in ("public", "unlisted"):
            details["videoPublishedAt"] = "2026-01-29T00:00:00Z"
        return {"id": it["id"], "contentDetails": details, "status": {"privacyStatus": privacy}}

    def order(self):
        return [it["video"] for it in self.items]

    def count(self, method, path):
        return sum(1 for m, p, _, _ in self.calls if (m, p) == (method, path))


def vid(n):
    return f"madeup{n:05d}"  # 11 characters, as YouTube's ids are


class PlaylistBase(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.mkdtemp(prefix="xrnins-yt-")
        self.addCleanup(shutil.rmtree, self.folder)
        self.store = x.Store(os.path.join(self.folder, "data"))
        self.addCleanup(self.store.db.close)
        self.yt = FakeYouTube()
        self.keeper = x.Playlist(self.store, self.yt, PLAYLIST, zone=datetime.timezone.utc)
        self.waits = []
        self.keeper.pause = self.waits.append
        self.quiet = mock.patch.object(x, "log")
        self.quiet.start()
        self.addCleanup(self.quiet.stop)

    def song(self, day, title=None, artist="Alex Example", video=None):
        """A made-up song whose search finds [video] (vid(day) unless said) as YouTube's top result."""
        title = title or f"Song {day}"
        song = self.store.add_song(title, artist, "VPOP", day)
        self.found(song, video or vid(day))
        return song

    def found(self, song, video):
        self.yt.results[x.song_query(song)] = [(video, f"{song['artists']} - {song['title']} (Official Video)", song["artists"])]

    def row(self, song):
        return self.store.youtube().get(song["id"])

    def next_day(self):
        self.store.set_meta("yt_quota", json.dumps({"day": "2000-01-01", "used": x.YT_BUDGET}))


class PlaylistKeeping(PlaylistBase):
    def test_a_song_added_from_a_link_goes_in_with_its_video_and_no_search(self):
        self.song(1)
        self.keeper.once()
        song = self.store.add_song("From A Link", "Alex Example", "VPOP", video={"video": vid(9), "name": "Alex Example - From A Link",
                                                                                 "channel": "Alex Example"})
        self.found(song, vid(10))
        self.keeper.once()
        self.assertEqual(self.yt.order(), [vid(1), vid(9)])
        self.assertEqual((self.yt.count("GET", "search"), self.yt.count("GET", "videos")), (1, 0))  # Song 1's search only
        self.assertTrue(self.row(song)["item"])

    def test_every_song_goes_in_in_day_order(self):
        for day in (3, 1, 2):
            self.song(day)
        self.assertEqual(self.keeper.once(), x.YT_CHECK_S)
        self.assertEqual(self.yt.order(), [vid(1), vid(2), vid(3)])
        self.assertEqual((self.keeper.status["state"], self.keeper.status["inList"], self.keeper.status["songs"]), ("ok", 3, 3))
        self.assertEqual(self.yt.count("GET", "search"), 3)
        # A second pass with nothing new reads nothing and spends nothing.
        calls = len(self.yt.calls)
        self.keeper.once()
        self.assertEqual(len(self.yt.calls), calls)

    def test_the_newest_go_in_first_and_the_rest_once_the_quota_comes_back(self):
        for day in (1, 2, 3, 4):
            self.song(day)
        self.keeper.budget = 1 + 2 * 150  # the read, then two songs' search and insert
        wait = self.keeper.once()
        self.assertGreater(wait, 60)
        self.assertEqual(self.keeper.status["state"], "quota")
        self.assertEqual(self.yt.order(), [vid(3), vid(4)])
        self.assertEqual(self.keeper.status["inList"], 2)
        calls = len(self.yt.calls)
        self.keeper.once()  # woken by a change before midnight: it doesn't even ask
        self.assertEqual(len(self.yt.calls), calls)
        self.next_day()
        self.keeper.once()
        self.assertEqual(self.yt.order(), [vid(1), vid(2), vid(3), vid(4)])

    def test_youtube_saying_the_quota_is_spent_stops_it_for_the_day(self):
        self.song(1)
        self.yt.fail[("GET", "search")] = x.YouTubeError(403, "quotaExceeded", "The request cannot be completed")
        self.keeper.once()
        self.assertEqual(self.keeper.status["state"], "quota")
        self.assertEqual(self.keeper.used(), self.keeper.budget)
        del self.yt.fail[("GET", "search")]
        calls = len(self.yt.calls)
        self.keeper.once()
        self.assertEqual(len(self.yt.calls), calls)

    def test_a_renamed_song_gets_its_new_video_in_the_same_place(self):
        songs = [self.song(day) for day in (1, 2, 3)]
        self.keeper.once()
        renamed = self.store.update("songs", songs[1]["id"], {"title": "Another Name"})
        self.found(renamed, vid(99))
        self.keeper.once()
        self.assertEqual(self.yt.order(), [vid(1), vid(99), vid(3)])
        self.assertEqual(self.row(renamed)["name"], "Alex Example - Another Name (Official Video)")

    def test_a_deleted_song_takes_its_video_with_it(self):
        songs = [self.song(day) for day in (1, 2)]
        self.keeper.once()
        self.store.delete("songs", songs[0]["id"])
        self.keeper.once()
        self.assertEqual(self.yt.order(), [vid(2)])
        self.assertIsNone(self.row(songs[0]))

    def test_a_song_moved_to_another_day_moves_its_video_and_nothing_else(self):
        songs = [self.song(day) for day in (1, 2, 3, 4)]
        self.keeper.once()
        self.store.update("songs", songs[0]["id"], {"day": 9})
        self.store.update("songs", songs[3]["id"], {"day": 0})
        self.keeper.once()
        self.assertEqual(self.yt.order(), [vid(4), vid(2), vid(3), vid(1)])
        self.assertEqual(self.yt.count("PUT", "playlistItems"), 2)
        self.assertEqual(self.yt.count("GET", "search"), 4)  # the same songs: nothing searched again

    def test_a_video_taken_out_on_youtube_stays_out_till_the_page_puts_it_back(self):
        songs = [self.song(day) for day in (1, 2, 3)]
        self.keeper.once()
        self.yt.items = [it for it in self.yt.items if it["video"] != vid(2)]
        self.keeper.items = None  # as when it reads the playlist again, every six hours
        self.keeper.once()
        self.assertEqual(self.yt.order(), [vid(1), vid(3)])
        self.assertTrue(self.row(songs[1])["skip"])
        self.store.set_youtube(songs[1]["id"], manual=0, query="", skip=0, note="")  # the page's "search again"
        self.keeper.once()
        self.assertEqual(self.yt.order(), [vid(1), vid(2), vid(3)])

    def test_leaving_a_song_out_on_the_page_takes_its_video_out(self):
        songs = [self.song(day) for day in (1, 2)]
        self.keeper.once()
        self.store.set_youtube(songs[0]["id"], skip=1)
        self.keeper.once()
        self.assertEqual(self.yt.order(), [vid(2)])

    def test_a_video_set_by_hand_stays_through_a_rename(self):
        song = self.song(1)
        self.keeper.once()
        self.yt.videos[vid(50)] = ("The Right Upload", "Alex Example")
        self.store.set_youtube(song["id"], video=vid(50), name="", channel="", manual=1)
        self.keeper.once()
        self.assertEqual(self.yt.order(), [vid(50)])
        self.assertEqual(self.row(song)["name"], "The Right Upload")
        self.store.update("songs", song["id"], {"title": "Renamed"})
        searches = self.yt.count("GET", "search")
        self.keeper.once()
        self.assertEqual((self.yt.order(), self.yt.count("GET", "search")), ([vid(50)], searches))

    def test_a_video_youtube_doesnt_have_is_marked_and_not_tried_again(self):
        by_hand, found = self.song(1), self.song(2)
        self.store.set_youtube(by_hand["id"], video=vid(60), manual=1)  # no such video
        self.yt.gone.add(vid(2))  # deleted since the search
        self.keeper.once()
        self.assertEqual(self.yt.order(), [])
        self.assertEqual((self.row(by_hand)["note"], self.row(found)["note"]), ("unavailable", "unavailable"))
        self.assertEqual(self.keeper.status["state"], "ok")
        calls = len(self.yt.calls)
        self.keeper.once()
        self.assertEqual(len(self.yt.calls), calls)
        renamed = self.store.update("songs", found["id"], {"title": "Song Two"})  # a found one, renamed: searched again
        self.found(renamed, vid(22))
        self.keeper.once()
        self.assertEqual((self.yt.order(), self.row(renamed)["note"], self.row(by_hand)["note"]), ([vid(22)], "", "unavailable"))

    def test_a_video_youtube_refuses_is_marked_with_its_reason_and_the_rest_go_in(self):
        # YouTube refused one insert with something other than videoNotFound, and the pass ended
        # there, every pass: the older songs never went in, and each pass spent 50 units on it.
        songs = [self.song(day) for day in (1, 2, 3)]
        self.yt.refuse[vid(2)] = x.YouTubeError(400, "failedPrecondition", "Precondition check failed.")
        self.assertEqual(self.keeper.once(), x.YT_CHECK_S)
        self.assertEqual(self.yt.order(), [vid(1), vid(3)])
        self.assertEqual(self.keeper.status["state"], "ok")
        self.assertEqual((self.row(songs[1])["note"], self.row(songs[1])["item"]), ("failedPrecondition", ""))
        self.assertEqual(x.youtube_view(self.row(songs[1]))["note"], "failedPrecondition")
        calls = len(self.yt.calls)
        self.keeper.once()
        self.assertEqual(len(self.yt.calls), calls)  # not tried again
        self.yt.videos[vid(20)] = ("Another Upload", "Alex Example")
        self.store.set_youtube(songs[1]["id"], video=vid(20), name="", channel="", manual=1, skip=0, note="")  # pasted
        self.keeper.once()
        self.assertEqual(self.yt.order(), [vid(1), vid(20), vid(3)])

    def test_the_playlist_refusing_every_video_isnt_put_on_the_songs(self):
        # A refusal of the playlist itself (or one not known to be) would mark every song in turn:
        # after a few in a row with nothing going in, it's taken as the playlist's, the songs it
        # marked are tried again later, and the pass ends there.
        songs = [self.song(day) for day in range(1, 7)]
        for n in range(1, 7):
            self.yt.refuse[vid(n)] = x.YouTubeError(403, "forbidden", "Forbidden")
        self.assertEqual(self.keeper.once(), x.YT_RETRY_S)
        self.assertEqual(self.keeper.status["state"], "error")
        self.assertEqual(self.yt.count("POST", "playlistItems"), x.YT_REFUSED_IN_A_ROW)
        for song in songs:
            self.assertEqual((self.row(song) or {"note": ""})["note"], "", song["day"])
        self.keeper.once()  # still refused: the first try ends the pass
        self.assertEqual(self.yt.count("POST", "playlistItems"), x.YT_REFUSED_IN_A_ROW + 1)
        self.yt.refuse.clear()
        self.keeper.once()
        self.assertEqual(self.yt.order(), [vid(n) for n in range(1, 7)])
        self.assertEqual(self.keeper.status["state"], "ok")

    def test_the_playlists_own_refusals_end_the_pass_without_marking_a_song(self):
        for reason in ("playlistContainsMaximumNumberOfVideos", "invalidPlaylistItemPosition"):
            with self.subTest(reason=reason):
                self.setUp()
                song = self.song(1)
                self.yt.refuse[vid(1)] = x.YouTubeError(400, reason)
                self.keeper.once()
                self.assertEqual(self.keeper.status["state"], "error")
                self.assertEqual(self.row(song)["note"], "")
                del self.yt.refuse[vid(1)]
                self.keeper.once()
                self.assertEqual((self.yt.order(), self.keeper.status["state"]), ([vid(1)], "ok"))
                # A place past the end: the playlist was shorter than last read, so it's read again.
                self.assertEqual(self.yt.count("GET", "playlistItems"), 2 if reason == "invalidPlaylistItemPosition" else 1)

    def test_a_video_made_private_or_deleted_after_it_went_in_is_marked_and_taken_out(self):
        # Only a video that couldn't go in, or a pasted one, was found to be gone: one made private
        # or deleted after it was in the playlist kept its ▶ for good, as a "Private video" there.
        songs = [self.song(day) for day in (1, 2, 3, 4)]
        self.keeper.once()
        self.yt.gone |= {vid(2), vid(3), vid(4)}
        self.yt.privacy.update({vid(2): "private", vid(3): "privacyStatusUnspecified"})  # vid(4): not in the playlist's own word
        self.yt.privacy[vid(1)] = "private"  # the owner's own upload, made private: they still see it
        self.keeper.read_at -= x.YT_CHECK_S + 1  # the playlist is read again every 6 hours
        searches = self.yt.count("GET", "search")
        self.assertEqual(self.keeper.once(), x.YT_CHECK_S)
        self.assertEqual(self.yt.order(), [vid(1), vid(4)])
        self.assertEqual([self.row(s)["note"] for s in songs], ["", "unavailable", "unavailable", ""])
        view = x.youtube_view(self.row(songs[1]))
        self.assertEqual((view["note"], view["inList"]), ("unavailable", False))
        self.assertEqual(self.yt.count("GET", "videos"), 1)  # the two that looked gone, in one call
        self.assertEqual((self.keeper.status["state"], self.keeper.status["inList"]), ("ok", 2))
        self.assertEqual(self.yt.count("GET", "search"), searches)  # it waits for a new link, as for one that can't go in
        calls = len(self.yt.calls)
        self.keeper.once()
        self.assertEqual(len(self.yt.calls), calls)

    def test_videos_already_in_the_playlist_are_taken_and_the_rest_left_alone(self):
        self.yt.items = [{"id": "byhand1", "video": vid(70)}, {"id": "byhand2", "video": vid(2)}]
        self.song(1)
        self.song(2)
        self.keeper.once()
        self.assertEqual(self.yt.order(), [vid(70), vid(1), vid(2)])
        self.assertEqual(self.yt.count("POST", "playlistItems"), 1)

    def test_a_song_with_no_video_found_isnt_searched_again_till_it_changes(self):
        song = self.store.add_song("Nothing Like It", "Nobody", "VPOP", 1)
        self.keeper.once()
        self.keeper.once()
        self.assertEqual(self.yt.count("GET", "search"), 1)
        self.assertEqual((self.row(song)["video"], self.row(song)["query"]), ("", "Nothing Like It Nobody"))

    def test_a_lost_sign_in_and_a_missing_playlist_are_said(self):
        self.yt.fail[("GET", "playlistItems")] = x.YouTubeError(400, "signin", "Token has been expired or revoked.")
        self.assertEqual(self.keeper.once(), 3600)
        self.assertEqual(self.keeper.status["state"], "signin")
        self.yt.fail[("GET", "playlistItems")] = x.YouTubeError(404, "playlistNotFound")
        self.keeper.once()
        self.assertEqual(self.keeper.status["state"], "noplaylist")
        self.yt.fail[("GET", "playlistItems")] = x.YouTubeError(0, "unreachable", "timed out")
        self.assertEqual(self.keeper.once(), x.YT_RETRY_S)
        self.assertEqual(self.keeper.status["state"], "unreachable")

    def test_a_change_youtube_drops_as_busy_is_sent_again(self):
        # On the first run 13 songs went in, then YouTube answered the 14th with 409 "The operation
        # was aborted", and the pass ended as an error, with a banner, for 15 minutes.
        for day in (1, 2, 3):
            self.song(day)
        real, refusals = self.yt.request, [2]

        def busy(method, path, params=None, body=None):
            if method == "POST" and refusals[0]:
                refusals[0] -= 1
                raise x.YouTubeError(409, "SERVICE_UNAVAILABLE", "The operation was aborted.")
            return real(method, path, params, body)
        self.yt.request = busy
        self.assertEqual(self.keeper.once(), x.YT_CHECK_S)
        self.assertEqual(self.yt.order(), [vid(1), vid(2), vid(3)])
        self.assertEqual(self.keeper.status["state"], "ok")
        self.assertIn(x.YT_PAUSE_S, self.waits)
        self.assertIn(2 * x.YT_PAUSE_S, self.waits)

    def test_changes_go_a_second_apart(self):
        for day in (1, 2):
            self.song(day)
        with mock.patch.object(x.time, "monotonic", return_value=1000.0):
            self.keeper.once()
        self.assertEqual(self.waits, [0.0, x.YT_WRITE_GAP_S])  # the first at once, the second a second later

    def test_still_busy_after_every_try_comes_back_in_minutes_without_a_banner(self):
        self.song(1)
        self.yt.fail[("POST", "playlistItems")] = x.YouTubeError(409, "SERVICE_UNAVAILABLE", "The operation was aborted.")
        self.assertEqual(self.keeper.once(), x.YT_BUSY_S)
        self.assertEqual(self.keeper.status["state"], "busy")
        self.assertEqual(self.yt.count("POST", "playlistItems"), x.YT_TRIES)
        self.assertEqual(self.yt.count("GET", "search"), 1)  # the video found is kept: not searched again
        del self.yt.fail[("POST", "playlistItems")]
        self.keeper.once()
        self.assertEqual((self.yt.order(), self.yt.count("GET", "search")), ([vid(1)], 1))

    def test_a_youtube_that_stays_busy_is_asked_less_and_less_often(self):
        self.song(1)
        self.yt.fail[("POST", "playlistItems")] = x.YouTubeError(409, "SERVICE_UNAVAILABLE", "The operation was aborted.")
        waits = [self.keeper.once() for _ in range(6)]
        self.assertEqual(waits, [x.YT_BUSY_S, 2 * x.YT_BUSY_S, 4 * x.YT_BUSY_S, 8 * x.YT_BUSY_S, x.YT_BUSY_MAX_S, x.YT_BUSY_MAX_S])
        del self.yt.fail[("POST", "playlistItems")]
        self.assertEqual(self.keeper.once(), x.YT_CHECK_S)
        self.song(2)
        self.yt.fail[("POST", "playlistItems")] = x.YouTubeError(409, "SERVICE_UNAVAILABLE", "The operation was aborted.")
        self.assertEqual(self.keeper.once(), x.YT_BUSY_S)  # busy again after a good pass: from the start

    def test_a_busy_day_leaves_most_of_the_days_units(self):
        # Each busy pass tried the change 3 times (150 units) and came back in 5 minutes: busy for
        # 5 hours, the day's 9,000 were gone, and that day's new song waited for the next.
        self.song(1)
        self.yt.fail[("POST", "playlistItems")] = x.YouTubeError(409, "SERVICE_UNAVAILABLE", "The operation was aborted.")
        waited = 0
        while waited < 86400:
            waited += self.keeper.once()
            self.assertEqual(self.keeper.status["state"], "busy")
        self.assertLessEqual(self.keeper.used(), x.YT_BUSY_BUDGET + 100 + 24 * 50 + 1)
        posts = self.yt.count("POST", "playlistItems")
        self.keeper.once()
        self.assertEqual(self.yt.count("POST", "playlistItems"), posts + 1)  # past the busy budget: once a pass
        del self.yt.fail[("POST", "playlistItems")]
        self.keeper.once()
        self.assertEqual((self.yt.order(), self.keeper.status["state"]), ([vid(1)], "ok"))

    def test_a_server_error_on_a_change_isnt_sent_twice(self):
        # After a 5xx the change may have been made: sending it again could put the video in twice.
        self.song(1)
        self.yt.fail[("POST", "playlistItems")] = x.YouTubeError(503, "backendError")
        self.keeper.once()
        self.assertEqual(self.yt.count("POST", "playlistItems"), 1)
        self.yt.fail[("GET", "search")] = x.YouTubeError(503, "backendError")
        self.song(2)
        self.keeper.once()
        self.assertEqual(self.yt.count("GET", "search"), 1 + x.YT_TRIES)  # a read is safe to repeat

    def test_a_video_whose_removal_may_have_gone_through_isnt_taken_for_one_taken_out_on_youtube(self):
        # A renamed song's old video comes out before its new one goes in. YouTube answered that
        # removal with a 5xx, having made it, and the playlist was read again before the removal
        # was tried once more (the day's units ran out first, and a playlist is read again after
        # 6 hours): the old video's absence was taken for the owner taking it out, so the song
        # stayed out of the playlist for good.
        songs = [self.song(day) for day in (1, 2)]
        self.keeper.once()
        renamed = self.store.update("songs", songs[0]["id"], {"title": "Another Name"})
        self.found(renamed, vid(99))
        real = self.yt.request

        def made_then_failed(method, path, params=None, body=None):
            answer = real(method, path, params, body)
            if method == "DELETE":
                self.yt.request = real
                raise x.YouTubeError(503, "backendError")
            return answer
        self.yt.request = made_then_failed
        self.keeper.once()
        self.assertEqual(self.yt.order(), [vid(2)])
        self.keeper.read_at -= x.YT_CHECK_S + 1  # the next pass comes after the quota's night
        self.keeper.once()
        self.assertEqual(self.yt.order(), [vid(99), vid(2)])
        self.assertFalse(self.row(renamed)["skip"])

    def test_a_video_that_may_have_gone_in_is_looked_for_before_it_goes_in_again(self):
        # YouTube answered an insert with a 5xx, or not at all, having made it. The next pass went
        # by the playlist as last read, didn't see the video, and put it in a second time; the first
        # copy, no song's, then stayed for good as one put there by hand.
        for failure in (x.YouTubeError(503, "backendError"), x.YouTubeError(0, "unreachable", "TimeoutError: timed out")):
            with self.subTest(failure=str(failure)):
                self.setUp()
                song = self.song(1)
                real = self.yt.request

                def made_then_failed(method, path, params=None, body=None):
                    answer = real(method, path, params, body)
                    if method == "POST":
                        self.yt.request = real
                        raise failure
                    return answer
                self.yt.request = made_then_failed
                self.keeper.once()
                self.assertEqual(self.yt.order(), [vid(1)])
                self.keeper.once()
                self.assertEqual(self.yt.order(), [vid(1)])
                self.assertEqual(self.row(song)["item"], self.yt.items[0]["id"])
                self.assertEqual(self.keeper.status["state"], "ok")

    def test_a_playlist_sorted_on_youtube_still_gets_every_song(self):
        self.song(1)
        self.keeper.once()
        self.song(2)
        real = self.yt.request

        def unsorted(method, path, params=None, body=None):
            if method == "POST" and "position" in body["snippet"]:
                raise x.YouTubeError(400, "manualSortRequired")
            return real(method, path, params, body)
        self.yt.request = unsorted
        self.store.add_song("Song 0", "Alex Example", "VPOP", 0)
        self.found(self.store.songs()[-1], vid(0))
        self.keeper.once()
        self.assertEqual(sorted(self.yt.order()), [vid(0), vid(1), vid(2)])
        self.assertEqual(self.keeper.status["state"], "ok")

    def test_a_video_set_on_the_page_during_a_search_isnt_overwritten_by_it(self):
        song = self.song(1)
        real = self.yt.request

        def slow(method, path, params=None, body=None):
            if path == "search":  # the owner pastes a link while YouTube is being asked
                self.store.set_youtube(song["id"], video=vid(80), name="", channel="", manual=1, skip=0, note="")
            return real(method, path, params, body)
        self.yt.request = slow
        self.yt.videos[vid(80)] = ("Pasted", "Alex Example")
        self.keeper.once()
        self.assertEqual(self.row(song)["video"], vid(80))
        self.keeper.once()
        self.assertEqual(self.yt.order(), [vid(80)])

    def test_a_replacing_import_keeps_each_songs_video_with_the_song_not_its_id(self):
        # A song's id is its row in the sheet, so a replace gives the ids to other songs when rows
        # moved; the videos were kept by id: a video picked by hand went to the song on its old row.
        path = os.path.join(self.folder, "export.xlsx")
        head = [None, "Artist(s)", "Day No", "Genre"]
        write_xlsx(path, {"Songs": {1: head, 2: ["Early One", "Someone", -5, "VPOP"], 3: ["Second", "Alex Example", 1, "USUK"],
                                    4: ["Third", "Alex Example", 2, "VPOP"]}})
        x.import_xlsx(self.store, path)
        early, second, third = self.store.songs()
        self.found(early, vid(11))
        self.found(third, vid(13))
        self.yt.videos[vid(30)] = ("Second (Picked By Hand)", "Alex Example")
        self.store.set_youtube(second["id"], video=vid(30), manual=1)
        self.keeper.once()
        self.assertEqual(self.yt.order(), [vid(11), vid(30), vid(13)])
        # A row added above, and Third gone: every song is a row further down, or out.
        write_xlsx(path, {"Songs": {1: head, 2: ["Inserted Above", "Someone", -6, "VPOP"], 3: ["Early One", "Someone", -5, "VPOP"],
                                    4: ["Second", "Alex Example", 1, "USUK"]}})
        report = x.import_xlsx(self.store, path, replace=True)
        self.assertEqual((report["videos"], report["videosOut"]), (2, 1))
        above = self.store.song(2)
        self.found(above, vid(14))
        searches = self.yt.count("GET", "search")
        self.keeper.once()
        self.assertEqual(self.yt.order(), [vid(14), vid(11), vid(30)])
        self.assertEqual((self.row(self.store.song(3))["video"], self.row(self.store.song(4))["video"]), (vid(11), vid(30)))
        self.assertTrue(self.row(self.store.song(4))["manual"])
        self.assertEqual(self.yt.count("GET", "search"), searches + 1)  # only the new song is searched
        self.assertEqual(set(self.store.youtube()), {2, 3, 4})

    def test_the_same_song_twice_keeps_each_days_video(self):
        path = os.path.join(self.folder, "export.xlsx")
        head = [None, "Artist(s)", "Day No", "Genre"]
        write_xlsx(path, {"Songs": {1: head, 2: ["Again", "Alex Example", 1, "VPOP"], 3: ["Again", "Alex Example", 9, "VPOP"]}})
        x.import_xlsx(self.store, path)
        first, later = self.store.songs()
        self.store.set_youtube(first["id"], video=vid(1), manual=1)
        self.store.set_youtube(later["id"], video=vid(9), manual=1)
        write_xlsx(path, {"Songs": {1: head, 2: ["Again", "Alex Example", 9, "VPOP"], 3: ["Again", "Alex Example", 1, "VPOP"]}})
        x.import_xlsx(self.store, path, replace=True)
        self.assertEqual({s["day"]: self.row(s)["video"] for s in self.store.songs()}, {1: vid(1), 9: vid(9)})

    def test_songs_changing_wake_it_and_holds_dont(self):
        song = self.store.add_song("Wake", "Alex Example", "VPOP", 1)
        for change in (lambda: self.store.update("songs", song["id"], {"title": "Woken"}),
                       lambda: self.store.delete("songs", song["id"])):
            self.assertTrue(self.store.dirty.is_set())
            self.store.dirty.clear()
            change()
        self.assertTrue(self.store.dirty.is_set())
        self.store.dirty.clear()
        hold = self.store.add_hold("Later", "", "")
        self.store.update("holds", hold["id"], {"title": "Much later", "artists": "", "note": ""})
        self.assertFalse(self.store.dirty.is_set())


class PickingTheVideo(unittest.TestCase):
    def pick(self, song, results):
        best = max(enumerate(results), key=lambda r: x.video_score(song, r[0], *r[1]))
        return best[1][0]

    def test_the_song_over_its_covers_karaoke_and_remixes(self):
        song = {"title": "Đêm Trăng", "artists": "Ca Sĩ Mẫu", "genre": "VPOP"}
        results = [("Đêm Trăng - Cover by Someone Else", "Someone Else"), ("Karaoke Đêm Trăng Tone Nữ", "KTV Mẫu"),
                   ("Đêm Trăng (Lofi Remix)", "Chill Mẫu"), ("Đêm Trăng", "Ca Sĩ Mẫu - Topic"), ("Đêm Trăng | Ca Sĩ Mẫu | Official MV", "Ca Sĩ Mẫu")]
        self.assertIn(self.pick(song, results), ("Đêm Trăng", "Đêm Trăng | Ca Sĩ Mẫu | Official MV"))

    def test_a_word_in_the_songs_own_title_isnt_held_against_it(self):
        song = {"title": "Live Forever", "artists": "Made Up Band", "genre": "USUK"}
        self.assertEqual(self.pick(song, [("Some Other Song", "Made Up Band"), ("Made Up Band - Live Forever", "MadeUpBandVEVO")]),
                         "Made Up Band - Live Forever")
        piece = {"title": "Field Theme", "artists": "Game Composer", "genre": "INST"}
        self.assertEqual(self.pick(piece, [("Field Theme (Instrumental)", "Game Composer"), ("Field Theme Piano Cover", "Fan")]),
                         "Field Theme (Instrumental)")

    def test_japanese_titles_match_inside_their_brackets(self):
        song = {"title": "夜の歌", "artists": "Made Up Unit", "genre": "JPOP"}
        self.assertEqual(self.pick(song, [("【歌ってみた】夜の歌 cover", "Fan"), ("Made Up Unit「夜の歌」Official Music Video", "Made Up Unit")]),
                         "Made Up Unit「夜の歌」Official Music Video")

    def test_links_of_every_kind_name_their_video(self):
        for link in ("madeup00001", "https://www.youtube.com/watch?v=madeup00001", "https://youtu.be/madeup00001?si=x",
                     "https://music.youtube.com/watch?v=madeup00001&list=PLmadeup0000001", "youtube.com/shorts/madeup00001",
                     " https://m.youtube.com/watch?feature=share&v=madeup00001 "):
            self.assertEqual(x.video_id(link), "madeup00001", link)
        for link in ("", "https://www.youtube.com/watch?v=short", "https://example.com/", "madeup000012"):
            self.assertIsNone(x.video_id(link), link)
        self.assertEqual(x.playlist_id("https://www.youtube.com/playlist?list=PLmadeup0000001"), PLAYLIST)
        self.assertEqual(x.playlist_id(PLAYLIST), PLAYLIST)
        self.assertIsNone(x.playlist_id("https://www.youtube.com/watch?v=madeup00001"))


class FakeGoogle:
    """Google's sign-in and API over HTTP, as http_json sees them: answers queued per URL."""

    def __init__(self):
        self.answers = {}
        self.calls = []

    def queue(self, url, *answers):
        self.answers.setdefault(url, []).extend(answers)

    def __call__(self, method, url, form=None, body=None, headers=None, timeout=30):
        self.calls.append((method, url, form, body, headers))
        base = url.partition("?")[0]
        queue = self.answers.get(base) or []
        if not queue:
            raise AssertionError(f"nothing queued for {method} {base}")
        return queue.pop(0)


class GoogleAnswers(unittest.TestCase):
    def test_an_answer_cut_short_is_no_answer(self):
        # As with Telegram's: IncompleteRead isn't an OSError, so it went past http_json, and the
        # keeper's pass ended as "error", with a banner on the page, not "unreachable".
        folder = tempfile.mkdtemp(prefix="xrnins-yt-")
        self.addCleanup(shutil.rmtree, folder)
        store = x.Store(folder)
        self.addCleanup(store.db.close)
        store.add_song("Song 1", "Alex Example", "VPOP", 1)
        keeper = x.Playlist(store, x.YouTubeApi("id", "secret", "refresh"), PLAYLIST, zone=datetime.timezone.utc)
        keeper.pause = lambda s: None
        with mock.patch.object(x.urllib.request, "urlopen", return_value=CutShort()), mock.patch.object(x, "log"):
            status, doc = x.http_json("POST", x.YT_TOKEN_URL, form={"grant_type": "refresh_token"})
            self.assertEqual(keeper.once(), x.YT_RETRY_S)
        self.assertEqual(status, 0)
        self.assertEqual(doc["error"]["message"], "IncompleteRead: IncompleteRead(9 bytes read, 90 more expected)")
        self.assertEqual(keeper.status["state"], "unreachable")

    def test_a_refusal_cut_short_keeps_its_code(self):
        # The connection dropping while a 503's body was read raised out of http_json, past the
        # keeper's own handling of a change that may have been made: the playlist wasn't read again,
        # and a video that had gone in went in a second time.
        err = x.urllib.error.HTTPError(x.YT_API, 503, "Service Unavailable", {}, None)
        err.read = mock.Mock(side_effect=ConnectionResetError(104, "Connection reset by peer"))
        with mock.patch.object(x.urllib.request, "urlopen", side_effect=err):
            self.assertEqual(x.http_json("POST", x.YT_API, body={}), (503, {}))
        api = x.YouTubeApi("id", "secret", "refresh")
        api.access, api.expires = "token", time.monotonic() + 3000
        with mock.patch.object(x.urllib.request, "urlopen", side_effect=err), self.assertRaises(x.YouTubeError) as said:
            api.request("POST", "playlistItems", body={})
        self.assertTrue(said.exception.maybe_made)


class YouTubeSigningIn(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.mkdtemp(prefix="xrnins-ytlogin-")
        self.addCleanup(shutil.rmtree, self.folder)
        self.config = os.path.join(self.folder, "bot.json")
        x.write_config(self.config, {"token": "song-token", "chat": CHAT, "covers": {"token": "cover-token", "chat": CHAT}})
        self.google = FakeGoogle()
        self.said = []

    def login(self, answers, secret="made-up-secret"):
        replies = list(answers)
        x.youtube_login(self.config, ask=lambda _: replies.pop(0), secret=lambda _: secret,
                        say=self.said.append, http=self.google, sleep=lambda _: None)

    def signed_in(self):
        self.google.queue(x.YT_DEVICE_URL, (200, {"device_code": "dev", "user_code": "ABC-DEF", "verification_url": "https://www.google.com/device",
                                                  "interval": 5, "expires_in": 1800}))
        self.google.queue(x.YT_TOKEN_URL, (428, {"error": "authorization_pending"}), (403, {"error": "slow_down"}),
                          (200, {"access_token": "at", "refresh_token": "rt", "expires_in": 3599}))

    def test_it_makes_a_playlist_and_keeps_the_bots(self):
        self.signed_in()
        self.google.queue(f"{x.YT_API}/playlists", (200, {"id": PLAYLIST}))
        self.login(["made-up-client.apps.googleusercontent.com", "", "", "unlisted"])
        self.assertIn("ABC-DEF", self.said[0])
        conf = x.read_config(self.config)
        self.assertEqual(conf["youtube"], {"client_id": "made-up-client.apps.googleusercontent.com", "client_secret": "made-up-secret",
                                           "refresh_token": "rt", "playlist": PLAYLIST})
        self.assertEqual((conf["token"], conf["covers"]["token"]), ("song-token", "cover-token"))
        self.assertEqual(os.stat(self.config).st_mode & 0o777, 0o600)
        made = self.google.calls[-1][3]
        self.assertEqual((made["snippet"]["title"], made["status"]["privacyStatus"]), (x.YT_DEFAULT_TITLE, "unlisted"))

    def test_a_playlist_on_another_account_writes_nothing(self):
        self.signed_in()
        self.google.queue(f"{x.YT_API}/channels", (200, {"items": [{"id": "UCmine"}]}))
        self.google.queue(f"{x.YT_API}/playlists", (200, {"items": [{"id": PLAYLIST, "snippet": {"channelId": "UCtheirs"}}]}))
        with self.assertRaises(SystemExit):
            self.login(["made-up-client", f"https://www.youtube.com/playlist?list={PLAYLIST}"])
        self.assertNotIn("youtube", x.read_config(self.config))

    def test_a_refusal_or_the_wrong_kind_of_client_writes_nothing(self):
        self.google.queue(x.YT_DEVICE_URL, (401, {"error": "invalid_client"}))
        with self.assertRaises(SystemExit) as caught:
            self.login(["made-up-client"])
        self.assertIn("TVs and Limited Input devices", str(caught.exception))
        self.signed_in()
        self.google.answers[x.YT_TOKEN_URL] = [(403, {"error": "access_denied"})]
        with self.assertRaises(SystemExit):
            self.login(["made-up-client"])
        self.assertNotIn("youtube", x.read_config(self.config))

    def test_the_api_renews_its_token_and_names_the_refusal(self):
        api = x.YouTubeApi("cid", "secret", "rt", http=self.google)
        self.google.queue(x.YT_TOKEN_URL, (200, {"access_token": "one", "expires_in": 3599}), (200, {"access_token": "two", "expires_in": 3599}))
        self.google.queue(f"{x.YT_API}/search", (401, {}), (200, {"items": []}),
                          (403, {"error": {"errors": [{"reason": "quotaExceeded"}], "message": "over"}}))
        self.assertEqual(api.request("GET", "search", {"q": "a"}), {"items": []})
        self.assertEqual(self.google.calls[-1][4]["Authorization"], "Bearer two")
        with self.assertRaises(x.YouTubeError) as caught:
            api.request("GET", "search", {"q": "b"})
        self.assertTrue(caught.exception.quota)
        self.google.queue(x.YT_TOKEN_URL, (400, {"error": "invalid_grant", "error_description": "Token has been expired or revoked."}))
        api.access = None
        with self.assertRaises(x.YouTubeError) as caught:
            api.request("GET", "search", {"q": "c"})
        self.assertEqual(caught.exception.reason, "signin")

    def test_the_server_starts_it_only_with_a_whole_sign_in(self):
        store = x.Store(os.path.join(self.folder, "data"))
        self.addCleanup(store.db.close)
        with mock.patch.object(x, "log"), mock.patch.object(x.threading, "Thread") as thread:
            self.assertIsNone(x.start_youtube(store, {}))
            self.assertIsNone(x.start_youtube(store, {"youtube": {"client_id": "c", "playlist": PLAYLIST}}))
            keeper = x.start_youtube(store, {"youtube": {"client_id": "c", "client_secret": "s", "refresh_token": "r", "playlist": PLAYLIST}})
        self.assertEqual(keeper.playlist, PLAYLIST)
        self.assertEqual(thread.call_count, 1)


class Version(unittest.TestCase):
    """xrnins had no version until 1.0.0: one constant, said by the README and `--version`."""

    def test_it_is_dotted_numbers(self):
        self.assertRegex(x.VERSION, r"^[0-9]+\.[0-9]+\.[0-9]+$")

    def test_the_readme_says_the_same(self):
        with open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "README.md"), encoding="utf-8") as f:
            self.assertIn(f"Version {x.VERSION}:", f.read())

    def test_version_prints_it(self):
        out = io.StringIO()
        with mock.patch("sys.stdout", out), self.assertRaises(SystemExit) as stop:
            x.main(["--version"])
        self.assertEqual(stop.exception.code, 0)
        self.assertEqual(out.getvalue().strip(), f"xrnins {x.VERSION}")


class Listening(unittest.TestCase):
    def test_requests_that_come_together_all_wait_their_turn(self):
        """As many as come at once are let in, also while the server is busy with another."""
        httpd = x.Server(("127.0.0.1", 0), x.Handler)  # listening, and not answering yet
        callers = []
        try:
            for _ in range(60):
                callers.append(socket.create_connection(httpd.server_address, timeout=0.5))
        finally:
            for c in callers:
                c.close()
            httpd.server_close()
        self.assertEqual(60, len(callers))


class Page(unittest.TestCase):
    """The page's API, through the real server."""

    @classmethod
    def setUpClass(cls):
        import bcrypt
        cls.folder = tempfile.mkdtemp(prefix="xrnins-http-")
        users = os.path.join(cls.folder, "users")
        with open(users, "w") as f:
            for name in ("owner", "guest"):
                f.write(f"{name}:{bcrypt.hashpw(b'pw', bcrypt.gensalt(4)).decode()}\n")
        web = os.path.join(cls.folder, "web")
        os.makedirs(web)
        with open(os.path.join(web, "index.html"), "w") as f:
            f.write("<!doctype html><title>xrnins</title>")
        cls.store = x.Store(os.path.join(cls.folder, "data"))
        x.Handler.app = {"store": cls.store, "login": x.Login(users), "poller": None, "web": web}
        x.FAIL_DELAY_S = 0
        cls.srv = x.Server(("127.0.0.1", 0), x.Handler)
        threading.Thread(target=cls.srv.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.srv.shutdown()
        cls.srv.server_close()
        shutil.rmtree(cls.folder)

    def setUp(self):
        x.Handler.app["login"].failures.clear()
        with self.store.lock, self.store.db:
            self.store.db.execute("DELETE FROM songs")
            self.store.db.execute("DELETE FROM holds")

    def call(self, method, path, body=None, user="owner", headers=None):
        c = http.client.HTTPConnection("127.0.0.1", self.srv.server_address[1], timeout=10)
        h = dict(headers or {})
        if user:
            h["Authorization"] = "Basic " + base64.b64encode(f"{user}:pw".encode()).decode()
        data = json.dumps(body).encode() if body is not None else None
        c.request(method, path, body=data, headers=h)
        r = c.getresponse()
        out = r.read()
        c.close()
        try:
            return r.status, json.loads(out)
        except ValueError:
            return r.status, out.decode()

    def test_only_the_owner_signs_in(self):
        self.assertEqual(self.call("GET", "/api/data", user=None)[0], 401)
        self.assertEqual(self.call("GET", "/api/data", user="guest")[0], 403)
        status, doc = self.call("GET", "/xrnins/api/data")
        self.assertEqual(status, 200)
        self.assertEqual(doc["genres"], x.GENRES)
        self.assertEqual(self.call("GET", "/health", user=None), (200, "ok"))

    def test_a_kept_connection_answers_without_waiting_for_an_ack(self):
        # Headers and body go out as two writes. On a kept connection, Nagle's algorithm held the
        # second back until the caller's delayed ACK, about 40 ms later: every request after the
        # first. The fastest of a few shows it whatever else the machine is doing.
        c = http.client.HTTPConnection("127.0.0.1", self.srv.server_address[1], timeout=10)
        self.addCleanup(c.close)
        took = []
        for _ in range(6):
            start = time.perf_counter()
            c.request("GET", "/api/data", headers={"Authorization": "Basic " + base64.b64encode(b"owner:pw").decode()})
            r = c.getresponse()
            r.read()
            took.append(time.perf_counter() - start)
            self.assertEqual(r.status, 200)
        self.assertLess(min(took[1:]), 0.02, took)

    def fetch(self, path, **headers):
        """(status, the body as it came over the wire, the response) of the owner's GET."""
        c = http.client.HTTPConnection("127.0.0.1", self.srv.server_address[1], timeout=10)
        self.addCleanup(c.close)
        c.request("GET", path, headers={"Authorization": "Basic " + base64.b64encode(b"owner:pw").decode(),
                                        **{k.replace("_", "-"): v for k, v in headers.items()}})
        r = c.getresponse()
        return r.status, r.read(), r

    def test_the_songs_arent_sent_again_until_something_changes(self):
        # The page asks for them each time its window is shown: the whole list came every time, 107 KB
        # with 330 songs, and all three tabs were drawn again.
        self.store.add_song("One", "Alex Example", "VPOP", 1)
        status, body, r = self.fetch("/api/data")
        tag = r.getheader("ETag")
        self.assertEqual(200, status)
        self.assertTrue(tag)
        status, again, r = self.fetch("/api/data", If_None_Match=tag)
        self.assertEqual((304, b"", tag), (status, again, r.getheader("ETag")))
        self.assertEqual("no-store", r.getheader("Cache-Control"), "the browser keeps no copy: the page has it")
        self.store.add_hold("Two", "", "")
        status, body, r = self.fetch("/api/data", If_None_Match=tag)
        self.assertEqual((200, "Two"), (status, json.loads(body)["holds"][0]["title"]))
        self.assertNotEqual(tag, r.getheader("ETag"))

    def test_a_long_answer_is_packed_for_a_caller_that_takes_it(self):
        for n in range(60):
            self.store.add_song(f"Song {n}", "Alex Example", "VPOP", n + 1)
        _, plain, r = self.fetch("/api/data")
        self.assertIsNone(r.getheader("Content-Encoding"))
        self.assertEqual("Accept-Encoding", r.getheader("Vary"))
        _, packed, r = self.fetch("/api/data", Accept_Encoding="gzip, deflate, br")
        self.assertEqual("gzip", r.getheader("Content-Encoding"))
        self.assertEqual(plain, gzip.decompress(packed))
        self.assertLess(len(packed), len(plain) / 4)
        _, body, r = self.fetch("/health", Accept_Encoding="gzip")
        self.assertEqual((b"ok", None), (body, r.getheader("Content-Encoding")), "not worth it for a short one")

    def test_every_answer_names_the_version(self):
        c = http.client.HTTPConnection("127.0.0.1", self.srv.server_address[1], timeout=10)
        c.request("GET", "/health")
        r = c.getresponse()
        self.assertEqual(r.read(), b"ok")  # deploy.sh and the hub's monitor wait for exactly this
        c.close()
        self.assertEqual(r.getheader("Server").strip(), f"xrnins/{x.VERSION}")

    def test_add_edit_and_delete_a_song(self):
        self.store.add_song("Existing", "VSTRA", "VPOP", 7)
        status, song = self.call("POST", "/api/songs", {"title": "  From  The Page ", "artists": "vstra", "genre": "j-pop"})
        self.assertEqual(status, 201)
        self.assertEqual((song["title"], song["artists"], song["genre"], song["day"]), ("From The Page", "VSTRA", "JPOP", 8))
        tag = {"If-Match": f'"{song["updated"]}"'}
        status, changed = self.call("PUT", f"/api/songs/{song['id']}", {"title": "Renamed", "artists": "VSTRA", "genre": "VPOP", "day": 9}, headers=tag)
        self.assertEqual((status, changed["title"], changed["day"]), (200, "Renamed", 9))
        status, doc = self.call("PUT", f"/api/songs/{song['id']}", {"title": "Again", "artists": "VSTRA", "genre": "VPOP", "day": 9}, headers=tag)
        self.assertEqual((status, doc["current"]["title"]), (412, "Renamed"))  # changed since that tag
        self.assertEqual(self.call("DELETE", f"/api/songs/{song['id']}", headers=tag)[0], 412)
        self.assertEqual(self.call("DELETE", f"/api/songs/{song['id']}", headers={"If-Match": f'"{changed["updated"]}"'})[0], 200)
        self.assertEqual(self.call("DELETE", f"/api/songs/{song['id']}", headers={"If-Match": '"1"'})[0], 404)
        self.assertEqual(self.call("DELETE", "/api/songs/1")[0], 428)

    def test_bad_input_is_refused(self):
        for body in ({"title": "", "artists": "A", "genre": "VPOP"}, {"title": "A", "artists": "A", "genre": "rock"},
                     {"title": "A", "artists": "A", "genre": "VPOP", "day": "3"}, {"title": "A\x07", "artists": "A", "genre": "VPOP"},
                     {"title": "x" * 201, "artists": "A", "genre": "VPOP"}, ["not", "an", "object"]):
            self.assertEqual(self.call("POST", "/api/songs", body)[0], 400, body)

    def raw(self, method, path, data):
        c = http.client.HTTPConnection("127.0.0.1", self.srv.server_address[1], timeout=10)
        c.request(method, path, body=data, headers={"Authorization": "Basic " + base64.b64encode(b"owner:pw").decode()})
        try:
            r = c.getresponse()
            r.read()
            return r.status
        except (http.client.HTTPException, OSError) as e:
            return type(e).__name__
        finally:
            c.close()

    def test_a_body_json_takes_but_the_server_cant_store_is_a_400(self):
        # A lone surrogate passed every check and broke in SQLite; a deep enough nesting broke the
        # parser with RecursionError. Both dropped the connection with a traceback in the log.
        self.assertEqual(self.raw("POST", "/api/holds", b'{"title": "\\ud800"}'), 400)
        self.assertEqual(self.raw("POST", "/api/songs", b'{"title": "A", "artists": "B\\udfff", "genre": "VPOP"}'), 400)
        self.assertEqual(self.raw("POST", "/api/holds", b"[" * 30000 + b"]" * 30000), 400)
        self.assertEqual((self.store.songs(), self.store.holds()), ([], []))

    def cut_upload(self, reset):
        """A POST whose body stops half way, then the connection closes, as the reverse proxy closes
        it when the caller's side drops: with [reset], hard, before any answer can come back."""
        import socket
        import struct
        body = json.dumps({"title": "Cut " * 500, "artists": "", "note": ""}).encode()
        login = base64.b64encode(b"owner:pw")
        head = (b"POST /api/holds HTTP/1.1\r\nHost: x\r\nAuthorization: Basic " + login +
                b"\r\nContent-Type: application/json\r\nContent-Length: " + str(len(body)).encode() + b"\r\n\r\n")
        with mock.patch("sys.stderr", new_callable=io.StringIO) as log:
            with socket.create_connection(("127.0.0.1", self.srv.server_address[1]), timeout=10) as s:
                s.sendall(head + body[:len(body) // 2])
                if reset:
                    time.sleep(0.2)
                    s.setsockopt(socket.SOL_SOCKET, socket.SO_LINGER, struct.pack("ii", 1, 0))
                    answer = b""
                else:
                    s.shutdown(socket.SHUT_WR)
                    answer = b"".join(iter(lambda: s.recv(4096), b""))
            for _ in range(300):  # the handler finishes on its own thread
                if any(word in log.getvalue() for word in ("dropped", "Traceback", '" 400 ')):
                    break
                time.sleep(0.01)
            time.sleep(0.1)
        return answer, log.getvalue()

    def test_an_upload_cut_short_is_answered_as_such_and_stores_nothing(self):
        # The half that came was parsed, and the 400 said the body must be JSON.
        answer, log = self.cut_upload(reset=False)
        self.assertRegex(answer, rb"^HTTP/1\.[01] 400 ")
        self.assertIn(b"the upload stopped short", answer)
        self.assertNotIn("Traceback", log)
        self.assertEqual(self.store.holds(), [])

    def test_a_caller_that_hangs_up_is_one_line_in_the_log_not_a_traceback(self):
        # 118 tracebacks on 15 and 16 Nov, a reset each, which xrnhub's log page counted as errors.
        _, log = self.cut_upload(reset=True)
        self.assertNotIn("Traceback", log)
        self.assertIn("connection dropped: ConnectionResetError", log)
        self.assertEqual(self.store.holds(), [])

    def test_a_body_sent_in_chunks_is_never_taken_for_the_next_request(self):
        # Its length isn't in Content-Length, so it was left unread on a connection kept open: its
        # bytes were read as a second request, and the answer to them went to whoever used the
        # connection next, which behind the proxy can be another caller.
        import socket
        with mock.patch("sys.stderr", new_callable=io.StringIO) as log:
            with socket.create_connection(("127.0.0.1", self.srv.server_address[1]), timeout=10) as s:
                s.sendall(b"POST /xrnins/session HTTP/1.1\r\nHost: x\r\nTransfer-Encoding: chunked\r\n\r\n"
                          b"5\r\nhello\r\n0\r\n\r\n")
                got = b""
                try:
                    while chunk := s.recv(4096):
                        got += chunk
                except ConnectionResetError:  # closed with the body still unread
                    pass
            time.sleep(0.05)
        self.assertEqual(1, got.count(b"HTTP/1.1 "), got)
        self.assertRegex(got, rb"^HTTP/1\.1 401 ")
        self.assertIn(b"Connection: close", got)
        self.assertNotIn("Bad request syntax", log.getvalue())

    def idle_after(self, ask):
        """A kept-alive connection left idle past the handler's timeout, after one request if [ask]."""
        import socket
        login = base64.b64encode(b"owner:pw")
        with mock.patch.object(x.Handler, "timeout", 0.3), mock.patch("sys.stderr", new_callable=io.StringIO) as log:
            with socket.create_connection(("127.0.0.1", self.srv.server_address[1]), timeout=10) as s:
                if ask:
                    s.sendall(b"GET /health HTTP/1.1\r\nHost: x\r\nAuthorization: Basic " + login + b"\r\n\r\n")
                # Read the answer and then on: the server closing the connection once the timeout
                # passes ends this; a connection left open would raise socket.timeout instead.
                got = b""
                while chunk := s.recv(4096):
                    got += chunk
                closed = not ask or got.startswith(b"HTTP/1.1 200 ")
            time.sleep(0.1)
        return closed, log.getvalue()

    def test_an_idle_kept_alive_connection_closes_without_a_word(self):
        # 131 "Request timed out" lines on 18 Nov, one each time a connection the laptop kept open
        # was closed after the handler's timeout.
        closed, log = self.idle_after(ask=True)
        self.assertTrue(closed)
        self.assertNotIn("timed out", log)

    def test_a_connection_that_never_asks_is_still_logged_when_it_times_out(self):
        closed, log = self.idle_after(ask=False)
        self.assertTrue(closed)
        self.assertIn("Request timed out", log)

    def test_a_link_reads_its_video_and_the_song_added_keeps_it(self):
        oembed = FakeOEmbed()
        oembed.names["madeup00001"] = ("Mai Linh - Paper Lanterns (Official MV)", "Mai Linh Official")
        x.Handler.app["videos"] = x.VideoReader(http=oembed)
        self.addCleanup(x.Handler.app.pop, "videos")
        link = urllib.parse.quote("https://music.youtube.com/watch?v=madeup00001&si=x")
        status, doc = self.call("GET", f"/xrnins/api/video?link={link}")
        self.assertEqual((status, doc), (200, {"video": "madeup00001", "name": "Mai Linh - Paper Lanterns (Official MV)",
                                               "channel": "Mai Linh Official", "title": "Paper Lanterns", "artists": "Mai Linh"}))
        self.assertEqual(self.call("GET", "/api/video?link=madeup09999")[0], 404)
        self.assertEqual(self.call("GET", "/api/video?link=https%3A%2F%2Fexample.com%2F")[0], 400)
        self.assertEqual(self.call("GET", "/api/video")[0], 400)
        self.assertEqual(self.call("GET", "/api/video?link=madeup00001", user="guest")[0], 403)
        status, song = self.call("POST", "/api/songs", {"title": "Paper Lanterns", "artists": "Mai Linh", "genre": "VPOP",
                                                        "video": "https://youtu.be/madeup00001"})
        self.assertEqual(status, 201)
        row = self.store.youtube_row(song["id"])
        self.assertEqual((row["video"], row["manual"], row["name"]), ("madeup00001", 1, "Mai Linh - Paper Lanterns (Official MV)"))
        status, song = self.call("POST", "/api/songs", {"title": "Low Tide", "artists": "The Gulls", "genre": "USUK", "video": "madeup00002"})
        self.assertEqual((self.store.youtube_row(song["id"])["video"], self.store.youtube_row(song["id"])["name"]), ("madeup00002", ""))
        for bad in ("https://example.com/", 5, "x" * 501):
            self.assertEqual(self.call("POST", "/api/songs", {"title": "T", "artists": "A", "genre": "VPOP", "video": bad})[0], 400, bad)

    def test_a_hold_keeps_a_genre_or_none(self):
        status, hold = self.call("POST", "/api/holds", {"title": "Later", "artists": "Someone", "genre": "j-pop", "note": ""})
        self.assertEqual((status, hold["genre"]), (201, "JPOP"))
        self.assertEqual(self.call("POST", "/api/holds", {"title": "Plain"})[1]["genre"], "")
        for bad in ("polka", 5, True):
            self.assertEqual(self.call("POST", "/api/holds", {"title": "T", "genre": bad})[0], 400, bad)
        tag = {"If-Match": f'"{hold["updated"]}"'}
        status, fixed = self.call("PUT", f"/api/holds/{hold['id']}", {"title": "Later", "artists": "Someone", "genre": "", "note": "x"}, headers=tag)
        self.assertEqual((status, fixed["genre"], fixed["note"]), (200, "", "x"))
        self.assertEqual(self.call("GET", "/api/data")[1]["holds"][0]["genre"], "")

    def test_holds_move_before_or_after_another_and_new_ones_go_last(self):
        a, b, c = (self.call("POST", "/api/holds", {"title": t})[1] for t in ("A", "B", "C"))
        status, doc = self.call("POST", f"/api/holds/{c['id']}/move", {"before": a["id"]})
        self.assertEqual((status, [h["title"] for h in doc["holds"]]), (200, ["C", "A", "B"]))
        self.call("POST", f"/api/holds/{c['id']}/move", {"after": b["id"]})
        self.call("POST", f"/api/holds/{a['id']}/move", {"after": b["id"]})
        self.call("POST", "/api/holds", {"title": "D"})
        self.assertEqual([h["title"] for h in self.call("GET", "/api/data")[1]["holds"]], ["B", "A", "C", "D"])
        # A move isn't an edit: a form open on the hold elsewhere still saves.
        tag = {"If-Match": f'"{a["updated"]}"'}
        self.assertEqual(self.call("PUT", f"/api/holds/{a['id']}", {"title": "A2", "artists": "", "note": ""}, headers=tag)[0], 200)
        self.assertEqual(self.call("POST", f"/api/holds/{a['id']}/move", {"before": 999})[0], 404)
        self.assertEqual(self.call("POST", f"/api/holds/999/move", {"before": a["id"]})[0], 404)
        for bad in ({}, {"before": a["id"], "after": b["id"]}, {"before": "1"}, {"before": True}, {"up": 1}, []):
            self.assertEqual(self.call("POST", f"/api/holds/{b['id']}/move", bad)[0], 400, bad)
        self.assertEqual(self.call("POST", f"/api/holds/{b['id']}/move", {"before": a["id"]}, user=None)[0], 401)

    def test_a_hold_becomes_a_song_in_one_go(self):
        status, hold = self.call("POST", "/api/holds", {"title": "Later", "artists": "", "note": "line one\nline two"})
        self.assertEqual((status, hold["note"]), (201, "line one\nline two"))
        status, song = self.call("POST", "/api/songs", {"title": "Later", "artists": "Someone", "genre": "MISC", "fromHold": hold["id"]})
        self.assertEqual(status, 201)
        self.assertEqual(self.store.holds(), [])
        self.assertEqual(self.call("POST", "/api/songs", {"title": "L", "artists": "S", "genre": "MISC", "fromHold": hold["id"]})[0], 400)

    def guess_as(self, name, password, addr):
        auth = "Basic " + base64.b64encode(f"{name}:{password}".encode()).decode()
        c = http.client.HTTPConnection("127.0.0.1", self.srv.server_address[1], timeout=10)
        c.request("GET", "/api/data", headers={"Authorization": auth, "X-Forwarded-For": addr})
        r = c.getresponse()
        r.read()
        c.close()
        return r.status

    def test_a_right_login_clears_only_its_own_users_mistakes(self):
        # A right login wiped the whole address's count: guesses at another name from the same
        # address started over with every login of the first.
        login, addr = x.Handler.app["login"], "203.0.113.80"
        for i in range(5):
            self.assertEqual(401, self.guess_as("admin", f"nope {i}", addr))
        for i in range(4):
            self.assertEqual(401, self.guess_as("owner", f"nope {i}", addr))
        login.cache.clear()
        self.assertEqual(200, self.guess_as("owner", "pw", addr))  # owner's four go, admin's five stay
        for i in range(x.FAIL_LIMIT - 5):
            self.assertEqual(401, self.guess_as("admin", f"more {i}", addr))
        self.assertEqual(429, self.guess_as("admin", "one more", addr))

    def test_a_password_already_found_right_clears_nothing(self):
        # A browser or script at the same address as a guesser cleared the guesser's count with
        # every request. A password the server already knows is right (its cache) is a session.
        addr = "203.0.113.81"
        self.assertEqual(200, self.guess_as("owner", "pw", addr))
        for i in range(x.FAIL_LIMIT - 1):
            self.assertEqual(401, self.guess_as("owner", f"nope {i}", addr))
            self.assertEqual(200, self.guess_as("owner", "pw", addr))
        self.assertEqual(401, self.guess_as("owner", "nope", addr))
        self.assertEqual(429, self.guess_as("owner", "one more", addr))

    def test_a_login_in_flight_is_not_a_wrong_guess(self):
        # Counted as wrong before it was checked, a right login being checked took a place: two
        # sign-ins at once, at an address with a few mistakes behind it, got a 429.
        login, addr = x.Handler.app["login"], "203.0.113.82"
        real = login.check_password

        def slow(*args):
            time.sleep(0.3)
            return real(*args)

        with mock.patch.object(x, "FAIL_LIMIT", 3):
            self.assertEqual(401, self.guess_as("owner", "nope", addr))
            self.assertEqual(401, self.guess_as("owner", "nope 2", addr))  # one place left
            login.cache.clear()
            start = threading.Barrier(2)

            def sign_in(_):
                start.wait()
                return self.guess_as("owner", "pw", addr)

            with mock.patch.object(login, "check_password", slow), concurrent.futures.ThreadPoolExecutor(2) as pool:
                self.assertEqual([200, 200], list(pool.map(sign_in, range(2))))

    def test_an_ipv6_guesser_is_its_64_not_each_address_in_it(self):
        # Each IPv6 address had a count of its own, so the owner of a /64 (every line comes with at
        # least one) had a new address for every guess and never reached the limit.
        login = x.Handler.app["login"]
        for i in range(x.FAIL_LIMIT):
            self.assertEqual(401, self.guess_as("owner", f"guess{i}", f"2001:db8:1:2::{i + 1:x}"))
        self.assertEqual(429, self.guess_as("owner", "guess10", "2001:db8:1:2:aaaa::1"))
        self.assertEqual(401, self.guess_as("owner", "nope", "2001:db8:1:3::1"))  # the /64 next door isn't held
        self.assertEqual(401, self.guess_as("owner", "nope", "::ffff:203.0.113.40"))  # an IPv4 caller written as IPv6
        self.assertIn("203.0.113.40", login.failures)  # ...is counted as that IPv4 address

    def test_addresses_whose_mistakes_are_old_are_forgotten(self):
        # Each address that ever got a password wrong stayed in memory for good.
        login = x.Handler.app["login"]
        long_ago = time.monotonic() - x.FAIL_WINDOW_S - 1
        for i in range(10001):
            login.failures[f"198.51.{i // 256}.{i % 256}"] = {b"a login": (long_ago, "owner", ())}
        key = login.login_key("owner", "nope")
        self.assertEqual((None, "check"), login.reserve_guess("203.0.113.90", "owner", key))
        login.settle_guess("203.0.113.90", "owner", False, key, ())
        self.assertEqual(list(login.failures), ["203.0.113.90"])

    def test_a_write_from_another_sites_page_is_refused(self):
        status, _ = self.call("POST", "/api/holds", {"title": "x"}, headers={"Sec-Fetch-Site": "cross-site"})
        self.assertEqual(status, 403)
        self.assertEqual(self.store.holds(), [])

    def test_the_cookie_signs_the_page_in(self):
        c = http.client.HTTPConnection("127.0.0.1", self.srv.server_address[1], timeout=10)
        c.request("POST", "/xrnins/session", headers={"Authorization": "Basic " + base64.b64encode(b"owner:pw").decode()})
        r = c.getresponse()
        r.read()
        cookie = r.getheader("Set-Cookie").split(";")[0]
        self.assertIn("Path=/", r.getheader("Set-Cookie"))
        c.request("GET", "/api/data", headers={"Cookie": cookie, "X-Xrn-Client": "xrnins"})
        r = c.getresponse()
        r.read()
        self.assertEqual(r.status, 200)
        c.request("GET", "/api/data", headers={"Cookie": cookie})  # no X-Xrn-Client: another site could send this
        r = c.getresponse()
        r.read()
        self.assertEqual(r.status, 401)
        c.close()

    def test_a_cookie_cant_be_stretched_into_a_new_one(self):
        # A copied cookie, sent to /session, came back as a new one good for 30 more days: again and
        # again it never ran out, and signing out of the first left the new one signed in.
        cookie = self.a_cookie(int(time.time()) + 8200)
        self.assertEqual(200, self.call("GET", "/api/data", user=None, headers=self.as_page(cookie))[0], "it signs in")
        conn = http.client.HTTPConnection("127.0.0.1", self.srv.server_address[1], timeout=10)
        self.addCleanup(conn.close)
        conn.request("POST", "/xrnins/session", headers=self.as_page(cookie))
        r = conn.getresponse()
        r.read()
        self.assertEqual(401, r.status)
        self.assertIsNone(r.getheader("Set-Cookie"))

    def a_cookie(self, expires, user="owner"):
        """A sign-in cookie as make_session makes it, running out at [expires]: two made in the same
        second are the same cookie."""
        login = x.Handler.app["login"]
        who = base64.urlsafe_b64encode(user.encode()).decode().rstrip("=")
        body = f"{who}.{expires}"
        return f"{body}.{login.session_mac(body, login.password_tag(user))}"

    def as_page(self, cookie):
        return {"Cookie": f"xrn_session={cookie}", "X-Xrn-Client": "xrnins"}

    def shared_list(self):
        """signed-out.json beside the users file: what every server that takes the cookie reads."""
        return os.path.join(self.folder, "signed-out.json")

    def read_list(self):
        try:
            with open(self.shared_list(), encoding="utf-8") as f:
                return json.load(f)
        except FileNotFoundError:
            return {}

    def write_list(self, doc):
        """The shared list as another server (the hub) writes it: a new file in the old one's place."""
        with open(self.shared_list() + ".test", "w", encoding="utf-8") as f:
            f.write(doc if isinstance(doc, str) else json.dumps(doc))
        os.replace(self.shared_list() + ".test", self.shared_list())

    @staticmethod
    def hash_of(cookie):
        return hashlib.sha256(cookie.encode()).hexdigest()

    def test_a_cookie_signed_out_on_another_server_is_refused_here(self):
        # Signing out of xrnhub ended the cookie there only: a copy of it went on opening the songs
        # for the rest of its 30 days.
        expires = int(time.time()) + 8000
        cookie = self.a_cookie(expires)
        self.assertEqual(self.call("GET", "/api/data", user=None, headers=self.as_page(cookie))[0], 200)
        self.write_list({**self.read_list(), self.hash_of(cookie): expires})
        self.assertEqual(self.call("GET", "/api/data", user=None, headers=self.as_page(cookie))[0], 401)
        self.assertEqual(self.call("GET", "/api/data")[0], 200)  # a password still signs in

    def test_signing_out_ends_the_cookie_here_and_on_every_other_server(self):
        # DELETE /session only told the browser to drop its cookie: a copy of it (another browser,
        # a stolen one) went on signing in, here and on the hub, habits and blocks pages.
        expires = int(time.time()) + 8100
        mine, other = self.a_cookie(expires), self.a_cookie(expires + 1)
        self.assertEqual(self.call("DELETE", "/xrnins/session", user=None, headers=self.as_page(mine))[0], 200)
        self.assertEqual(self.call("GET", "/api/data", user=None, headers=self.as_page(mine))[0], 401)
        self.assertEqual(self.call("GET", "/api/data", user=None, headers=self.as_page(other))[0], 200)
        self.assertEqual(self.read_list()[self.hash_of(mine)], expires)
        self.assertEqual(os.stat(self.shared_list()).st_mode & 0o777, 0o600)
        # A sign-out with no session of ours puts nothing on the list.
        before = self.read_list()
        for cookie in ("junk", self.a_cookie(int(time.time()) - 5), ""):
            self.assertEqual(self.call("DELETE", "/session", user=None, headers=self.as_page(cookie))[0], 200)
        self.assertEqual(self.read_list(), before)

    def test_a_missing_or_broken_list_breaks_no_sign_in(self):
        gone, live = self.a_cookie(int(time.time()) + 8200), self.a_cookie(int(time.time()) + 8300)
        x.Handler.app["login"].end_session(f"xrn_session={gone}")
        self.write_list("{half a file")
        with mock.patch.object(sys, "stderr", io.StringIO()) as said:
            for _ in range(3):
                self.assertEqual(self.call("GET", "/api/data", user=None, headers=self.as_page(live))[0], 200)
                # The list read before the file broke still holds.
                self.assertEqual(self.call("GET", "/api/data", user=None, headers=self.as_page(gone))[0], 401)
            self.assertEqual(self.call("GET", "/api/data")[0], 200)
            self.assertEqual(self.call("POST", "/session")[0], 200)
        self.assertEqual(said.getvalue().count("signed-out.json"), 1, said.getvalue())  # one line, not one a request
        os.remove(self.shared_list())
        self.assertEqual(self.call("GET", "/api/data", user=None, headers=self.as_page(live))[0], 200)
        self.assertEqual(self.call("GET", "/api/data")[0], 200)
        self.assertEqual(self.call("POST", "/session")[0], 200)

    def test_a_new_session_is_never_one_signed_out(self):
        # A cookie is made from the name, the second it runs out and the password, so a sign-in in
        # the second of a sign-out (here or on another server) was handed the cookie just ended.
        login = x.Handler.app["login"]
        clock = mock.Mock()
        clock.time.return_value = 1_900_000_100.5
        with mock.patch.object(x, "time", clock):
            first = login.make_session("owner")
            self.assertEqual(login.end_session(f"xrn_session={first}"), "owner")
            again = login.make_session("owner")
            self.assertEqual(int(again.split(".")[1]), int(first.split(".")[1]) + 1)
            self.assertEqual(login.check_session(f"xrn_session={again}"), "owner")
            # Signed out by the hub instead, the next one is new again.
            self.write_list({**self.read_list(), self.hash_of(again): int(again.split(".")[1])})
            third = login.make_session("owner")
            self.assertNotIn(third, (first, again))
            self.assertEqual(login.check_session(f"xrn_session={third}"), "owner")

    def test_servers_signing_out_at_once_keep_every_sign_out(self):
        # The servers share one file: written without a lock, of two signing out together, one
        # would undo the other.
        go = os.path.join(self.folder, "go")
        script = ("import os, sys, time\n"
                  "sys.path.insert(0, sys.argv[1])\n"
                  "import xrnins\n"
                  "out = xrnins.SignedOut(sys.argv[2])\n"
                  "while not os.path.exists(sys.argv[4]): time.sleep(0.001)\n"
                  "for i in range(30): out.add({f'{sys.argv[3]}-{i}': 4000000000})\n")
        here_dir = os.path.dirname(os.path.abspath(x.__file__))
        others = [subprocess.Popen([sys.executable, "-c", script, here_dir, self.shared_list(), f"server{n}", go])
                  for n in range(3)]
        time.sleep(0.3)
        open(go, "w").close()

        def here(n):
            for i in range(30):
                x.Handler.app["login"].signed_out.add({f"here{n}-{i}": 4_000_000_000})

        with concurrent.futures.ThreadPoolExecutor(2) as pool:
            list(pool.map(here, range(2)))
        for other in others:
            self.assertEqual(other.wait(timeout=60), 0)
        os.remove(go)
        listed = self.read_list()
        for who in ("server0", "server1", "server2", "here0", "here1"):
            self.assertEqual(sum(f"{who}-{i}" in listed for i in range(30)), 30, who)
        self.write_list({k: v for k, v in listed.items() if v != 4_000_000_000})

    def test_a_sign_out_drops_the_ones_that_have_run_out(self):
        self.write_list({"a" * 64: int(time.time()) - 5, "b" * 64: int(time.time()) + 600})
        mine = self.a_cookie(int(time.time()) + 8400)
        x.Handler.app["login"].end_session(f"xrn_session={mine}")
        listed = self.read_list()
        self.assertNotIn("a" * 64, listed)
        self.assertIn("b" * 64, listed)
        self.assertIn(self.hash_of(mine), listed)

    def test_the_status_says_how_the_cover_bot_is_doing(self):
        covers = x.Covers(self.store, FakeTelegram(), CHAT, os.path.join(self.folder, "covers"), SYDNEY)
        x.Handler.app["covers"] = (covers, x.covers_poller(self.store, covers))
        self.addCleanup(x.Handler.app.pop, "covers")
        covers.note("missing", "no Day_295.png")
        code, doc = self.call("GET", "/api/status")
        self.assertEqual((code, doc["state"]), (200, "off"))
        self.assertEqual((doc["covers"]["send"]["state"], doc["covers"]["bot"]["state"]), ("missing", "starting"))
        # The day due by now and the last cover there is, so the page can say it's behind or running out.
        os.makedirs(covers.folder, exist_ok=True)
        self.addCleanup(shutil.rmtree, covers.folder)
        for day in (295, 296, 600):
            with open(os.path.join(covers.folder, f"Day_{day}.png"), "wb") as f:
                f.write(PNG)
        with mock.patch.object(x.Covers, "now", return_value=at("2026-11-18 15:20")):  # 2:20am on the 19th
            send = self.call("GET", "/api/status")[1]["covers"]["send"]
        self.assertEqual((send["due"], send["last"]), (295, 600))
        self.assertEqual(x.cover_due(at("2026-11-18 15:14")), 294)  # 2:14am: the day before's is the one due

    def test_covers_with_no_bot_to_send_them_are_said_and_none_are_said_of_nothing(self):
        folder = os.path.join(self.folder, "covers-off")
        x.Handler.app["coversFolder"] = folder
        self.addCleanup(x.Handler.app.pop, "coversFolder")
        self.assertNotIn("covers", self.call("GET", "/api/status")[1])  # never had the bot
        os.makedirs(folder)
        self.addCleanup(shutil.rmtree, folder)
        with open(os.path.join(folder, "Day_9000.png"), "wb") as f:
            f.write(PNG)
        covers = self.call("GET", "/api/status")[1]["covers"]
        self.assertEqual((covers["bot"]["state"], covers["send"]["state"], covers["send"]["last"]), ("off", "off", 9000))

    def test_a_songs_video_is_set_by_hand_left_out_or_searched_again(self):
        song = self.store.add_song("Hand Picked", "Alex Example", "VPOP", 3)
        self.assertEqual(self.call("POST", f"/api/youtube/{song['id']}", {"video": "https://youtu.be/madeup00001"})[0], 409)
        status, doc = self.call("GET", "/api/data")
        self.assertEqual((doc["playlist"], doc["youtube"]), (None, {}))
        keeper = x.Playlist(self.store, FakeYouTube(), PLAYLIST, zone=datetime.timezone.utc)
        x.Handler.app["youtube"] = keeper
        self.addCleanup(x.Handler.app.pop, "youtube")
        self.store.dirty.clear()
        status, row = self.call("POST", f"/xrnins/api/youtube/{song['id']}", {"video": "https://youtu.be/madeup00001?si=x"})
        self.assertEqual((status, row["video"], row["manual"], row["inList"]), (200, "madeup00001", True, False))
        self.assertTrue(self.store.dirty.is_set())
        status, doc = self.call("GET", "/api/data")
        self.assertEqual((doc["playlist"], doc["youtube"][str(song["id"])]["video"]), (PLAYLIST, "madeup00001"))
        self.assertTrue(self.call("POST", f"/api/youtube/{song['id']}", {"skip": True})[1]["skip"])
        row = self.call("POST", f"/api/youtube/{song['id']}", {"video": ""})[1]
        self.assertEqual((row["manual"], row["skip"], row["searched"]), (False, False, False))
        for bad in ({"video": "https://example.com/watch"}, {"skip": False}, {"video": 5}, {"video": "", "skip": True}, {}):
            self.assertEqual(self.call("POST", f"/api/youtube/{song['id']}", bad)[0], 400, bad)
        self.assertEqual(self.call("POST", "/api/youtube/999999", {"skip": True})[0], 404)
        self.assertEqual(self.call("POST", f"/api/youtube/{song['id']}", {"skip": True}, user="guest")[0], 403)
        keeper.status["state"] = "quota"
        self.assertEqual(self.call("GET", "/api/status")[1]["youtube"]["state"], "quota")

    def test_the_page_and_nothing_outside_web(self):
        self.assertEqual(self.call("GET", "/xrnins/", user=None)[0], 200)
        for path in ("/../xrnins.py", "/xrnins.py", "/.hidden.html"):
            self.assertEqual(self.call("GET", path, user=None)[0], 404, path)

    def test_the_page_gets_its_font(self):
        # MiSans comes with the page, as in every xrn app: served as a font, and let through the CSP.
        font = b"wOF2" + bytes(range(256))
        with open(os.path.join(self.folder, "web", "MiSansLatinVF.woff2"), "wb") as f:
            f.write(font)
        c = http.client.HTTPConnection("127.0.0.1", self.srv.server_address[1], timeout=10)
        c.request("GET", "/xrnins/MiSansLatinVF.woff2")
        r = c.getresponse()
        self.assertEqual((r.status, r.getheader("Content-Type"), r.read()), (200, "font/woff2", font))
        c.close()
        self.assertIn("font-src 'self'", r.getheader("Content-Security-Policy").split("; "))

    # ---- device logins (DeviceTokens) ---------------------------------------------------------

    def tokens_path(self):
        return os.path.join(os.path.dirname(x.Handler.app["login"].users_path), "device-tokens.json")

    def write_tokens(self, entries):
        """device-tokens.json as the server's owner writes it: a new file in the old one's place."""
        with open(self.tokens_path() + ".test", "w", encoding="utf-8") as f:
            f.write(entries if isinstance(entries, str) else json.dumps({"tokens": entries}))
        os.replace(self.tokens_path() + ".test", self.tokens_path())

    @staticmethod
    def a_token(services=("xrnins",), user="owner"):
        """(a device token, its entry in the file)."""
        token_id = os.urandom(4).hex()
        secret = base64.urlsafe_b64encode(os.urandom(32)).decode().rstrip("=")
        entry = {"id": token_id, "user": user, "device": f"device {token_id}", "services": list(services),
                 "sha256": hashlib.sha256(secret.encode()).hexdigest(), "created": 1764115200}
        return f"xrndev_{token_id}_{secret}", entry

    def device_call(self, auth, addr, method="GET", path="/api/data", body=b"", **headers):
        """(status, body, headers) of a request sent with Authorization: [auth], from [addr]."""
        conn = http.client.HTTPConnection("127.0.0.1", self.srv.server_address[1], timeout=10)
        conn.request(method, path, body=body, headers={"Authorization": auth, "X-Forwarded-For": addr, **headers})
        res = conn.getresponse()
        answer = res.status, res.read(), res
        conn.close()
        return answer

    def bearer(self, token, addr, **kw):
        return self.device_call(f"Bearer {token}", addr, **kw)[0]

    def with_password(self, addr, **kw):
        return self.device_call("Basic " + base64.b64encode(b"owner:pw").decode(), addr, **kw)[0]

    def test_a_device_token_signs_in_as_its_user(self):
        token, entry = self.a_token()
        self.write_tokens([entry])
        status, body, _ = self.device_call(f"Bearer {token}", "198.18.7.1", path="/xrnins/api/data")
        self.assertEqual(200, status)
        self.assertEqual(self.device_call("Basic " + base64.b64encode(b"owner:pw").decode(), "198.18.7.1")[1], body, "owner's, as the password reads them")

    def test_a_token_for_other_services_is_refused_and_guessed_nothing(self):
        token, entry = self.a_token(services=("xrnrule", "xrnnote"))
        self.write_tokens([entry])
        addr = "198.18.7.2"
        for _ in range(x.FAIL_LIMIT + 2):
            status, body, res = self.device_call(f"Bearer {token}", addr)
            self.assertEqual(403, status)
            self.assertIn(b"xrnins", body)
            self.assertIsNone(res.getheader("WWW-Authenticate"))
        self.assertEqual(200, self.with_password(addr), "not locked out: it guessed nothing")

    def test_a_wrong_token_is_a_wrong_login(self):
        token, entry = self.a_token()
        self.write_tokens([entry])
        addr = "198.18.7.3"
        wrong = [f"{token[:16]}{self.a_token()[0][16:]}",  # its id, another secret
                 "xrnhub_" + token[7:],  # another kind of token
                 "not-a-token"]
        wrong += [self.a_token()[0] for _ in range(x.FAIL_LIMIT)]  # ids that aren't there
        for guess in wrong[:x.FAIL_LIMIT]:  # each a new one, not one wrong login sent again
            self.assertEqual(401, self.bearer(guess, addr))
        self.assertEqual(429, self.bearer(self.a_token()[0], addr))
        self.assertEqual(200, self.bearer(token, addr), "a right one is no guess, so a lockout doesn't refuse it")
        self.assertEqual(200, self.bearer(token, "198.18.7.4"))

    def test_a_token_signs_in_only_the_owner_here_as_the_password_does(self):
        token, entry = self.a_token(user="guest")
        self.write_tokens([entry])
        self.assertEqual(403, self.bearer(token, "198.18.7.13"))

    def test_a_revoked_token_is_refused_from_its_next_request(self):
        token, entry = self.a_token()
        other, kept = self.a_token()
        self.write_tokens([entry, kept])
        self.assertEqual(200, self.bearer(token, "198.18.7.5"))
        self.write_tokens([kept])  # revoked, and nothing restarted
        self.assertEqual(401, self.bearer(token, "198.18.7.5"))
        self.assertEqual(200, self.bearer(other, "198.18.7.5"))

    def test_a_tokens_user_must_be_in_the_users_file(self):
        import bcrypt

        token, entry = self.a_token(user="sam")
        self.write_tokens([entry])
        self.assertEqual(401, self.bearer(token, "198.18.7.6"), "no sam in the users file")
        with open(x.Handler.app["login"].users_path, encoding="utf-8") as f:
            before = f.read()
        try:
            with open(x.Handler.app["login"].users_path, "a", encoding="utf-8") as f:
                f.write("sam:" + bcrypt.hashpw(b"other", bcrypt.gensalt(4)).decode() + "\n")
            self.assertEqual(403, self.bearer(token, "198.18.7.6"), "signed in, and not the owner, the only one let in here")
        finally:
            with open(x.Handler.app["login"].users_path + ".test", "w", encoding="utf-8") as f:
                f.write(before)
            os.replace(x.Handler.app["login"].users_path + ".test", x.Handler.app["login"].users_path)
        self.assertEqual(401, self.bearer(token, "198.18.7.6"), "taken out of it, sam's tokens end")

    def test_a_tokens_file_that_cant_be_read_lets_no_token_in_and_the_password_still_works(self):
        token, entry = self.a_token()
        addr = "198.18.7.7"
        broken = ("{not json", '{"tokens": {}}', "[1]")
        with unittest.mock.patch("sys.stderr", new_callable=io.StringIO) as log:
            for doc in broken:
                self.write_tokens(doc)
                self.assertEqual(503, self.bearer(token, addr), "not a 401, at which a device drops its login")
                self.assertEqual(503, self.bearer(token, addr))
                self.assertEqual(200, self.with_password(addr))
        self.assertEqual(len(broken), log.getvalue().count("can't be read, so no device token signs in"),
                         "a line for each, not for each request")
        self.write_tokens([entry])
        self.assertEqual(200, self.bearer(token, "198.18.7.8"))
        os.remove(self.tokens_path())
        self.assertEqual(401, self.bearer(token, "198.18.7.8"), "no file, no tokens")

    def test_an_entry_not_as_it_should_be_signs_no_one_in(self):
        token, entry = self.a_token()
        for bad in (dict(entry, sha256="\u00e9" * 64), dict(entry, sha256=entry["sha256"].upper()),
                    dict(entry, user="../owner"), dict(entry, user=["owner"]), dict(entry, services="xrnins"),
                    {k: v for k, v in entry.items() if k != "services"}):
            self.write_tokens([bad, "not an entry"])
            self.assertEqual(401, self.bearer(token, "198.18.7.9"), bad)

    def test_a_token_cant_become_a_sign_in_cookie(self):
        token, entry = self.a_token()
        self.write_tokens([entry])
        status, _, res = self.device_call(f"Bearer {token}", "198.18.7.10", method="POST", path="/session",
                                          **{"X-Xrn-Client": "web"})
        self.assertEqual(401, status)
        self.assertIsNone(res.getheader("Set-Cookie"))
        self.assertEqual(200, self.bearer(token, "198.18.7.10"), "and it still signs in itself")

    def test_when_a_device_was_last_here_is_written_down_now_and_then(self):
        token, entry = self.a_token()
        gone, revoked = self.a_token()
        self.write_tokens([entry, revoked])
        seen = os.path.join(os.path.dirname(x.Handler.app["login"].users_path), "device-seen", "xrnins.json")

        def written():
            st = os.stat(seen)
            with open(seen, encoding="utf-8") as f:
                return (st.st_ino, st.st_mtime_ns), json.load(f), st.st_mode & 0o777

        start = int(time.time())
        self.assertEqual(200, self.bearer(gone, "198.18.7.11"))
        self.assertEqual(200, self.bearer(token, "198.18.7.11"))
        stamp, doc, mode = written()
        self.assertGreaterEqual(doc[entry["id"]], start)
        self.assertIn(revoked["id"], doc)
        self.assertEqual(0o600, mode)
        for _ in range(3):
            self.assertEqual(200, self.bearer(token, "198.18.7.11"))
        self.assertEqual(stamp, written()[0], "not written again within DEVICE_SEEN_S")
        self.write_tokens([entry])
        with unittest.mock.patch.object(x, "DEVICE_SEEN_S", 0):
            self.assertEqual(200, self.bearer(token, "198.18.7.11"))
        stamp2, doc, _ = written()
        self.assertNotEqual(stamp, stamp2)
        self.assertEqual([entry["id"]], list(doc), "a revoked token's time goes with it")
        with open(seen, encoding="utf-8") as f:
            self.assertNotIn(token[16:], f.read())

    def test_a_token_never_reaches_the_log(self):
        token, entry = self.a_token()
        self.write_tokens([entry])
        wrong = self.a_token()[0]
        with unittest.mock.patch("sys.stderr", new_callable=io.StringIO) as log:
            self.assertEqual(200, self.bearer(token, "198.18.7.12"))
            self.assertEqual(401, self.bearer(wrong, "198.18.7.12"))
            time.sleep(0.05)
        self.assertIn("/api/data", log.getvalue())
        for secret in (token[16:], wrong[16:]):
            self.assertNotIn(secret, log.getvalue())


class SharedLoginTest(unittest.TestCase):
    """The login every xrn server shares, in this program run as it is on the server: a process of
    its own, over a users folder that other servers read too. What the block does in full is tested
    beside its master (shared/test_xrn_login.py in the home-server repo)."""

    BEFORE = "0051877"  # this server with a login of its own, as others beside it still have
    HERE = os.path.dirname(os.path.abspath(__file__))
    DATA, SESSION = "/xrnins/api/data", "/xrnins/session"  # what needs a login, and where the page signs in
    # The program as it is, but for the 2 s a wrong login waits for its answer.
    RUN = ("import importlib.util, sys\n"
           "sys.argv = sys.argv[1:]\n"
           "spec = importlib.util.spec_from_file_location('a_server', sys.argv[0])\n"
           "m = importlib.util.module_from_spec(spec)\n"
           "spec.loader.exec_module(m)\n"
           "m.FAIL_DELAY_S = 0\n"
           "m.main()\n")

    def setUp(self):
        import bcrypt

        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = tmp.name
        self.running = {}  # port -> its process
        self.write("users", "alex:" + bcrypt.hashpw(b"secret", bcrypt.gensalt(4)).decode() + "\n")
        self.token, entry = self.a_token()
        self.write("device-tokens.json", json.dumps({"tokens": [entry]}))
        self.write("bot.json", "{}")  # no bot token: the page runs, the bot doesn't

    def write(self, name, text):
        with open(os.path.join(self.dir, name), "w") as f:
            f.write(text)

    @staticmethod
    def a_token():
        """(the headers a device sends with its token, the token's entry in device-tokens.json)."""
        token_id, secret = os.urandom(4).hex(), base64.urlsafe_b64encode(os.urandom(32)).decode().rstrip("=")
        return {"Authorization": f"Bearer xrndev_{token_id}_{secret}"}, {
            "id": token_id, "user": "alex", "device": "phone", "services": ["xrnins"],
            "sha256": hashlib.sha256(secret.encode()).hexdigest()}

    @staticmethod
    def password(password="secret"):
        return {"Authorization": "Basic " + base64.b64encode(f"alex:{password}".encode()).decode()}

    def before(self):
        """The program of BEFORE, or the test is skipped where that commit isn't at hand."""
        got = subprocess.run(["git", "-C", os.path.dirname(self.HERE), "archive", self.BEFORE, "server"], capture_output=True)
        if got.returncode:
            self.skipTest(f"needs commit {self.BEFORE}, which a shallow clone leaves out")
        subprocess.run(["tar", "-x", "-C", self.dir], input=got.stdout, check=True)
        return os.path.join(self.dir, "server", "xrnins.py")

    def start(self, program=os.path.join(HERE, "xrnins.py")):
        with socket.create_server(("127.0.0.1", 0)) as s:
            port = s.getsockname()[1]
        log = os.path.join(self.dir, f"log.{port}")
        with open(log, "w") as f:
            p = subprocess.Popen([sys.executable, "-B", "-c", self.RUN, program, "--port", str(port),
                                  "--data", os.path.join(self.dir, f"data.{port}"),
                                  "--users", os.path.join(self.dir, "users"), "--config", os.path.join(self.dir, "bot.json")], stdout=f, stderr=f)
        self.running[port] = p
        self.addCleanup(self.stop, port)
        for _ in range(600):
            try:
                socket.create_connection(("127.0.0.1", port), 1).close()
                return port
            except OSError:
                if p.poll() is not None:
                    break
                time.sleep(0.05)
        with open(log) as f:
            self.fail(f"the server didn't start: {f.read()}")

    def stop(self, port):
        self.running[port].terminate()
        self.running[port].wait(10)

    def ask(self, port, way, addr="203.0.113.1", method="GET", path=DATA):
        """(status, headers, body) for a request from [addr] with the headers of [way]."""
        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=30)
        conn.request(method, path, headers={"X-Forwarded-For": addr, **way})
        res = conn.getresponse()
        body = res.read()
        conn.close()
        return res.status, {k: v for k, v in res.getheaders() if k not in ("Date", "Retry-After")}, body

    def status(self, port, way, addr="203.0.113.1"):
        return self.ask(port, way, addr)[0]

    def sign_in(self, port):
        """What a browser sends once its page has signed in there."""
        status, headers, _ = self.ask(port, {**self.password(), "X-Xrn-Client": "web"}, method="POST", path=self.SESSION)
        self.assertEqual(200, status)
        return {"Cookie": headers["Set-Cookie"].split(";")[0], "X-Xrn-Client": "web"}

    def lock_out(self, port, addr, tries=10):
        for i in range(tries):
            self.assertEqual(401, self.status(port, self.password(f"wrong {i}"), addr))
        self.assertEqual(429, self.status(port, self.password("wrong again"), addr))

    def test_the_block_is_the_masters_unedited(self):
        with open(os.path.join(self.HERE, "xrnins.py"), encoding="utf-8") as f:
            blocks = re.findall(r"^# >>> xrn shared login, sha256 (\w+) >>>\n(.*?)^# <<< xrn shared login <<<$", f.read(), re.M | re.S)
        self.assertEqual(1, len(blocks))
        self.assertEqual(blocks[0][0], hashlib.sha256(blocks[0][1].encode()).hexdigest(),
                         "The login block of xrnins.py was edited here. Every xrn server carries it: change "
                         "shared/xrn_login.py in the home-server repo instead, and run its shared/login-sync.")

    def test_a_login_counts_on_a_server_from_before_the_block_and_the_other_way_round(self):
        # The servers share a host and its logins, and get the block one after another.
        old, new = self.start(self.before()), self.start()
        for made, other in ((old, new), (new, old)):
            cookie = self.sign_in(made)
            for way in (cookie, self.token, self.password()):
                self.assertEqual([200, 200], [self.status(made, way), self.status(other, way)])
            self.assertEqual(200, self.ask(other, cookie, method="DELETE", path=self.SESSION)[0])
            self.assertEqual([401, 401], [self.status(made, cookie), self.status(other, cookie)])

    def test_a_lockout_refuses_no_one_who_is_signed_in_already(self):
        # One app with an old password had everything behind its address refused for 15 minutes.
        port, home, away = self.start(), "203.0.113.1", "198.51.100.1"
        self.assertEqual(200, self.status(port, self.password(), home))
        cookie = self.sign_in(port)
        for addr in (home, away):
            self.lock_out(port, addr)
            self.assertEqual([200, 200], [self.status(port, way, addr) for way in (self.token, cookie)])
        self.assertEqual(200, self.status(port, self.password(), home), "known there")
        right, wrong = self.ask(port, self.password(), away), self.ask(port, self.password("nope"), away)
        self.assertEqual(429, right[0], "never sent from there, it is a guess like any other")
        self.assertEqual(wrong, right)
        self.assertEqual(429, self.status(port, self.a_token()[0], home), "and so is a wrong token")
        self.assertEqual(200, self.status(port, self.password(), "198.51.100.2"))

    def test_an_app_that_goes_on_sending_an_old_login_counts_once(self):
        port, revoked = self.start(), self.a_token()[0]
        for _ in range(20):
            self.assertEqual([401, 401], [self.status(port, way) for way in (self.password("last year's"), revoked)])
        self.lock_out(port, "203.0.113.1", 8)  # ten different ones are still ten

    def test_a_restart_and_a_damaged_sign_out_list_sign_no_one_out(self):
        port = self.start()
        gone = self.sign_in(port)
        self.ask(port, gone, method="DELETE", path=self.SESSION)
        cookie = self.sign_in(port)
        self.lock_out(port, "203.0.113.1")
        self.stop(port)
        port = self.start()
        ways = (cookie, self.token, gone, self.password())
        self.assertEqual([200, 200, 401, 200], [self.status(port, way) for way in ways])
        self.write("signed-out.json", '{"half')
        self.assertEqual([200, 200, 401, 200], [self.status(port, way) for way in ways])


if __name__ == "__main__":
    unittest.main()
