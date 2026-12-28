<p align="center">
  <img src="web/icon.svg" width="72" height="72" alt="">
</p>

<h1 align="center">xrnins</h1>

The song-of-the-day list, kept by a Telegram bot. Send it a song (title, artist, genre, one per
line) and it becomes the next day's; it warns about a song that's already there, keeps an OnHold
list of songs for later, searches by title, artist, genre or "day 26", and shows leaderboards. A
page on the home server looks like the sheet did, with its Dashboard, Songs and OnHold tabs, and
lets you fix or delete anything. The same program also runs a second bot, the Daily Story Bot,
which sends the day's cover image at 2am Sydney time, and, once signed in, it keeps every song in
a YouTube playlist on your account.

Both bots used to be Google Apps Scripts: the song bot bound to a Google Sheet, the cover bot
reading a Google Drive folder. Those scripts are kept in [apps-script/](apps-script/) as the record
of what the bots did. This is the same pair, word for word in Vietnamese, with the songs in an
SQLite file and the covers in a folder on the home server, and nothing at Google. It is one Python
file, [server/xrnins.py](server/xrnins.py) (standard library plus `bcrypt`), and a page in
[web/](web/) with no build step.

![The Dashboard: each artist's songs under their name, in their genre's colour, with the Summary, Artist and Genre counts beside them. The title bar says 40 songs, 5 on hold, and covers to Day 600, 266 left](docs/screenshots/dashboard.png)

*The Dashboard, as the sheet had it: the Genre Filter and Sort Day cells, each artist's songs under
their name, and the counts beside them. Every song in these pictures is made up.*

## The song bot

It answers one chat (the `chat` in `bot.json`) and nothing else. Its messages are in Vietnamese, as
the script's were.

- **Adding.** Any message that isn't a command is a song: title, artist(s) and genre on up to three
  lines. With only a title it asks for the artist; without a genre it shows a button for each one
  (VPOP, USUK, JPOP, MISC, KPOP, GAME, INST, VOCALOID; "US-UK", "j pop", "voca" and the like are
  understood). The song takes the next day number. `/add` with the lines after it does the same.
- **Adding from a link.** A YouTube or YouTube Music link (on its own, or after `/add`) reads the
  video's name and channel, offers the title and artist made of them ("Artist - Title (Official
  MV)", "Artist「Title」", a YouTube Music "Artist - Topic" channel) with the genre buttons and a ▶
  line naming the video, and adds the song with that video as its own, so the playlist doesn't
  search for one. Lines sent then put the title and artist right and keep the video; lines after
  the link do the same at once. The video is read through YouTube's oEmbed, which takes none of
  the day's units, or, for one oEmbed won't show, through the playlist's sign-in (1 unit). A video
  that is already another song's is asked about first.
- **What it checks first.** A song that looks like one already in Songs (by title and artist, with
  the script's fuzzy match) gets a warning with that song's day and genre, and "add anyway" or
  "cancel". An artist typed in another spelling of one already there ("Vstra" for "VSTRA") is
  saved in the spelling already used, so leaderboards don't split one artist in two, and the reply
  says so. A song that is also on hold says that too.
- **After adding.** The reply has an Undo button, and a "remove from OnHold" button when the song
  was held. Both find their song by its id and title, so they still work on old messages.
- **OnHold.** `/hold` with title, artist and a note (only the title is needed) puts a song aside. A
  song already held or already in Songs is asked about first.
- **Search.** `/search` by title or artist (fuzzy, Songs and OnHold together, with a match
  percentage), by genre name, or `day 26`. Five results a page, with page buttons that keep
  working for six hours.
- **Stats.** `/stats` gives the count, the newest day, and buttons for the Genre Leaderboard, the
  Artist Leaderboard (top 15), the artist leaderboard for one genre, and the OnHold list, eight a
  page, in the order the page gives them, where each entry can be added as a song or deleted (after
  a confirmation). An entry that already has its artist and genre is added at once.
- **Reminder.** `/remind` picks an hour (or `/remind 21`, `/remind off`): from then on, at that hour
  Sydney time, the bot says "⏰ Day 296 chưa có bài." once if no song has tomorrow's day number
  yet, and nothing if one has. It's off until an hour is picked; one already past when it's picked
  starts the next day.
- **The rest.** `/cancel` drops what the bot was waiting for, and a question it asked lapses after
  an hour, so a new song is never taken as the answer to an old one. A mistyped command is
  answered as such rather than added as a song called "/serch". An error in the bot is sent to the
  chat as a crash line and the bot carries on.

<img src="docs/screenshots/bot-songs.png" width="440" alt="A transcript of the song bot: /add with a new song and its reply with an Undo button; a song already in the list and the bot's warning with Add anyway and Cancel; /search paper with two results; /stats with its menu, then the Genre Leaderboard it turns into; /hold and its reply">

*The song bot's real replies: `server/xrnins.py`, unchanged, run on the laptop against a
stand-in for Telegram's Bot API, and sent made-up messages. Shown as a plain transcript, not as
Telegram draws it.*

## The page

![The Songs tab with one row open to be fixed: title, artists, day and genre fields, Save, Cancel and Delete](docs/screenshots/songs.png)

*Songs, with a row opened by a double click. The yellow row under the header adds a song; its Day No
is already the next day.*

The page replaces the sheet, and looks like it. The same tabs along the bottom, the same fills
(green headers, yellow cells to change, pink artist rows, each title in its genre's colour) and the
same columns, full width, with the top rows frozen while the rest scrolls:

- **Dashboard:** Genre Filter and Sort Day, each artist's songs under their name (the artist with
  most songs first), and the Summary, Artist (top 12) and Genre counts beside them. Double-click a
  song to fix it in Songs.
- **Songs:** Title, Artist(s), Day No and Genre, with a genre filter and Sort Day (newest first, or
  oldest first as the sheet had them). The yellow row under the header adds a song (a YouTube link
  pasted as its title fills in the title and artist, and ▶ beside Add is its video); double-click a
  row (double-tap on a phone) to fix or delete it, or press its Fix. A row being fixed stays as typed
  while Find or a filter narrows the list, and is asked about before it closes with changes. Songs the Dashboard can't place
  (an unknown genre, no day) are still listed here so they can be fixed.
- **OnHold:** Title, Artist(s), Genre (which can wait) and Note, with a genre filter (or "No
  genre"), a row to add to, and Add as a song, Fix and Delete. Drag a row by its ⠿ grip to move it
  (a finger works too), or focus the grip and press the up and down arrows; the bot's OnHold list
  keeps the same order. Random picks one of the holds on show (the filter and Find count), picks
  it out and scrolls to it; pressed again, it picks another. Fix changes the hold where it stands. Add as a song opens a different form
  in green: the song it will be, in its genre's colour, with its day (the next one unless typed) and,
  once there's a playlist, its YouTube link; its button says the day it goes in as.

![The OnHold tab: five held songs with their genres and notes, the genre filter and Random above them, a grip on each to drag it, and Add as a song, Fix and Delete](docs/screenshots/onhold.png)

*OnHold. "Add as a song" moves a held song into Songs in one step.*

One click on a row only picks it out, so reading down a list doesn't open a form in it. **Find**,
at the top right (or `/`, or Ctrl+F), narrows whichever tab is shown: the Dashboard's artists and
its counts, Songs by title or artist, and OnHold by title, artist or note, whatever the accents.
Escape puts a row being fixed back as it was.
`#song/<id>` in the address, which xrnhub's search opens a song with, shows that song picked out in
Songs, without opening it to be fixed.

A change made on the page while the bot changed the same song (or another tab did) isn't lost: the
save is refused with the song as it is now, and the form keeps what was typed. A banner under the
title bar says when the bot isn't running, can't reach Telegram or isn't hearing its chat ("Bot
off: no token in bot.json", "Bot off: the chat in bot.json isn't a chat id", "Bot: can't reach
Telegram", "Bot: ignored another chat: a message came from chat 4242, but the "chat" in bot.json
is 100", "Bot: two copies running" and so on), and the same of the Daily Story Bot ("Covers bot
off", "Covers bot: Telegram refused it", "Cover missing: Day 309", "Cover not sent: Day 309",
"Covers end at Day 600 · 25 left"); with both bots running there is none. The title bar shows how
far the covers go ("Covers to Day 600 · 292 left"). The page loads the songs again when it's shown
again (the tab, or the hub window, gets focus), unless a row is open being fixed, so a song added
through the bot shows. The page follows the device's light or dark setting.

<table>
  <tr>
    <td><img src="docs/screenshots/phone-dashboard.png" width="300" alt="The Dashboard on a phone, dark: the Summary, Artist and Genre counts above the artists' songs"></td>
    <td><img src="docs/screenshots/phone-songs.png" width="300" alt="The Songs tab on a phone, dark: rows wrap to fit, and the add row opens from a button"></td>
  </tr>
</table>

*On a phone (here in dark mode) the tables fit the screen: the rows wrap, the counts sit above the
Dashboard's artists, the Note column folds under the title, and the rows to add to open from a
button. With a playlist, each song's ▶ stays in a narrow column of its own.*

It's at `/xrnins` on the home server's public address, for the server's owner only, signed in
with the sync password.

## The daily cover

The Daily Story Bot is a second Telegram bot with its own token, and stays a separate bot. It used
to be its own Apps Script ([apps-script/coverbot.gs](apps-script/coverbot.gs)) reading a Google
Drive folder of covers. Each cover is `Day_<n>.png`, Day 263 being 18 Oct 2026. xrnins runs that
bot too, and keeps the covers on the server, in `~/xrnins/data/covers`. It doesn't make covers;
they're made elsewhere and copied up.

- At **2am Sydney time**, daylight saving or not, it sends that day's cover to its chat with the
  caption "Day 295's cover · Title — Artist ▶": the song of the same day (the covers and the songs
  count days alike), and a link to its video when it has one. `/sendnow` sends it at once, and `/start` says hello, as before. It
  answers only its own chat.
- It notes the day it last sent. A restart never sends a cover twice, and a server that was off at
  2am sends that day's cover once it's back (never an older one). The night the clocks go forward
  it sends at 3am; the night they go back, once.
- A missing cover is said once in the chat, with its name.
- From 30 days before the last cover on the server, each day's send logs
  `covers: low: the covers end at Day 600 (20 Sep 2027), 30 days on`, which xrnhub's log page
  shows as a warning.
- When Telegram can't be reached or says to try later (a 429 or a 5xx), the cover is sent again
  after 5 minutes, then 10, 20 and every 30 (longer if Telegram asks), until it goes.
- Covers stay on the server once sent. The script moved the last five to the bin.
- The covers are left out of the server's backups. A year of them is 38 MB, and backups are kept
  for 60 days. Keep the zip they came from.
- It needs time zone data, which Termux's Python lacks; `deploy.sh` installs `tzdata`. Without it
  no cover goes out, and the log and `check --covers` say why.

<img src="docs/screenshots/bot-cover.png" width="440" alt="A transcript of the Daily Story Bot: /start and its greeting, then /sendnow, its please-wait line, and the day's cover with the caption Day 334's cover · Tàu Đêm — Hà Minh Anh, that day's song">

*The Daily Story Bot's real replies to `/start` and `/sendnow`, recorded the same way, with a
made-up cover.*

## The YouTube playlist

Every song can also be a video in one YouTube playlist on your account, kept in day order as songs
come, change and go. It's off until you sign the server in (below); until then the page looks as it
always has.

- **Finding the video.** For each song the server searches YouTube for its title and artists and
  takes the result most like the song itself: its title in the video's, its artist in the video's
  or the channel's name, an official channel (an artist's own, VEVO, "– Topic") ahead of the rest,
  and covers, karaoke, remixes, lofi, sped-up and live versions behind, unless the song's own title
  says so.
- **Keeping it.** A new song is in the playlist within a minute, at its day's place. A renamed song
  is searched again and its video swapped in place; a song moved to another day has its video moved;
  a deleted (or undone) song takes its video with it. Videos you put in the playlist yourself are
  left alone, and a video already there when the playlist is first used is taken as its song's
  instead of added twice.
- **Fixing one.** In Songs, ▶ beside a song opens its video. Fix the song, and its YouTube field
  takes another link (youtu.be, watch, Shorts or YouTube Music): that video stays the song's even
  if it's renamed. Empty the field to search again; tick "Not in playlist" to leave the song out.
  A video taken out of the playlist on YouTube stays out, and shows as left out. ▷ is a video on
  its way in, ? a song nothing was found for, and ! one YouTube won't take or no longer has: deleted
  or made private (before it went in, or after: the playlist is read every 6 hours, and such a
  video comes out of it), a pasted link that doesn't play, or one YouTube refused, with its reason
  ("Refused: …"). A song with ! waits for another link, or a rename, and the others carry on.
- **The quota.** Google gives a project 10,000 units a day: a search costs 100 and each change to
  the playlist 50, so a new song costs 150. The server spends up to 9,000 a day, newest songs
  first, and carries on after midnight Pacific time (about 6pm in Sydney) when the day's run out:
  a list of 300 songs goes in over five or six days, after which a day's new song is a small part
  of one day's units. While YouTube says it's busy, it's asked less and less often, and spends at
  most about a quarter of a day's units on it, so the day's song still goes in once it answers. "Playlist 120/313" above the songs says how far it's got.
- **The sign-in** is a Google OAuth refresh token kept under `"youtube"` in `bot.json`, beside the
  bots' tokens, readable only by you. If it stops working (you took the access back, or the
  Google project's app was left in testing, where sign-ins last 7 days), the page's banner says
  "YouTube: signed out" until `youtube-login` is run again.

### Setting it up

It needs a Google Cloud project of your own, which takes ten minutes once:

1. At <https://console.cloud.google.com>, make a project (any name), and under **APIs & Services →
   Library** turn on **YouTube Data API v3**.
2. Under **Google Auth Platform**: in **Branding**, give the app a name (without "YouTube" or
   "Google" in it) and your address as the support and developer contact. Google wants a home
   page, a privacy policy and terms on an authorized domain; this repo's `gh-pages` branch has
   them at <https://xernnn.github.io/xrnins/> (`privacy.html`, `terms.html`), so the authorized
   domain is `xernnn.github.io`. Leave the logo empty: a logo makes Google insist on reviewing the
   app. In **Audience**, choose **External**, then **Publish app** so it's *In production*. (Left in
   *Testing*, the sign-in ends after 7 days.) Google doesn't need to review an app only you use:
   when you sign in it says the app isn't verified, and **Advanced → Go to …** carries on.
3. In **Clients**, make a client of the type **TVs and Limited Input devices**, and keep its client
   ID and secret to hand.
4. On the server, sign in. It asks for the ID and secret, then shows a code to type at
   google.com/device on your phone, where you pick the YouTube account (or channel) the playlist
   is for. Then press Enter for a new playlist, named and private, unlisted or public as you like,
   or paste the link of one of yours.

   ```sh
   ssh -t homeserver 'python ~/xrnins/xrnins.py youtube-login --config ~/.config/xrnins/bot.json'
   ssh homeserver 'SVDIR=$PREFIX/var/service sv restart xrnins'
   ```

The log says how it goes, on `youtube:` lines (`youtube: Day 307 is in the playlist`,
`youtube: quota` when the day's units are spent).

## How it differs from the scripts

- **The bots ask Telegram for messages** (long polling) instead of Telegram posting to a web app, so
  they need no public address and no webhook key. Each bot keeps its own place in its own updates,
  saved before an update is handled, so one that crashes the bot is skipped rather than added twice.
- **Records have ids, not rows.** An imported song keeps its sheet row as its id, so the buttons on
  the script's old messages (Undo, the OnHold list) still find the right song.
- **The matching is the script's, exactly.** Normalising, the duplicate checks and the search scores
  were run side by side with code.gs on the real list: 57,000 comparisons, none different.
- **One lock** covers every read and write of the store, so the bot and the page never interleave
  (what the script needed LockService for).
- **Covers are sent from disk**, uploaded with the message, where the script handed Telegram a file
  from Drive.

## Signing in, and what the page refuses

- Everything under `/api` needs the owner: the first user in the users file shared with the sync
  services (`~/.config/xrn-sync/users`), by Basic auth or by the shared sign-in cookie with an
  `X-Xrn-Client` header. The page signs in once and keeps the cookie for 30 days.
- Signing out ends that cookie on every server that takes it (xrnhub, xrnloop-sync and
  xrnrule-sync too), through `signed-out.json` beside the users file.
- A device can sign in with a device token of its own instead (`Authorization: Bearer
  xrndev_…`): one login per device, for the services it uses, kept as a SHA-256 in
  `device-tokens.json` beside the users file and revoked on its own. Only the owner's let in, and
  none can be traded for the cookie. A wrong one counts as a wrong password. One made for the
  service `xrnins` signs in.
- Ten different wrong passwords from one address within 15 minutes lock that address out (429) until
  they age out, but for the devices already signed in there, and a right one clears only its own
  name's mistakes.
- Writes from another site's page are refused. Bodies over 64 KB, text past the field limits
  (title 200, artists 300, note 1,000), control characters and lone surrogates get a 400, and every
  change to a song or hold needs `If-Match` with the version it was read at (412 otherwise).

The API, for completeness (all JSON):

| | |
|---|---|
| `GET /health` | `ok`, no login (for monitoring) |
| `POST /session`, `DELETE /session` | sign in with Basic auth and get the cookie; sign out |
| `GET /api/data` | every song and OnHold entry, the genres, their colours and the next day, and each song's video once a playlist is set up |
| `GET /api/status` | whether each bot is reaching Telegram, the last cover sent (`sent`), the one due by now (`due`) and the last there is (`last`), and how the YouTube playlist is doing |
| `GET /api/video?link=<link>` | a YouTube link's video: `{video, name, channel, title, artists}`, the title and artists read from its name and channel; 404 when YouTube has no such video |
| `POST /api/songs` | `{title, artists, genre, day?, fromHold?, video?}`; the day defaults to the next; `video`, a YouTube link, is the song's from the start |
| `PUT`, `DELETE /api/songs/<id>` | with `If-Match: "<updated>"` |
| `POST /api/youtube/<id>` | `{video: "<link>"}` sets a song's video by hand, `{video: ""}` searches again, `{skip: true}` leaves it out |
| `POST /api/holds` | `{title, artists?, genre?, note?}`: it goes at the end of the list |
| `PUT`, `DELETE /api/holds/<id>` | with `If-Match: "<updated>"` |
| `POST /api/holds/<id>/move` | `{"before": <id>}` or `{"after": <id>}`: moves it in the list; not an edit, so it needs no `If-Match` |

## On the server

It runs on the home server as the runit service `xrnins`, on port 5239, published at
`/xrnins` through Tailscale Funnel. Version 1.6.0: `VERSION` in `server/xrnins.py`, which
`xrnins.py --version` prints and every answer's `Server` header carries. It was called xrninsta
until 30 November 2026. Its files:

- `~/xrnins/xrnins.py` and `~/xrnins/web/`: what `deploy.sh` copies up.
- `~/xrnins/data/xrnins.sqlite`: the songs, the holds, and each bot's place and state.
- `~/xrnins/data/covers/`: the covers.
- `~/.config/xrnins/bot.json`: the bots' tokens and chats, and the YouTube sign-in, readable only
  by the owner: `{"token": ..., "chat": ..., "covers": {"token": ..., "chat": ...}, "youtube":
  {"client_id": ..., "client_secret": ..., "refresh_token": ..., "playlist": ...}}`. Never in this
  repo.
- The log: `$PREFIX/var/log/sv/xrnins/current`. A bot says each change of state once:
  `bot: ok`, `covers bot: ok`, `covers: ok`, or `webhook` (Telegram still sends to the Apps
  Script), `twice` (another copy is polling with the same token), `nochat`, `badchat` (the chat
  in bot.json isn't a chat id, the number Telegram gives a chat, so it answers no one; said as soon
  as it starts), `otherchat` (a message came from a chat other than bot.json's, until bot.json's
  own chat is heard from again), `unreachable`, `refused`. A connection lost or a busy answer is
  tried again at once and said, here and on the page, only after five minutes of it, and then once
  more when it's over (`bot: ok: back after 12 min`). The playlist says `youtube: ok`, `quota`
  (the day's units are spent), `signin` (run `youtube-login` again), `noplaylist`, `busy` (YouTube said it's busy;
  tried again in five minutes, then ten, doubling to an hour, and once an hour after 1,500 units
  of busy answers in a day), `unreachable` or `error`. Every update a bot ignores is logged
  with the chat it came from (`bot: update 812 from chat 4242 ignored: ...`), never with what it
  said, so a wrong chat id in bot.json shows the right one in the log.

`server/deploy.sh [--force] [ssh-host]` (default `homeserver`) installs or updates it. It runs the
tests first, refuses uncommitted changes to `server/xrnins.py` or `web/` (`--force` sends them
anyway), says which branch and commit it sends, copies the program and its page together, installs
`tzdata`, makes the service the first time and restarts it after, waits for `/health`, checks
`/xrnins/health` too (another program on the port wouldn't answer it), publishes `/xrnins`, and
ends with `check` for each bot. It leaves the songs, the covers and `bot.json` alone. The service's
run script calls `~/.local/bin/sv-guard 5239 ~/xrnins/xrnins.py` just before it starts the program,
as every other service's does, so a copy left running by a dead supervisor is stopped instead of
holding the port. The guard comes from the home-server repo (`phone/install-sv-guard`); without it
on the phone, `deploy.sh` changes nothing and says so. At the end it lists what it did.

The commands, all on the server:

```sh
python ~/xrnins/xrnins.py song-bot --config ~/.config/xrnins/bot.json        # asks for the song bot's token and chat
python ~/xrnins/xrnins.py check --config ~/.config/xrnins/bot.json          # which bot, which chat, where its messages go
python ~/xrnins/xrnins.py check --covers --config ~/.config/xrnins/bot.json --data ~/xrnins/data   # and how far the covers go
python ~/xrnins/xrnins.py webhook-off [--covers] --config ~/.config/xrnins/bot.json   # take a bot's messages from the Apps Script
python ~/xrnins/xrnins.py import <export.xlsx> --data ~/xrnins/data [--replace]
python ~/xrnins/xrnins.py covers <zip or folder> --data ~/xrnins/data
python ~/xrnins/xrnins.py covers-bot --config ~/.config/xrnins/bot.json      # asks for the cover bot's token and chat
python ~/xrnins/xrnins.py youtube-login --config ~/.config/xrnins/bot.json   # signs in to YouTube and picks the playlist
```

## Moving over from the scripts

Both bots have moved (November 2026). The steps are kept here for setting it up again.

### The song bot

1. Install it: `server/deploy.sh`. The page runs, and the bot waits for its token.
2. Give it the bot. The token and chat id are in the Apps Script project's settings, under Script
   properties (`BOT_TOKEN`, `ALLOWED_CHAT_ID`). `song-bot` asks for both, so the token never goes
   on a command line, refuses a chat id that isn't a number, and keeps the cover bot's part of
   bot.json:

   ```sh
   ssh -t homeserver 'python ~/xrnins/xrnins.py song-bot --config ~/.config/xrnins/bot.json'
   ssh homeserver 'SVDIR=$PREFIX/var/service sv restart xrnins'
   ssh homeserver 'python ~/xrnins/xrnins.py check --config ~/.config/xrnins/bot.json'
   ```

   The bot answers only that chat. `check` names the bot and its chat, and says Telegram still
   sends its messages to the Apps Script. Nothing has moved yet.
3. Download the sheet as .xlsx (File, Download, Microsoft Excel) and import it:

   ```sh
   scp ~/Downloads/<the export>.xlsx homeserver:~/xrnins/import.xlsx
   ssh homeserver 'python ~/xrnins/xrnins.py import ~/xrnins/import.xlsx --data ~/xrnins/data && rm ~/xrnins/import.xlsx'
   ```

   It says how many songs and OnHold entries it read, and how many have a genre the bot doesn't
   know or no day; those are kept, and the Songs tab shows them.
4. Switch: `ssh homeserver 'python ~/xrnins/xrnins.py webhook-off --config ~/.config/xrnins/bot.json'`.
   Telegram stops posting to the script and the bot here takes the messages, those waiting
   included, within a minute. It also sets the bot's command list.
5. In the Apps Script editor, delete the trigger that refreshes the Dashboard every 10 minutes, and
   don't run `setupBot` or `forceSetWebhook` again: either would point Telegram back at the script.
6. Retire the script's web app: in the editor, Deploy, Manage deployments, pick each active
   deployment, Archive. Its address then answers nothing, so the URL in `code.gs` is dead.

Add songs only through the bot between steps 3 and 4 if you're willing to import again; the import
won't run over songs that are already there without `--replace`. A replace keeps each song's video
with the song (the same title and artists), whichever row of the sheet it's on now, and takes the
videos of songs no longer in the file out of the playlist.

### The cover bot

1. Deploy (`server/deploy.sh`) so the server has the commands below.
2. Copy the covers. A zip of the Drive folder works as it is, and so does a folder of PNGs:

   ```sh
   scp output_stories.zip homeserver:~/xrnins/covers.zip
   ssh homeserver 'python ~/xrnins/xrnins.py covers ~/xrnins/covers.zip --data ~/xrnins/data && rm ~/xrnins/covers.zip'
   ```

   It says how far the covers go and which are missing. Add more the same way. A cover with a name
   already there replaces it. Anything that isn't a `Day_<n>.png` PNG within Telegram's 10 MB is
   skipped, and the first few skipped are named.
3. Give it the bot. The token and chat are in the cover script's Project Settings, under Script
   properties (`BOT_TOKEN`, `ALLOWED_CHAT_ID`). The command asks for both, so the token never goes
   on a command line, and refuses the song bot's token:

   ```sh
   ssh -t homeserver 'python ~/xrnins/xrnins.py covers-bot --config ~/.config/xrnins/bot.json'
   ssh homeserver 'SVDIR=$PREFIX/var/service sv restart xrnins'
   ```

   Started after 2am, it takes that day's cover as sent by the script, and starts with tomorrow's.
4. Switch: `ssh homeserver 'python ~/xrnins/xrnins.py webhook-off --covers --config ~/.config/xrnins/bot.json'`.
   `check --covers` (add `--data ~/xrnins/data` for the covers) shows where its messages go.
5. In the cover script's Triggers, delete the daily trigger for `sendDailyStory` before the next
   2am, or both send that night's cover. Don't run `forceSetWebhook` again.
6. Archive its web app the same way (Deploy, Manage deployments, Archive), so the URL in
   `coverbot.gs` is dead too.

## Running it on the laptop

Python 3.11 or newer, plus `bcrypt`.

```sh
python3 server/xrnins.py --port 5239 --data ./data --users <htpasswd file> --config bot.json
```

Open `http://127.0.0.1:5239/xrnins/` and sign in as the users file's first user. Without a token
in bot.json the page runs and the bot doesn't, and the page says "Bot off". Don't give a laptop
copy a real bot's token while the server's copy runs: Telegram hands each update to one poller,
and both log `twice`.

The page is set in MiSans, the font of every xrn app, served with it (`web/MiSansLatinVF.woff2`).

## Tests

```sh
cd server && python3 -m unittest test_xrnins
node --test test
node --test test/page.e2e.mjs
```

The first (202 tests) drive both bots against a fake Telegram, keep a playlist against a fake
YouTube (searches, inserts, moves, removals, the day's quota, sign-in, reading a pasted link), import a made-up sheet, add
made-up covers, use the page's API over HTTP, and run `deploy.sh` against a made-up phone, fresh and
as an earlier run left it; the second (27) check the page's own arithmetic (`web/model.js`: the
Dashboard's groups and counts, the Songs tab's find and order, the double click, the error labels,
the bots' banner and the covers' runway, a pasted link, when the page loads again, the song an address
names, and each song's video mark and link); the third drives the page itself in headless Chromium
against a made-up server (skipped where there is no Chromium): what's typed in it isn't lost without
a word. Every song in them is made up; never add real ones, an export of the sheet, or a real
cover, to this repo. `.gitignore` keeps out `*.xlsx`, `*.csv`, `*.zip` and every
PNG but the screenshots.

The page's screenshots come from a copy of the server run on the laptop with made-up songs and no
bot token, in headless Chromium. The bots' come from their real code, run on the laptop with its
Telegram address pointed at a stand-in on 127.0.0.1 that answers `getUpdates`, `sendMessage`,
`sendPhoto` and the rest; made-up messages went in, and the replies that came out were laid out as
a plain transcript and screenshotted in headless Chromium. Nothing reached Telegram.

## Files

| | |
|---|---|
| `server/xrnins.py` | the bots, the store, the YouTube playlist, the importer and the page's server, in one file |
| `server/test_xrnins.py` | its tests |
| `server/deploy.sh` | installs or updates it on the home server |
| `web/` | the page: `index.html`, `app.js` (the DOM), `model.js` (the arithmetic), `style.css`, the icon, and the font with its note (`web/README.md`) |
| `test/page.test.mjs`, `test/page.e2e.mjs` | the page's tests, without a browser and in one |
| `apps-script/code.gs`, `apps-script/coverbot.gs` | the Apps Scripts it replaced |
| `docs/screenshots/` | the pictures above |

## Licence

MIT, in [LICENSE](LICENSE), except the font.

## Credits

MiSans by Xiaomi, used under the MiSans font licence (free for commercial use when the software
notes that it uses MiSans). The font files are not covered by this repository's licence.
https://hyperos.mi.com/font/en/
