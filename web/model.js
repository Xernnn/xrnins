// The page's arithmetic, apart from the DOM so `node --test test` can check it: what the sheet's
// Dashboard showed for a filter, and which songs the Songs tab lists, in what order.

export const TOP_ARTISTS = 12;

export const fold = (s) => String(s || '').toLowerCase().normalize('NFD').replace(/\p{M}/gu, '').replace(/đ/g, 'd');
export const splitArtists = (t) => String(t || '').split(',').map((s) => s.trim()).filter(Boolean);
const byName = (a, b) => a.localeCompare(b);

// The words typed into Find, found in any of a record's texts whatever their accents or case.
export function matches(words, ...texts) {
  const find = fold(String(words || '').trim());
  return !find || texts.some((text) => fold(text).includes(find));
}

// How well each of [rows] fits Find's words, as { id: how like, up to 1 }: 1 for those the words are in,
// or, when they're in none, what the server found like them ([near]): a letter off, "day 26" or a
// genre's name.
function fits(rows, words, near, texts) {
  const has = rows.filter((r) => matches(words, ...texts(r)));
  return has.length || !near ? Object.fromEntries(has.map((r) => [r.id, 1])) : near;
}
const songTexts = (s) => [s.title, s.artists];

// The Dashboard: songs grouped under each of their artists, the artist with most songs first, and
// the summary beside it. Like the sheet, it leaves out songs it can't place: no title, no artist, an
// odd day or a genre it doesn't know. Find keeps the songs whose title or artists hold its words,
// so an artist's name brings up all of theirs, and the summary counts what's shown.
export function dashboard(data, { genre = 'ALL', oldest = false, words = '', near = null } = {}) {
  const placed = data.songs
    .filter((s) => s.title.trim() && s.artists.trim() && Number.isFinite(s.day) && s.day >= -5 && data.genres.includes(s.genre))
    .filter((s) => genre === 'ALL' || s.genre === genre);
  const fit = fits(placed, words, near, songTexts);
  const rows = placed.filter((s) => fit[s.id]);
  const byArtist = new Map();
  const genreCount = new Map();
  for (const s of rows) {
    genreCount.set(s.genre, (genreCount.get(s.genre) || 0) + 1);
    for (const a of splitArtists(s.artists)) {
      if (!byArtist.has(a)) byArtist.set(a, []);
      byArtist.get(a).push(s);
    }
  }
  const order = oldest ? (a, b) => a.day - b.day : (a, b) => b.day - a.day;
  const artists = [...byArtist.entries()]
    .map(([name, songs]) => ({ name, songs: songs.slice().sort(order) }))
    .sort((a, b) => b.songs.length - a.songs.length || byName(a.name, b.name));
  return {
    songs: rows.length,
    artists,
    top: artists.slice(0, TOP_ARTISTS).map((a) => [a.name, a.songs.length]),
    genres: [...genreCount.entries()].sort((a, b) => b[1] - a[1] || byName(a[0], b[0])),
  };
}

// The Songs tab: every song, odd ones included so they can be fixed, found by title or artist
// whatever the accents, newest first unless asked for the sheet's own order; ones only like Find's
// words, the closest first. [keep] is the id of the one being fixed, which stays on show whatever is
// asked for.
export function songList(data, { words = '', genre = 'ALL', oldest = false, keep = null, near = null } = {}) {
  const order = oldest ? (a, b) => a.day - b.day || a.id - b.id : (a, b) => b.day - a.day || b.id - a.id;
  const picked = (s) => genre === 'ALL' || s.genre === genre;
  const fit = fits(data.songs.filter(picked), words, near, songTexts);
  return data.songs
    .filter((s) => s.id === keep || (picked(s) && fit[s.id]))
    .sort((a, b) => (fit[b.id] ?? 1) - (fit[a.id] ?? 1) || order(a, b));
}

// The OnHold tab: the songs on hold, in their order, found by title, artist or note. [genre] is ALL,
// NONE (those with no genre yet) or one genre; [keep] and [near] as in songList.
export const NO_GENRE = 'NONE';
export function holdList(data, { words = '', genre = 'ALL', keep = null, near = null } = {}) {
  const known = (h) => data.genres.includes(h.genre);
  const picked = (h) => genre === 'ALL' || (genre === NO_GENRE ? !known(h) : h.genre === genre);
  const fit = fits(data.holds.filter(picked), words, near, (h) => [h.title, h.artists, h.note]);
  return data.holds
    .filter((h) => h.id === keep || (picked(h) && fit[h.id]))
    .sort((a, b) => (fit[b.id] ?? 1) - (fit[a.id] ?? 1));
}

// Where a hold dragged in the list lands, as the server takes it: {before: id} or {after: id}, or null
// when it stays where it was. [shown] are the ids of the rows on show (a filter may hide some), [id]
// the dragged one's, and [at] the gap it was dropped in, counted among the rows on show without it.
export function holdDrop(shown, id, at) {
  const from = shown.indexOf(id);
  const rest = shown.filter((x) => x !== id);
  if (from < 0 || !rest.length || at === from) return null;
  return at < rest.length ? { before: rest[Math.max(0, at)] } : { after: rest[rest.length - 1] };
}

// One of [items] at random, for OnHold's Random: never the one picked last ([lastId]) while there's
// another to pick. [rand] gives a number in [0, 1), as Math.random does.
export function randomPick(items, lastId = null, rand = Math.random) {
  const pool = items.length > 1 ? items.filter((it) => it.id !== lastId) : items;
  return pool.length ? pool[Math.min(pool.length - 1, Math.floor(rand() * pool.length))] : null;
}

// The holds after that move, as the server will have them: shown at once, before it answers.
export function movedHolds(holds, id, { before, after }) {
  const moving = holds.find((h) => h.id === id);
  const rest = holds.filter((h) => h.id !== id);
  const at = rest.findIndex((h) => h.id === (before ?? after));
  if (!moving || at < 0) return holds;
  rest.splice(before !== undefined ? at : at + 1, 0, moving);
  return rest;
}

// A row opens to be fixed on a second click or tap on it within this long: one click only picks it,
// so scrolling past or reading along with a finger or the mouse doesn't open a form under it.
export const DOUBLE_MS = 400;

// Whether a click on the row [key] at [now] is the second of two: [last] is the click before, as
// { key, at }. A phone's double tap counts as well as a mouse's double click.
export function secondClick(last, key, now) {
  return Boolean(last) && last.key === key && now - last.at < DOUBLE_MS;
}

// The page reloads its songs when it's shown again (the tab or the hub window gets focus), so a song
// added on another device shows without a reload: unless a row is open being fixed, which a reload would
// close with what was typed in it, or a load is under way or was moments ago (focus and visibility
// often come together).
export const REFRESH_GAP_MS = 2000;

export function shouldRefresh({ hidden, shown, editing, loading, last, now }) {
  return !hidden && shown && !editing && !loading && now - last >= REFRESH_GAP_MS;
}

// A short label for a request that failed with HTTP [status], or with none when the server
// couldn't be reached at all: the page shows it in place of the songs, which it can't show.
export function failLabel(status) {
  if (!status || status === 502 || status === 503 || status === 504) return 'Server unreachable';
  if (status === 401) return 'Wrong name or password';
  if (status === 403) return 'Not the owner';
  if (status === 429) return 'Too many tries';
  return `Error ${status}`;
}

// What to say of a change the server didn't take: its own words where it has some. A server that's
// away has none, whether nothing answers or the proxy in front of it does, with an empty 502.
export function saveLabel({ status, message }) {
  if (failLabel(status) === 'Server unreachable') return 'Not saved. Check the connection.';
  return message || `Not saved: ${failLabel(status)}`;
}

// What the banner under the title bar says about the Daily Story Bot, from /api/status's covers, or
// null when it's sending them on time: off, refused, a cover missing or not sent, or the covers
// running out.
const COVER_BOT_WORDS = {
  off: 'Covers bot off',
  webhook: 'Covers bot: messages still go to the Apps Script (run webhook-off)',
  nochat: 'Covers bot off: no chat in bot.json',
  badchat: "Covers bot off: the chat in bot.json isn't a chat id",
  otherchat: 'Covers bot: ignored another chat',
  twice: 'Covers bot: two copies running',
  unreachable: "Covers bot: can't reach Telegram",
  refused: 'Covers bot: Telegram refused it',
  error: 'Covers bot error',
};
const COVER_SEND_WORDS = {
  nochat: COVER_BOT_WORDS.nochat,
  badchat: COVER_BOT_WORDS.badchat,
  nozone: 'Covers off: no time zone data (pip install tzdata)',
  missing: (send) => `Cover missing: Day ${send.sent}`,
  refused: (send) => (send.error ? `Cover refused: ${send.error}` : 'Cover refused'),
  unreachable: "Cover: can't reach Telegram",
  error: (send) => (send.error ? `Cover error: ${send.error}` : 'Cover error'),
  low: (send) => `Covers end at Day ${send.last} · ${coversLeft(send)} left`,
};

const coversLeft = (send) => Math.max(0, send.last - send.due);

export function coverLabel(covers) {
  if (!covers) return null;
  const bot = covers.bot || {};
  const send = covers.send || {};
  const said = [];
  const botWords = COVER_BOT_WORDS[bot.state];
  if (botWords) said.push(['refused', 'error', 'otherchat'].includes(bot.state) && bot.error ? `${botWords}: ${bot.error}` : botWords);
  if (bot.state !== 'off') {
    const sendWords = COVER_SEND_WORDS[send.state];
    if (sendWords) said.push(typeof sendWords === 'function' ? sendWords(send) : sendWords);
    // Behind: the day due by now has had no try that settled it (a send that failed says so above).
    else if (Number.isFinite(send.due) && send.sent > 0 && send.sent < send.due) said.push(`Cover not sent: Day ${send.due}`);
  }
  const words = [...new Set(said)];
  return words.length ? words.join(' · ') : null;
}

// "Covers to Day 600 · 292 left": how far the covers go from the one due now. Null when it isn't known.
export function coverFigure(covers) {
  const send = (covers && covers.send) || {};
  if (!Number.isFinite(send.last) || !Number.isFinite(send.due)) return null;
  return `Covers to Day ${send.last} · ${coversLeft(send)} left`;
}

// ---- the YouTube playlist ----

// The video a YouTube link names (youtu.be, watch?v=, Shorts, YouTube Music), or null: as the server reads it.
export function videoOf(link) {
  const text = String(link || '').trim();
  if (/^[A-Za-z0-9_-]{11}$/.test(text)) return text;
  const m = text.match(/(?:[?&]v=|youtu\.be\/|\/shorts\/|\/embed\/|\/live\/)([A-Za-z0-9_-]{11})(?![A-Za-z0-9_-])/);
  return m ? m[1] : null;
}

// The video a YouTube or YouTube Music link in [text] names: '' for a YouTube link that names none (a
// channel, a playlist), null for no YouTube link at all. A bare id isn't a link: a title can be 11 letters.
const YT_LINK = /(?:https?:\/\/)?(?:[A-Za-z0-9-]+\.)?(?:youtube\.com|youtu\.be|youtube-nocookie\.com)(?:\/\S*)?/i;
export function linkedVideo(text) {
  const m = String(text || '').match(YT_LINK);
  return m ? videoOf(m[0]) || '' : null;
}

export const watchLink = (video) => `https://www.youtube.com/watch?v=${video}`;

// The mark beside a song for its video: in the playlist, found and on its way, left out, unavailable or
// refused by YouTube (with its reason), or nothing found. Null before it's been looked for.
export function tubeMark(tube) {
  if (!tube) return null;
  if (tube.skip) return { mark: '–', state: 'out', label: 'Not in playlist' };
  if (tube.note) return { mark: '!', state: 'bad', label: tube.note === 'unavailable' ? 'Video unavailable' : `Refused: ${tube.note}` };
  if (tube.video) {
    const label = [tube.name, tube.channel].filter(Boolean).join(' · ') || tube.video;
    return tube.inList ? { mark: '▶', state: 'in', label } : { mark: '▷', state: 'next', label };
  }
  return tube.searched ? { mark: '?', state: 'none', label: 'No video found' } : null;
}

// What saving a song's form asks of its video, from what the form shows: null when nothing changed.
// [link] is the YouTube field, [out] the "Not in playlist" box.
export function tubeChange(tube, link, out) {
  const was = tube || {};
  if (out) return was.skip ? null : { skip: true };
  const typed = String(link || '').trim();
  if (was.skip) return { video: typed };
  if (!typed) return was.video ? { video: '' } : null;
  return videoOf(typed) === was.video ? null : { video: typed };
}

// "Playlist 120/313": the songs whose videos are in the playlist, of the songs.
export function playlistCount(data) {
  const songs = data.songs.filter((s) => s.title.trim());
  const listed = songs.filter((s) => data.youtube[s.id] && data.youtube[s.id].inList).length;
  return `Playlist ${listed}/${songs.length}`;
}

// What the banner says about the playlist, from /api/status, or null when it's working (or waiting for
// the next day's quota, which is how a long list goes in, or for YouTube to stop being busy).
const TUBE_WORDS = {
  signin: 'YouTube: signed out (run youtube-login)',
  noplaylist: 'YouTube: the playlist is gone (run youtube-login)',
  unreachable: "YouTube: can't reach it",
  error: 'YouTube error',
};

export function tubeLabel(status) {
  const words = TUBE_WORDS[status && status.state];
  if (!words) return null;
  return status.state === 'error' && status.error ? `${words}: ${status.error}` : words;
}

// The song an address names ("#song/12", as xrnhub's search opens one), or null for any other address
// and for a song that isn't here.
export function linkedSong(hash, songs) {
  const id = /^#song\/([0-9]{1,19})$/.exec(hash)?.[1];
  return (id && songs.find((s) => String(s.id) === id)) || null;
}
