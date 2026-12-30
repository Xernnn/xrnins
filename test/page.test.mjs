// The page's arithmetic (web/model.js): what the Dashboard and the Songs tab show.
//     node --test test
// Every song here is made up; never put real ones in this repo.
import assert from 'node:assert/strict';
import { test } from 'node:test';
import {
  coverFigure, coverLabel, dashboard, DOUBLE_MS, failLabel, holdDrop, holdList, movedHolds, NO_GENRE, playlistCount, randomPick, saveLabel, secondClick, songList, TOP_ARTISTS, tubeChange, tubeLabel,
  linkedSong, linkedVideo, REFRESH_GAP_MS, shouldRefresh, tubeMark, videoOf,
} from '../web/model.js';

const GENRES = ['VPOP', 'USUK', 'JPOP', 'MISC', 'KPOP', 'GAME', 'INST', 'VOCALOID'];
let nextId = 1;
const song = (title, artists, day, genre) => ({ id: nextId++, title, artists, day, genre, updated: 1 });
const sheet = (...songs) => ({ genres: GENRES, songs });

test('the Dashboard lists a song under each of its artists, the artist with most songs first', () => {
  const data = sheet(
    song('Paper Lanterns', 'Mai Linh', 3, 'VPOP'),
    song('Harbour Lights', 'Mai Linh, The Gulls', 5, 'VPOP'),
    song('Low Tide', 'The Gulls', 4, 'USUK'),
    song('Glass Garden', 'Aoi Sora', 6, 'JPOP'),
    song('Tin Robot', 'Bitwise', 7, 'GAME'),
  );
  const board = dashboard(data);
  assert.deepEqual(board.artists.map((a) => [a.name, a.songs.map((s) => s.title)]), [
    ['Mai Linh', ['Harbour Lights', 'Paper Lanterns']],
    ['The Gulls', ['Harbour Lights', 'Low Tide']],
    ['Aoi Sora', ['Glass Garden']],
    ['Bitwise', ['Tin Robot']],
  ]);
  assert.equal(board.songs, 5);
  assert.deepEqual(board.top, [['Mai Linh', 2], ['The Gulls', 2], ['Aoi Sora', 1], ['Bitwise', 1]]);
  assert.deepEqual(board.genres, [['VPOP', 2], ['GAME', 1], ['JPOP', 1], ['USUK', 1]]);
});

test("the Dashboard leaves out what the sheet couldn't place", () => {
  const data = sheet(
    song('Kept', 'Someone', 1, 'VPOP'),
    song('Odd genre', 'Someone', 2, 'POLKA'),
    song('   ', 'Someone', 3, 'VPOP'),
    song('No artist', ' ', 4, 'VPOP'),
    song('Too early', 'Someone', -6, 'VPOP'),
    song('Earliest kept', 'Someone', -5, 'VPOP'),
  );
  const board = dashboard(data);
  assert.deepEqual(board.artists.map((a) => a.songs.map((s) => s.title)), [['Kept', 'Earliest kept']]);
  assert.equal(board.songs, 2);
});

test('the genre filter narrows the songs, the artists and the counts beside them', () => {
  const data = sheet(
    song('One', 'Ada', 1, 'VPOP'),
    song('Two', 'Ada', 2, 'USUK'),
    song('Three', 'Ben', 3, 'USUK'),
  );
  const board = dashboard(data, { genre: 'USUK' });
  assert.deepEqual(board.artists.map((a) => [a.name, a.songs.length]), [['Ada', 1], ['Ben', 1]]);
  assert.equal(board.songs, 2);
  assert.deepEqual(board.genres, [['USUK', 2]]);
});

test("Sort Day turns each artist's songs oldest first", () => {
  const data = sheet(song('Middle', 'Ada', 5, 'VPOP'), song('Last', 'Ada', 9, 'VPOP'), song('First', 'Ada', 1, 'VPOP'));
  assert.deepEqual(dashboard(data).artists[0].songs.map((s) => s.day), [9, 5, 1]);
  assert.deepEqual(dashboard(data, { oldest: true }).artists[0].songs.map((s) => s.day), [1, 5, 9]);
});

test('the summary names the top artists only', () => {
  const data = sheet(...Array.from({ length: TOP_ARTISTS + 3 }, (_, i) => song(`Song ${i}`, `Artist ${String(i).padStart(2, '0')}`, i, 'MISC')));
  const board = dashboard(data);
  assert.equal(board.artists.length, TOP_ARTISTS + 3);
  assert.equal(board.top.length, TOP_ARTISTS);
});

test('Songs lists newest first, or in the sheet order, and keeps the ones to fix', () => {
  const a = song('Same day, added first', 'Ada', 4, 'VPOP');
  const b = song('Same day, added later', 'Ada', 4, 'VPOP');
  const c = song('Older', 'Ben', 2, 'POLKA');
  const d = song('Newest', 'Cy', 8, 'USUK');
  const data = sheet(a, b, c, d);
  assert.deepEqual(songList(data).map((s) => s.title), ['Newest', 'Same day, added later', 'Same day, added first', 'Older']);
  assert.deepEqual(songList(data, { oldest: true }).map((s) => s.title), ['Older', 'Same day, added first', 'Same day, added later', 'Newest']);
});

test('Find matches a title or an artist whatever the accents and case', () => {
  const data = sheet(
    song('Đêm Trăng', 'Lê Hà', 1, 'VPOP'),
    song('Moonlight', 'Đoàn Vy', 2, 'USUK'),
    song('Sunrise', 'Kim', 3, 'KPOP'),
  );
  assert.deepEqual(songList(data, { words: 'dem trang' }).map((s) => s.title), ['Đêm Trăng']);
  assert.deepEqual(songList(data, { words: '  DOAN ' }).map((s) => s.title), ['Moonlight']);
  assert.deepEqual(songList(data, { words: 'n', genre: 'KPOP' }).map((s) => s.title), ['Sunrise']);
  assert.equal(songList(data, { words: 'nothing like it' }).length, 0);
});

test("Find narrows the Dashboard to the songs it names, and the summary counts only those", () => {
  const data = sheet(
    song('Paper Lanterns', 'Mai Linh', 3, 'VPOP'),
    song('Harbour Lights', 'Mai Linh, The Gulls', 5, 'VPOP'),
    song('Low Tide', 'The Gulls', 4, 'USUK'),
    song('Đêm Trăng', 'Bitwise', 7, 'GAME'),
  );
  const byArtist = dashboard(data, { words: 'gulls' });
  assert.deepEqual(byArtist.artists.map((a) => [a.name, a.songs.map((s) => s.title)]), [
    ['The Gulls', ['Harbour Lights', 'Low Tide']],
    ['Mai Linh', ['Harbour Lights']],
  ]);
  assert.equal(byArtist.songs, 2);
  const byTitle = dashboard(data, { words: 'dem trang' });
  assert.deepEqual(byTitle.artists.map((a) => a.name), ['Bitwise'], 'found without its accents');
  assert.equal(dashboard(data, { words: '   ' }).songs, 4, 'nothing typed shows every song');
});

test('Find goes through the songs on hold too, by title, artist or note', () => {
  const data = { genres: GENRES, songs: [], holds: [
    { id: 1, title: 'Night Market', artists: 'Lantern Club', note: 'ask for the key' },
    { id: 2, title: 'Rain Song', artists: '', note: 'Phương said maybe' },
    { id: 3, title: 'Blue Hour', artists: 'Mai Linh', note: '' },
  ] };
  assert.deepEqual(holdList(data, { words: 'lantern' }).map((h) => h.id), [1]);
  assert.deepEqual(holdList(data, { words: 'phuong' }).map((h) => h.id), [2], 'a note, without its accents');
  assert.deepEqual(holdList(data, { words: '' }).map((h) => h.id), [1, 2, 3]);
});

test("words in nothing find the songs the server says are like them, the closest first", () => {
  const data = { ...sheet(song('One', 'Ada', 1, 'VPOP'), song('Two', 'Ada', 2, 'USUK'), song('Three', 'Cy', 3, 'VPOP'), song('Four', 'Ben', 4, 'VPOP')),
    holds: [{ id: 1, title: 'Low', artists: '', note: '', genre: '' }, { id: 2, title: 'High', artists: '', note: '', genre: 'VPOP' }] };
  const [one, two, three] = data.songs;
  const near = { [one.id]: 0.9, [two.id]: 0.7, [three.id]: 0.7 };
  const titles = (rows) => rows.map((r) => r.title);
  assert.deepEqual(titles(songList(data, { words: 'oen', near })), ['One', 'Three', 'Two']);
  assert.deepEqual(titles(songList(data, { words: 'oen', near, oldest: true })), ['One', 'Two', 'Three']);
  assert.deepEqual(titles(songList(data, { words: 'oen', near, genre: 'USUK' })), ['Two']);
  assert.deepEqual(titles(songList(data, { words: 'four', near })), ['Four'], 'words that are in a title find that one alone');
  assert.deepEqual(dashboard(data, { words: 'oen', near }).artists.map((a) => [a.name, a.songs.length]), [['Ada', 2], ['Cy', 1]]);
  assert.deepEqual(titles(holdList(data, { words: 'hihg', near: { 1: 0.6, 2: 0.8 } })), ['High', 'Low']);
  assert.deepEqual(titles(holdList(data, { words: 'hihg', near: {} })), []);
});

test('the row being fixed stays on show, in its place, whatever Find and the filter ask for', () => {
  const data = { ...sheet(song('One', 'Ada', 1, 'VPOP'), song('Two', 'Ben', 2, 'USUK'), song('Three', 'Cy', 3, 'VPOP')),
    holds: [{ id: 1, title: 'Low', artists: 'Ada', note: '', genre: '' }, { id: 2, title: 'High', artists: 'Ben', note: '', genre: 'JPOP' }] };
  const [one, two] = data.songs;
  assert.deepEqual(songList(data, { words: 'ada', keep: two.id }).map((s) => s.title), ['Two', 'One']);
  assert.deepEqual(songList(data, { genre: 'USUK', keep: one.id }).map((s) => s.title), ['Two', 'One']);
  assert.deepEqual(holdList(data, { words: 'ada', genre: 'JPOP', keep: 1 }).map((h) => h.title), ['Low']);
  assert.deepEqual(holdList(data, { genre: 'JPOP', keep: 1 }).map((h) => h.title), ['Low', 'High']);
});

test('the OnHold genre filter picks one genre, or the holds with none yet', () => {
  const data = { genres: GENRES, songs: [], holds: [
    { id: 1, title: 'Night Market', artists: '', genre: 'VPOP', note: '' },
    { id: 2, title: 'Rain Song', artists: '', genre: '', note: '' },
    { id: 3, title: 'Blue Hour', artists: '', genre: 'USUK', note: '' },
    { id: 4, title: 'Old Row', artists: '', note: '' },
  ] };
  assert.deepEqual(holdList(data, { genre: 'USUK' }).map((h) => h.id), [3]);
  assert.deepEqual(holdList(data, { genre: NO_GENRE }).map((h) => h.id), [2, 4]);
  assert.deepEqual(holdList(data, { genre: 'ALL', words: 'r' }).map((h) => h.id), [1, 2, 3, 4]);
  assert.deepEqual(holdList(data, { genre: 'VPOP', words: 'rain' }).map((h) => h.id), []);
});

test('a hold dropped in a gap lands before the row under it, or after the last', () => {
  const shown = [10, 20, 30, 40];
  assert.deepEqual(holdDrop(shown, 30, 0), { before: 10 });
  assert.deepEqual(holdDrop(shown, 10, 1), { before: 30 });
  assert.deepEqual(holdDrop(shown, 10, 3), { after: 40 });
  assert.equal(holdDrop(shown, 20, 1), null, 'its own gap: no move');
  assert.equal(holdDrop([10], 10, 0), null);
  assert.equal(holdDrop(shown, 99, 0), null);
  const holds = [10, 20, 30, 40, 50].map((id) => ({ id }));
  // A filter hid 20 and 50: dropped after 40, the last on show, 10 still goes before 50.
  assert.deepEqual(movedHolds(holds, 10, { after: 40 }).map((h) => h.id), [20, 30, 40, 10, 50]);
  assert.deepEqual(movedHolds(holds, 50, { before: 20 }).map((h) => h.id), [10, 50, 20, 30, 40]);
  assert.deepEqual(movedHolds(holds, 50, { before: 99 }).map((h) => h.id), [10, 20, 30, 40, 50], 'gone meanwhile: unchanged');
});

test('a row opens on a second click on it, not on one click', () => {
  const at = 1000;
  assert.equal(secondClick(null, 'song:1', at), false, 'a first click only picks it');
  assert.equal(secondClick({ key: 'song:1', at }, 'song:1', at + 250), true);
  assert.equal(secondClick({ key: 'song:1', at }, 'song:1', at + DOUBLE_MS + 1), false, 'too slow: two single clicks');
  assert.equal(secondClick({ key: 'song:1', at }, 'song:2', at + 100), false, 'another row');
});

test('a failed load gets a short label for what went wrong, whatever the status', () => {
  assert.equal(failLabel(undefined), 'Server unreachable', 'fetch itself failed: offline');
  assert.equal(failLabel(502), 'Server unreachable', 'the proxy found the service down');
  assert.equal(failLabel(504), 'Server unreachable');
  assert.equal(failLabel(401), 'Wrong name or password');
  assert.equal(failLabel(403), 'Not the owner');
  assert.equal(failLabel(429), 'Too many tries');
  assert.equal(failLabel(500), 'Error 500');
});

test("a change that wasn't saved says so, in the server's words when it has some", () => {
  for (const status of [0, 502, 503, 504]) assert.equal(saveLabel({ status, message: '' }), 'Not saved. Check the connection.');
  assert.equal(saveLabel({ status: 400, message: 'day: a whole number' }), 'day: a whole number');
  assert.equal(saveLabel({ status: 500, message: '' }), 'Not saved: Error 500');
});

test('a YouTube link of any kind names its video, as the server reads it', () => {
  for (const link of ['madeup00001', 'https://www.youtube.com/watch?v=madeup00001', 'https://youtu.be/madeup00001?si=x',
    'https://music.youtube.com/watch?v=madeup00001&list=PLmadeup0000001', 'youtube.com/shorts/madeup00001']) {
    assert.equal(videoOf(link), 'madeup00001', link);
  }
  for (const link of ['', 'https://www.youtube.com/watch?v=short', 'https://example.com/', 'madeup000012']) assert.equal(videoOf(link), null, link);
});

test("a song's mark says where its video is", () => {
  const found = { video: 'madeup00001', name: 'Made Up (Official Video)', channel: 'Alex Example', inList: true, searched: true };
  assert.deepEqual(tubeMark(found), { mark: '▶', state: 'in', label: 'Made Up (Official Video) · Alex Example' });
  assert.equal(tubeMark({ ...found, inList: false }).mark, '▷');
  assert.equal(tubeMark({ ...found, skip: true }).state, 'out');
  assert.deepEqual(tubeMark({ ...found, note: 'unavailable' }), { mark: '!', state: 'bad', label: 'Video unavailable' });
  assert.deepEqual(tubeMark({ ...found, note: 'failedPrecondition' }), { mark: '!', state: 'bad', label: 'Refused: failedPrecondition' });
  assert.equal(tubeMark({ video: '', searched: true }).state, 'none');
  assert.equal(tubeMark({ video: '', searched: false }), null);
  assert.equal(tubeMark(undefined), null);
});

test('saving a form asks the server only for what changed about the video', () => {
  const tube = { video: 'madeup00001', skip: false };
  assert.equal(tubeChange(tube, 'https://www.youtube.com/watch?v=madeup00001', false), null);
  assert.equal(tubeChange(tube, 'https://youtu.be/madeup00001', false), null);
  assert.deepEqual(tubeChange(tube, 'https://youtu.be/madeup00002', false), { video: 'https://youtu.be/madeup00002' });
  assert.deepEqual(tubeChange(tube, '', false), { video: '' });
  assert.deepEqual(tubeChange(tube, 'https://youtu.be/madeup00001', true), { skip: true });
  assert.equal(tubeChange({ ...tube, skip: true }, '', true), null);
  assert.deepEqual(tubeChange({ ...tube, skip: true }, '', false), { video: '' });
  assert.equal(tubeChange(undefined, '', false), null);
  assert.deepEqual(tubeChange(undefined, 'not a link', false), { video: 'not a link' }); // the server says why not
});

test('the playlist count and the banner', () => {
  const data = { songs: [song('One', 'A', 1, 'VPOP'), song('Two', 'A', 2, 'VPOP'), song(' ', 'A', 3, 'VPOP')], youtube: {} };
  data.youtube[data.songs[0].id] = { inList: true };
  data.youtube[data.songs[1].id] = { inList: false };
  assert.equal(playlistCount(data), 'Playlist 1/2');
  assert.equal(tubeLabel({ state: 'ok' }), null);
  assert.equal(tubeLabel({ state: 'quota' }), null);
  assert.equal(tubeLabel({ state: 'busy', error: '409 SERVICE_UNAVAILABLE' }), null);
  assert.equal(tubeLabel(undefined), null);
  assert.equal(tubeLabel({ state: 'signin', error: 'x' }), 'YouTube: signed out (run youtube-login)');
  assert.equal(tubeLabel({ state: 'error', error: 'HTTP 500' }), 'YouTube error: HTTP 500');
});

test('a YouTube link pasted as a title names its video, and a title of 11 letters is no link', () => {
  for (const text of ['https://youtu.be/madeup00001?si=x', 'https://music.youtube.com/watch?v=madeup00001&si=1',
    'look: youtube.com/watch?v=madeup00001', 'https://m.youtube.com/shorts/madeup00001']) {
    assert.equal(linkedVideo(text), 'madeup00001', text);
  }
  for (const text of ['https://www.youtube.com/@madeup', 'https://www.youtube.com/playlist?list=PLmadeup0000001']) assert.equal(linkedVideo(text), '', text);
  for (const text of ['Butterflies', 'madeup00001', 'https://example.com/watch?v=madeup00001', '']) assert.equal(linkedVideo(text), null, text);
});

test('the banner says when the Daily Story Bot is off, refused or behind, and nothing when it is on time', () => {
  const send = { state: 'ok', sent: 308, due: 308, last: 600, error: '' };
  assert.equal(coverLabel(undefined), null, 'no covers on this server');
  assert.equal(coverLabel({ bot: { state: 'ok' }, send }), null, 'on time');
  assert.equal(coverLabel({ bot: { state: 'starting' }, send: { ...send, state: 'starting' } }), null);
  assert.equal(coverLabel({ bot: { state: 'off' }, send: { state: 'off', sent: 300, due: 308, last: 600 } }), 'Covers bot off');
  assert.equal(coverLabel({ bot: { state: 'refused', error: '401: Unauthorized' }, send }), 'Covers bot: Telegram refused it: 401: Unauthorized');
  assert.equal(coverLabel({ bot: { state: 'ok' }, send: { ...send, state: 'refused', error: '400: Bad Request' } }), 'Cover refused: 400: Bad Request');
  assert.equal(coverLabel({ bot: { state: 'ok' }, send: { ...send, sent: 307 } }), 'Cover not sent: Day 308');
  assert.equal(coverLabel({ bot: { state: 'ok' }, send: { ...send, sent: 0 } }), null, 'a first start has sent nothing yet');
  assert.equal(coverLabel({ bot: { state: 'ok' }, send: { ...send, state: 'missing' } }), 'Cover missing: Day 308');
  assert.equal(coverLabel({ bot: { state: 'ok' }, send: { ...send, state: 'low', last: 320 } }), 'Covers end at Day 320 · 12 left');
  const badchat = { state: 'badchat', error: 'the "chat" under "covers" in bot.json is "<your chat id>", which isn\'t a chat id' };
  assert.equal(coverLabel({ bot: badchat, send }), "Covers bot off: the chat in bot.json isn't a chat id");
  const otherchat = { state: 'otherchat', error: 'a message came from chat 4242, but the "chat" under "covers" in bot.json is 100' };
  assert.equal(coverLabel({ bot: otherchat, send }), `Covers bot: ignored another chat: ${otherchat.error}`);
  // The same fault in both halves is said once.
  assert.equal(coverLabel({ bot: { state: 'nochat' }, send: { ...send, state: 'nochat' } }), 'Covers bot off: no chat in bot.json');
});

test("the covers' runway is a figure: the last cover's day and the days left to it", () => {
  assert.equal(coverFigure({ bot: { state: 'ok' }, send: { state: 'ok', sent: 308, due: 308, last: 600 } }), 'Covers to Day 600 · 292 left');
  assert.equal(coverFigure({ bot: { state: 'ok' }, send: { state: 'missing', sent: 610, due: 610, last: 600 } }), 'Covers to Day 600 · 0 left');
  assert.equal(coverFigure({ bot: { state: 'ok' }, send: { state: 'ok', sent: 308, last: null } }), null);
  assert.equal(coverFigure(undefined), null);
});

test('the page reloads when shown again, unless a row is open, a load is under way or one has just been', () => {
  const at = { hidden: false, shown: true, editing: false, loading: false, last: 0, now: 10000 };
  assert.equal(shouldRefresh(at), true);
  assert.equal(shouldRefresh({ ...at, hidden: true }), false, 'still hidden');
  assert.equal(shouldRefresh({ ...at, shown: false }), false, 'signed out, or the failure screen');
  assert.equal(shouldRefresh({ ...at, editing: true }), false, 'a row being fixed keeps what was typed');
  assert.equal(shouldRefresh({ ...at, loading: true }), false);
  assert.equal(shouldRefresh({ ...at, last: at.now - REFRESH_GAP_MS + 1 }), false, 'focus and visibility together load once');
  assert.equal(shouldRefresh({ ...at, last: -Infinity }), true);
});

test("a link names a song by its id, and one that isn't here or doesn't fit names none", () => {
  const songs = [{ ...song('Paper Lanterns', 'Mai Linh', 3, 'VPOP'), id: 7 }, { ...song('Low Tide', 'The Gulls', 4, 'USUK'), id: 71 }];
  assert.equal(linkedSong('#song/7', songs).title, 'Paper Lanterns');
  assert.equal(linkedSong('#song/71', songs).title, 'Low Tide');
  for (const hash of ['', '#', '#song/', '#song/8', '#song/07', '#song/7/delete', '#song/-7', '#song/7x', '#hold/7', '#song/undefined']) {
    assert.equal(linkedSong(hash, songs), null, hash);
  }
});

test('Random picks any hold on show, but not the one it picked last while there are others', () => {
  const holds = [{ id: 1 }, { id: 2 }, { id: 3 }];
  assert.equal(randomPick(holds, null, () => 0).id, 1);
  assert.equal(randomPick(holds, null, () => 0.999).id, 3);
  assert.equal(randomPick(holds, 1, () => 0).id, 2, 'the last pick is left out');
  assert.equal(randomPick(holds, 3, () => 0.999).id, 2);
  assert.equal(randomPick([{ id: 7 }], 7, () => 0.5).id, 7, 'the only one, again');
  assert.equal(randomPick([], null), null);
  const seen = new Set();
  for (let i = 0; i < 200; i++) seen.add(randomPick(holds).id);
  assert.deepEqual([...seen].sort(), [1, 2, 3]);
});
