// xrnins's page: the sheet's Dashboard, its Songs and its OnHold, on the home server.
// Everything a person typed goes in through textContent: the host is shared with other apps' pages.

import {
  coverFigure, coverLabel, dashboard, failLabel, holdDrop, holdList, linkedSong, linkedVideo, movedHolds, NO_GENRE, playlistCount, randomPick,
  saveLabel, secondClick, shouldRefresh, songList, tubeChange, tubeLabel, tubeMark, videoOf, watchLink,
} from './model.js';

const $ = (sel) => document.querySelector(sel);
const CLIENT = { 'X-Xrn-Client': 'xrnins' };
// A mouse and keyboard: put the cursor in a row that opens. On a phone that would pop the keyboard.
const POINTER = matchMedia('(hover: hover) and (pointer: fine)');

let data = null; // {genres, colors, nextDay, songs, holds, playlist, youtube}
const kept = { tag: null }; // the ETag [data] came with, or null once it's been changed here
let open = null; // the record being edited: "song:<id>", "hold:<id>" or "promote:<id>"
let editing = null; // its row, { key, row, was }: what its form said when it opened
let linked = null; // the id of the song a link opened, picked out until another row is clicked
let lucky = null; // the id of the hold Random picked out, until another row is clicked
let lastClick = null; // the row clicked last, { key, at }, so a second click on it opens it

class Stop extends Error {}
class ApiError extends Error {
  constructor(status, message, doc) { super(message); this.status = status; this.doc = doc; }
}

// With [known] ({ tag }), null when the answer is still the one that tag came with.
async function api(path, { method = 'GET', body, tag, auth, known } = {}) {
  const headers = { ...CLIENT };
  if (body !== undefined) headers['Content-Type'] = 'application/json';
  if (tag !== undefined) headers['If-Match'] = `"${tag}"`;
  if (auth) headers.Authorization = auth;
  if (known && known.tag) headers['If-None-Match'] = known.tag;
  let r;
  try {
    r = await fetch(path, { method, headers, credentials: 'same-origin', body: body === undefined ? undefined : JSON.stringify(body) });
  } catch {
    throw new ApiError(0, ''); // nothing answered
  }
  if (r.status === 401 && !auth) { showSignin(); throw new Stop(); }
  if (known && r.status === 304) return null;
  const text = await r.text();
  let doc = null;
  try { doc = JSON.parse(text); } catch { /* plain text */ }
  if (!r.ok) throw new ApiError(r.status, doc && doc.error ? doc.error : text, doc);
  if (known) known.tag = r.headers.get('ETag');
  return doc;
}

function el(tag, props = {}, ...children) {
  const node = document.createElement(tag);
  for (const [k, v] of Object.entries(props)) {
    if (k === 'class') node.className = v;
    else if (k === 'text') node.textContent = v;
    else if (k.startsWith('on')) node.addEventListener(k.slice(2), v);
    else if (v !== undefined && v !== null && v !== false) node.setAttribute(k, v === true ? '' : v);
  }
  for (const c of children.flat()) if (c !== null && c !== undefined && c !== false) node.append(c);
  return node;
}

// Fills a cell with its genre's colour from the sheet, or marks a genre it doesn't know.
function tint(node, genre) {
  const color = data.colors[genre];
  node.classList.add('g');
  if (color) node.style.setProperty('--genre', color);
  else node.classList.add('odd');
  return node;
}

// [all] starts the list with ALL, for a filter; [none] with a choice of no genre: [none] is its label.
function genreSelect(select, { all = false, none = null, value } = {}) {
  const first = [];
  if (all) first.push(el('option', { value: 'ALL', text: 'ALL' }));
  if (none !== null) first.push(el('option', { value: all ? NO_GENRE : '', text: none }));
  select.replaceChildren(...first, ...data.genres.map((g) => el('option', { value: g, text: g })));
  if (value && [...select.options].some((o) => o.value === value)) select.value = value;
}

// A field in a row being typed into. Its label shows only on a phone, where the columns above it
// don't line up with it; `size` is how much of a phone's width it takes ("half" or "third").
const field = (label, input, size) => el('label', { class: size }, el('span', { class: 'f-label', text: label }), input);
const emptyRow = (span, text) => el('tr', { class: 'empty' }, el('td', { colspan: span, class: 'muted', text }));

// A row in a table opens for fixing on a double click (a phone's double tap) anywhere in it except
// its own buttons; one click only picks it out, so reading along a list with the mouse or a finger
// doesn't open a form in the middle of it. Its Fix button still opens it at once.
function opens(key, then = () => edit(key)) {
  return (e) => {
    if (e.target.closest('button, a, input, select, textarea')) return;
    const at = performance.now();
    if (secondClick(lastClick, key, at)) {
      lastClick = null;
      then();
      return;
    }
    lastClick = { key, at };
    linked = null;
    lucky = null;
    for (const row of document.querySelectorAll('tr.picked')) row.classList.remove('picked');
    e.currentTarget.classList.add('picked');
  };
}

// A double click would also select the word under it: the row opens instead. A drag still selects.
const keepWords = (e) => { if (e.detail > 1) e.preventDefault(); };

// The open row is made once and drawn again as it is, so what's typed in it stays while Find, a filter
// or another save redraws the list around it.
const said = (row) => JSON.stringify([...new FormData(row.querySelector('form'))]);
function editor(key, make) {
  if (editing?.key !== key) {
    const row = make();
    editing = { key, row, was: said(row) };
  }
  return editing.row;
}
const unsaved = () => Boolean(editing) && said(editing.row) !== editing.was;

// The id of the record open in [table] ('songs' or 'holds'), or null.
function openIn(table) {
  const [kind, id] = (open || '').split(':');
  return kind && (kind === 'song') === (table === 'songs') ? Number(id) : null;
}

function drop() {
  open = null;
  editing = null;
}

// Before the open row makes way: one with changes is asked about, and shown if it stays.
function letGo() {
  if (unsaved() && !confirm('Discard your changes?')) {
    showTab(openIn('songs') === null ? 'holds' : 'songs');
    showEditor();
    return false;
  }
  drop();
  return true;
}

// Opens one row for fixing, and so closes any other, in either table.
function edit(key) {
  if (open !== key && !letGo()) return;
  open = key;
  renderSongs();
  renderHolds();
  showEditor();
}

function showEditor() {
  const row = document.querySelector('tr.editing');
  if (!row) return;
  row.scrollIntoView({ block: 'nearest' });
  if (POINTER.matches) row.querySelector('input:not([type=hidden]), select, textarea')?.focus({ preventScroll: true });
}

function closeEditor() {
  drop();
  renderSongs();
  renderHolds();
  followLink();
}

// #song/<id>, which xrnhub's search opens: that song picked out in Songs, not opened for fixing. A
// row being fixed is left alone, and the link followed once it's closed. The address goes back to the
// page's own after, so the same link works again and a reload doesn't jump.
function followLink() {
  if (!data || open || $('#app').hidden || !location.hash.startsWith('#song/')) return;
  const song = linkedSong(location.hash, data.songs);
  history.replaceState(history.state, '', location.pathname + location.search);
  linked = song ? song.id : null;
  if (song) showSong(song.id);
  renderSongs();
  document.querySelector('#songs tr.picked')?.scrollIntoView({ block: 'center' });
}
// The songs are read again first: it may be one added elsewhere since.
window.addEventListener('hashchange', () => { if (!open) load({ quiet: true }); });

// Escape puts a row being fixed back as it was, wherever the focus is.
document.addEventListener('keydown', (e) => {
  if (e.key !== 'Escape' || !open || e.defaultPrevented) return;
  e.preventDefault();
  if (letGo()) closeEditor();
});
// The page left, or its window shut: asked about as the browser, or the hub's window, asks. So is
// text in a row that adds; a genre or an empty row isn't.
const adding = () => [...document.querySelectorAll('#add-song input, #add-hold input')].some((input) => input.value.trim());
window.addEventListener('beforeunload', (e) => { if (unsaved() || adding()) e.preventDefault(); });

// ---- signing in --------------------------------------------------------------------------------

function showSignin(label) {
  $('#app').hidden = true;
  $('#failed').hidden = true;
  $('#signin').hidden = false;
  $('#signin-error').textContent = label || '';
  $('#signin-error').hidden = !label;
  $('#signin [name=user]').focus();
}

// A load that failed, for any reason but a missing sign-in: both sections started hidden, so the
// page used to stay blank behind an alert, with no way back but reloading it.
function showFailure(err) {
  if (err.status === 403) { showSignin(failLabel(403)); return; }
  $('#app').hidden = true;
  $('#signin').hidden = true;
  $('#failed-label').textContent = failLabel(err.status);
  $('#failed').hidden = false;
}

$('#retry').addEventListener('click', () => load());

// Shown again (the tab, or the hub window it lives in, gets focus): the songs added elsewhere since.
function refresh() {
  if (shouldRefresh({ hidden: document.hidden, shown: !$('#app').hidden, editing: open !== null, loading, last: loadedAt, now: performance.now() })) {
    load({ quiet: true });
  }
}
document.addEventListener('visibilitychange', refresh);
window.addEventListener('focus', refresh);

$('#signin').addEventListener('submit', async (e) => {
  e.preventDefault();
  const form = e.currentTarget;
  const bytes = new TextEncoder().encode(`${form.user.value}:${form.password.value}`);
  const auth = 'Basic ' + btoa(String.fromCharCode(...bytes));
  const error = $('#signin-error');
  error.hidden = true;
  try {
    await api('session', { method: 'POST', auth });
    form.password.value = '';
    await load();
  } catch (err) {
    error.textContent = failLabel(err.status);
    error.hidden = false;
  }
});

$('#signout').addEventListener('click', async () => {
  await api('session', { method: 'DELETE' }).catch(() => {});
  showSignin();
});

// ---- loading -----------------------------------------------------------------------------------

let loading = false;
let loadedAt = -Infinity;

// [quiet]: a reload on its own (the page shown again), which leaves the songs on show if the server
// can't be reached for a moment; a missing sign-in still asks for one. When nothing has changed since
// the last load the songs aren't sent again, and a quiet one leaves the page as it is.
async function load({ quiet = false } = {}) {
  loading = true;
  let fresh = null;
  try {
    fresh = await api('api/data', { known: kept });
    if (fresh) {
      data = fresh;
      nearAsked = null;
    }
  } catch (err) {
    if (!(err instanceof Stop) && !quiet) showFailure(err);
    return;
  } finally {
    loading = false;
    loadedAt = performance.now();
  }
  if (open && !(openIn('songs') === null ? data.holds : data.songs).some((it) => it.id === Number(open.split(':')[1]))) drop(); // gone
  $('#signin').hidden = true;
  $('#failed').hidden = true;
  $('#app').hidden = false;
  if (!$('#artist-genre').options.length) {
    genreSelect($('#artist-genre'), { all: true });
    genreSelect($('#song-genre'), { all: true });
    genreSelect($('#add-song [name=genre]'), { none: 'Genre' });
    genreSelect($('#hold-genre'), { all: true, none: 'No genre' });
    genreSelect($('#add-hold [name=genre]'), { none: 'Genre' });
  }
  const day = $('#add-song [name=day]');
  day.placeholder = String(data.nextDay);
  const valid = data.songs.filter((s) => data.genres.includes(s.genre)).length;
  $('#counts').textContent = `${valid} songs · ${data.holds.length} on hold`;
  const playlist = $('#playlist');
  playlist.hidden = !data.playlist;
  $('table.songs').classList.toggle('has-yt', Boolean(data.playlist));
  if (data.playlist) {
    playlist.href = `https://www.youtube.com/playlist?list=${encodeURIComponent(data.playlist)}`;
    playlist.textContent = playlistCount(data);
  }
  if (fresh || !quiet) render();
  followLink();
  api('api/status').then(showStatus).catch(() => {});
}

function showStatus(status) {
  const banner = $('#status');
  const words = [coverLabel(status.covers), tubeLabel(status.youtube)].filter(Boolean).join(' · ');
  banner.hidden = !words;
  if (words) banner.textContent = words;
  const figure = coverFigure(status.covers);
  $('#covers').hidden = !figure;
  $('#covers').textContent = figure || '';
}

function render() {
  renderArtists();
  renderSongs();
  renderHolds();
  renderAdded();
  if (findWords('songs').near) lookNear(); // the songs may have changed
}

// ---- the song just added ----------------------------------------------------------------------------

// Named over the tabs for half a minute, with Undo and, while the same song is still on hold, Take off
// hold. [held] are the ids of those holds; [gone] the holds that left the list with the song, each
// { hold, before }: itself and the id of the one it stood before, for Undo to put back.
let added = null; // { id, held, gone }
let addedTimer = 0;
function showAdded(what) {
  added = what;
  clearTimeout(addedTimer);
  if (added) addedTimer = setTimeout(() => showAdded(null), 30_000);
  renderAdded();
}

function renderAdded() {
  const bar = $('#added');
  const song = added && data.songs.find((s) => s.id === added.id);
  bar.hidden = !song;
  if (!song) return;
  const held = data.holds.filter((h) => added.held.includes(h.id));
  bar.replaceChildren(
    el('span', { text: `Added: Day ${song.day} · ${song.title} · ${song.artists}` }),
    el('button', { type: 'button', class: 'quiet small', text: 'Undo', onclick: () => once(bar, undoAdded) }),
    ...(held.length ? [
      el('span', { text: `On hold: ${[held[0].title, held[0].artists].filter(Boolean).join(' · ')}` }),
      el('button', { type: 'button', class: 'quiet small', text: 'Take off hold', onclick: () => once(bar, takeOffHold) }),
    ] : []));
}

const leaving = (id) => {
  const at = data.holds.findIndex((h) => h.id === id);
  return { hold: data.holds[at], before: data.holds[at + 1]?.id };
};

async function takeOffHold() {
  const mine = added;
  for (const id of mine.held) {
    const left = leaving(id);
    if (!left.hold) continue;
    if (!(await send(`api/holds/${id}`, { method: 'DELETE', tag: left.hold.updated }, { table: 'holds', id }))) return;
    mine.gone.push(left);
  }
  if (added === mine) showAdded(mine);
}

// The holds are put back first, so a connection lost halfway leaves the song in both lists, not in
// neither. One that's back isn't put back again when Undo is pressed again.
async function undoAdded() {
  const { id, gone } = added;
  while (gone.length) {
    const { hold, before } = gone.at(-1);
    let back;
    try {
      back = await api('api/holds', { method: 'POST', body: { title: hold.title, artists: hold.artists, genre: hold.genre, note: hold.note } });
    } catch (err) {
      if (!(err instanceof Stop)) alert(saveLabel(err));
      return;
    }
    gone.pop();
    for (const other of gone) if (other.before === hold.id) other.before = back.id;
    // Not back in its place, it's at the end of the list, where a new one goes.
    if (before) await api(`api/holds/${back.id}/move`, { method: 'POST', body: { before } }).catch(() => {});
  }
  const song = data.songs.find((s) => s.id === id);
  if (song) await send(`api/songs/${id}`, { method: 'DELETE', tag: song.updated }, { table: 'songs', id });
}

// ---- the Dashboard --------------------------------------------------------------------------------

function renderArtists() {
  stale.delete('artists');
  const genre = $('#artist-genre').value || 'ALL';
  const board = dashboard(data, { genre, oldest: $('#artist-sort').value === 'old', ...findWords('songs') });
  if (!board.songs) lookNear();

  // Each artist is a row group, as in the sheet: their name and count, then their songs, each title
  // filled with its genre's colour. A song double-clicked opens in Songs to be fixed.
  const table = $('#artists');
  for (const body of [...table.tBodies]) body.remove();
  if (!board.artists.length) table.append(el('tbody', {}, emptyRow(3, 'No songs')));
  for (const artist of board.artists) {
    table.append(el('tbody', { class: 'group' },
      el('tr', { class: 'artist' }, el('th', { colspan: 3, scope: 'rowgroup', text: `${artist.name} (${artist.songs.length})` })),
      artist.songs.map((s) => el('tr', { class: 'rec', onclick: opens(`board:${s.id}`, () => openSong(s.id)), onmousedown: keepWords },
        el('td', { class: 'indent' }),
        tint(el('td', { text: s.title }), s.genre),
        el('td', { class: 'day', text: `Day ${s.day}` }))),
      el('tr', { class: 'gap', 'aria-hidden': 'true' }, el('td', { colspan: 3 }))));
  }

  $('#summary').replaceChildren(
    mini(['Summary'], [['Songs shown', board.songs], ['Artists shown', board.artists.length], ['Genre', genre]], 'kv'),
    mini(['Artist', 'Total Songs'], board.top),
    mini(['Genre', 'Song Count'], board.genres, 'legend'));
}

function mini(head, rows, kind = '') {
  return el('table', { class: `mini ${kind}` },
    el('thead', {}, el('tr', {}, head.length === 1
      ? el('th', { colspan: 2, scope: 'col', text: head[0] })
      : head.map((h) => el('th', { scope: 'col', text: h })))),
    el('tbody', {}, rows.map(([k, v]) => {
      const name = el('th', { scope: 'row', text: k });
      return el('tr', {}, kind === 'legend' ? tint(name, k) : name, el('td', { text: String(v) }));
    })));
}

// The Songs tab, with Find and the genre cleared if they leave the song out.
function showSong(id) {
  const shown = songList(data, songFilters()).some((s) => s.id === id);
  if (!shown) {
    $('#find').value = '';
    $('#song-genre').value = 'ALL';
    render();
  }
  showTab('songs');
}

function openSong(id) {
  if (openIn('songs') !== id && !letGo()) return;
  showSong(id);
  edit(`song:${id}`);
  document.querySelector('#songs tr.editing')?.scrollIntoView({ block: 'center' });
}

$('#artist-genre').addEventListener('change', renderArtists);
$('#artist-sort').addEventListener('change', renderArtists);

// ---- Songs ----------------------------------------------------------------------------------------

function songFilters() {
  return { ...findWords('songs'), genre: $('#song-genre').value || 'ALL', oldest: $('#song-sort').value === 'old' };
}

function renderSongs() {
  stale.delete('songs');
  const keep = openIn('songs');
  const rows = songList(data, { ...songFilters(), keep });
  if (rows.every((s) => s.id === keep)) lookNear();
  $('#song-count').textContent = rows.length === data.songs.length ? `${rows.length} songs` : `${rows.length} of ${data.songs.length} songs`;
  $('#songs').replaceChildren(...(rows.length
    ? rows.map((s) => (open === `song:${s.id}` ? editor(open, () => songForm(s)) : songRow(s)))
    : [emptyRow(5, 'No songs')]));
}

function songRow(s) {
  const key = `song:${s.id}`;
  return el('tr', { class: linked === s.id ? 'rec picked' : 'rec', onclick: opens(key), onmousedown: keepWords },
    el('td', { text: s.title }),
    el('td', { text: s.artists }),
    el('td', { class: 'num', text: String(s.day) }),
    tint(el('td', { class: 'genre', text: s.genre || '?' }), s.genre),
    el('td', { class: 'act' }, data.playlist ? tubeLink(s) : null,
      el('button', { type: 'button', class: 'link', text: 'Fix', 'aria-label': `Fix "${s.title}"`, onclick: () => edit(key) })));
}

// The song's mark for its video: a link to it once there is one.
function tubeLink(s) {
  const tube = data.youtube[s.id];
  const mark = tubeMark(tube);
  if (!mark) return el('span', { class: 'yt' });
  const props = { class: `yt ${mark.state}`, title: mark.label, 'aria-label': `${s.title}: ${mark.label}`, text: mark.mark };
  if (!tube.video || tube.skip) return el('span', props);
  return el('a', { ...props, href: watchLink(tube.video), target: '_blank', rel: 'noopener noreferrer', onclick: (e) => e.stopPropagation() });
}

// The form's YouTube row: the video's link (a pasted one replaces it, an emptied one searches again)
// and whether the song is left out of the playlist.
function tubeRow(s) {
  const tube = data.youtube[s.id];
  const mark = tubeMark(tube);
  return el('div', { class: 'tube' },
    field('YouTube', el('input', { name: 'video', type: 'url', value: tube && tube.video ? watchLink(tube.video) : '', placeholder: 'Link', maxlength: 500 })),
    el('label', { class: 'check' }, el('input', { name: 'skip', type: 'checkbox', checked: Boolean(tube && tube.skip) }), el('span', { text: 'Not in playlist' })),
    tube && tube.video && !tube.skip
      ? el('a', { class: `yt ${mark.state}`, href: watchLink(tube.video), target: '_blank', rel: 'noopener noreferrer', text: `${mark.mark} ${mark.label}` })
      : null);
}

// Saves the form's YouTube row, if it changed; false when that failed and the form should stay open.
async function saveVideo(s, f) {
  const body = tubeChange(data.youtube[s.id], f.video.value, f.skip.checked);
  if (!body) return true;
  try {
    await api(`api/youtube/${s.id}`, { method: 'POST', body });
    return true;
  } catch (err) {
    if (!(err instanceof Stop)) alert(saveLabel(err));
    return false;
  }
}

function songForm(s) {
  const genre = el('select', { name: 'genre', required: true });
  genreSelect(genre, { value: s.genre });
  if (!data.genres.includes(s.genre)) genre.value = '';
  const form = el('form', { class: 'rowform', 'aria-label': `Fix "${s.title}"` },
    field('Title', el('input', { name: 'title', value: s.title, required: true, maxlength: 200 })),
    field('Artist(s)', el('input', { name: 'artists', value: s.artists, required: true, maxlength: 300 })),
    field('Day No', el('input', { name: 'day', type: 'number', step: 1, value: s.day, required: true, inputmode: 'numeric' }), 'half'),
    field('Genre', genre, 'half'),
    data.playlist ? tubeRow(s) : null,
    el('div', { class: 'actions' },
      el('button', { class: 'primary small', text: 'Save' }),
      el('button', { type: 'button', class: 'quiet small', text: 'Cancel', onclick: () => closeEditor() }),
      data.genres.includes(s.genre) ? null : el('span', { class: 'error', text: `Unknown genre "${s.genre}"` }),
      el('span', { class: 'spacer' }),
      el('button', { type: 'button', class: 'danger small', text: 'Delete', onclick: () => remove('songs', s, `Delete "${s.title}"?`) })));
  form.addEventListener('submit', async (e) => {
    e.preventDefault();
    const f = e.currentTarget;
    if (data.playlist && !(await saveVideo(s, f))) return;
    change('songs', s, { title: f.title.value, artists: f.artists.value, day: Number(f.day.value), genre: f.genre.value });
  });
  return el('tr', { class: 'editing' }, el('td', { colspan: 5 }, form));
}

// Find, at the top right, narrows every tab at once, so switching tab keeps what was asked for. Only
// the tab on show is rebuilt as it's typed into, once typing pauses; the others catch up when shown.
// Rebuilding all three on every key took about 60 ms a key with 2,000 songs on a slow phone.
const stale = new Set();
const RENDER = { artists: () => renderArtists(), songs: () => renderSongs(), holds: () => renderHolds() };
let findTimer = 0;
$('#find').addEventListener('input', () => {
  clearTimeout(findTimer);
  findTimer = setTimeout(redraw, 100);
});
function redraw() {
  if (!data) return;
  const shown = document.querySelector('[role=tab][aria-selected=true]')?.dataset.tab || 'artists';
  for (const name of Object.keys(RENDER)) if (name !== shown) stale.add(name);
  RENDER[shown]();
}

// Words found in nothing on the tab shown are looked up on the server, which knows a slip from another
// song, "day 26" and a genre's name; asked once for the same words and songs.
let near = null; // { words, songs, holds }, the last two { id: how like }
let nearAsked = null; // the words asked about since the songs were last read
function findWords(table) {
  const words = $('#find').value.trim();
  return { words, near: near && near.words === words ? near[table] : null };
}
async function lookNear() {
  const { words } = findWords('songs');
  if (!words || nearAsked === words) return;
  nearAsked = words;
  // Out of reach, or a server from before: nothing's found, as without it.
  const found = await api(`api/search?find=${encodeURIComponent(words)}`).catch(() => null);
  if (!found || nearAsked !== words) return;
  near = { words, songs: found.songs, holds: found.holds };
  redraw();
}
// / or Ctrl+F goes to it, as in a sheet, unless something else is being typed into.
document.addEventListener('keydown', (e) => {
  if ($('#app').hidden) return;
  const typing = e.target.closest?.('input, select, textarea, [contenteditable]');
  const slash = e.key === '/' && !typing && !e.ctrlKey && !e.metaKey && !e.altKey;
  const find = (e.ctrlKey || e.metaKey) && !e.altKey && e.key.toLowerCase() === 'f';
  if (!slash && !find) return;
  e.preventDefault();
  $('#find').focus();
  $('#find').select();
});
$('#song-genre').addEventListener('change', renderSongs);
$('#song-sort').addEventListener('change', () => {
  try { localStorage.setItem('xrnins.songSort', $('#song-sort').value); } catch { /* private window */ }
  renderSongs();
});
try { const sort = localStorage.getItem('xrnins.songSort'); if (sort === 'old' || sort === 'new') $('#song-sort').value = sort; } catch { /* private window */ }

// A YouTube or YouTube Music link pasted as a new song's title: its title and artists are read from
// the video, which is the song's from the start (▶ beside Add). Emptying the title lets the video go.
let addVideo = null; // { video, name } of the song being added
function setAddVideo(video) {
  addVideo = video;
  const mark = $('#add-video');
  mark.hidden = !video;
  if (!video) return;
  mark.href = watchLink(video.video);
  mark.title = video.name || video.video;
  mark.setAttribute('aria-label', `YouTube: ${mark.title}`);
}

$('#add-song [name=title]').addEventListener('input', async (e) => {
  const input = e.currentTarget;
  const f = input.form;
  const typed = input.value;
  const video = linkedVideo(typed);
  input.setCustomValidity('');
  if (video === null) {
    if (!typed.trim()) setAddVideo(null);
    return;
  }
  if (!video) {
    input.setCustomValidity('No video');
    input.reportValidity();
    return;
  }
  input.setCustomValidity('Reading the link'); // Add waits for it: the link itself is no title
  let read = null;
  let gone = false;
  try {
    read = await api(`api/video?link=${encodeURIComponent(typed.trim())}`);
  } catch (err) {
    gone = err.status === 400 || err.status === 404;
  }
  if (input.value !== typed) return; // typed on while YouTube was asked
  input.setCustomValidity(gone ? 'Video unavailable' : '');
  if (gone) {
    input.reportValidity();
    return;
  }
  // Not read (YouTube out of reach): the video stays, and the title is typed.
  input.value = read ? read.title : '';
  if (read && read.artists) f.artists.value = read.artists;
  setAddVideo(read || { video });
  (input.value && f.artists.value ? f.genre : input).focus();
});

// The server is asked to [check] for a song this one looks like, unless it's to be added all the same.
async function addSong(check) {
  const f = $('#add-song');
  const body = { title: f.title.value, artists: f.artists.value, genre: f.genre.value, check };
  if (f.day.value !== '') body.day = Number(f.day.value);
  if (addVideo) body.video = addVideo.video;
  const ask = (like) => question(f, like, 'Add anyway', () => once(f, () => addSong(false)), clearAdd);
  const song = await send('api/songs', { method: 'POST', body }, { ask });
  if (!song) return;
  clearAdd();
  showAdded({ id: song.id, held: song.held || [], gone: [] });
  // On a phone the keyboard would come back over the song just added; there it goes away.
  if (POINTER.matches) f.title.focus();
  else document.activeElement?.blur();
}

function clearAdd() {
  emptied($('#add-song'));
  setAddVideo(null);
}

$('#add-song').addEventListener('submit', (e) => {
  e.preventDefault();
  once(e.currentTarget, () => addSong(true));
});

// ---- OnHold ---------------------------------------------------------------------------------------

function holdFilters() {
  return { ...findWords('holds'), genre: $('#hold-genre').value || 'ALL' };
}

function renderHolds() {
  stale.delete('holds');
  const n = data.holds.length;
  const keep = openIn('holds');
  const rows = holdList(data, { ...holdFilters(), keep });
  if (rows.every((h) => h.id === keep)) lookNear();
  const total = n === 1 ? '1 song on hold' : `${n} songs on hold`;
  $('#hold-count').textContent = rows.length === n ? total : `${rows.length} of ${total}`;
  $('#hold-random').disabled = !rows.length;
  $('#holds').replaceChildren(...(rows.length ? rows.map((h) => {
    if (open === `hold:${h.id}`) return editor(open, () => holdForm(h));
    if (open === `promote:${h.id}`) return editor(open, () => promoteForm(h));
    return holdRow(h);
  }) : [emptyRow(6, 'Nothing on hold')]));
}

$('#hold-genre').addEventListener('change', renderHolds);

// Random: one of the holds on show (the genre filter and Find count), picked out and scrolled to.
// Pressed again, it picks another.
$('#hold-random').addEventListener('click', () => {
  const pick = randomPick(holdList(data, holdFilters()), lucky);
  if (!pick) return;
  lucky = pick.id;
  renderHolds();
  document.querySelector(`#holds tr[data-hold="${pick.id}"]`)?.scrollIntoView({ block: 'center', behavior: 'smooth' });
});

// A hold's genre, filled with its colour; none yet leaves the cell empty, which isn't wrong here.
function holdGenre(h, props) {
  const cell = el('td', { ...props, text: h.genre || '' });
  return h.genre ? tint(cell, h.genre) : cell;
}

function holdRow(h) {
  const key = `hold:${h.id}`;
  return el('tr', { class: lucky === h.id ? 'rec picked' : 'rec', 'data-hold': h.id, onclick: opens(key), onmousedown: keepWords },
    el('td', { class: 'grip' },
      el('button', { type: 'button', class: 'grip', text: '⠿', title: 'Drag', 'aria-label': `Move "${h.title}"`,
        onpointerdown: (e) => startDrag(e, h.id), onkeydown: (e) => stepHold(e, h.id) })),
    // On a phone the Genre and Note columns fold away, and both sit under the title.
    el('td', {}, h.title,
      h.genre ? tint(el('span', { class: 'genre-under', text: h.genre }), h.genre) : null,
      h.note ? el('span', { class: 'note-under', text: h.note }) : null),
    el('td', { text: h.artists }),
    holdGenre(h, { class: 'genre' }),
    el('td', { class: 'note', text: h.note }),
    el('td', { class: 'act' },
      el('button', { type: 'button', class: 'primary small', 'aria-label': `Add "${h.title}" as a song`, onclick: () => edit(`promote:${h.id}`) },
        el('span', { class: 'long', text: 'Add as a song' }), el('span', { class: 'short', text: 'Add' })),
      el('button', { type: 'button', class: 'quiet small fix', text: 'Fix', 'aria-label': `Fix "${h.title}"`, onclick: () => edit(key) }),
      el('button', { type: 'button', class: 'danger small', text: 'Delete', 'aria-label': `Delete "${h.title}"`, onclick: () => remove('holds', h, `Take "${h.title}" off hold?`) })));
}

// Fix: the hold itself, its cells typed into where they are.
function holdForm(h) {
  const genre = el('select', { name: 'genre' });
  genreSelect(genre, { none: '—', value: h.genre });
  const form = el('form', { class: 'rowform', 'aria-label': `Fix "${h.title}"` },
    el('span', { class: 'lead', 'aria-hidden': 'true' }),
    field('Title', el('input', { name: 'title', value: h.title, required: true, maxlength: 200 })),
    field('Artist(s)', el('input', { name: 'artists', value: h.artists, maxlength: 300 }), 'half'),
    field('Genre', genre, 'half'),
    // A textarea, so a note's line breaks come back as they went in.
    field('Note', el('textarea', { name: 'note', maxlength: 1000, rows: 1, text: h.note })),
    el('span', { class: 'go' },
      el('button', { class: 'primary small', text: 'Save' }),
      el('button', { type: 'button', class: 'quiet small', text: 'Cancel', onclick: () => closeEditor() })));
  form.addEventListener('submit', (e) => {
    e.preventDefault();
    const f = e.currentTarget;
    change('holds', h, { title: f.title.value, artists: f.artists.value, genre: f.genre.value, note: f.note.value });
  });
  return el('tr', { class: 'editing' }, el('td', { colspan: 6 }, form));
}

// Add as a song: what the song will be, not the hold. It takes the song's day and, with a playlist, its
// video; it wears the genre's colour as it's picked, and its button says the day it goes in as.
function promoteForm(h) {
  const genre = el('select', { name: 'genre', required: true });
  genreSelect(genre, { none: 'Genre', value: h.genre });
  const day = el('input', { name: 'day', type: 'number', step: 1, placeholder: String(data.nextDay), inputmode: 'numeric' });
  const go = el('button', { class: 'primary small' });
  const sheet = el('div', { class: 'song-to-be' });
  const show = () => {
    go.textContent = `Add as Day ${day.value.trim() || data.nextDay}`;
    sheet.classList.remove('g', 'odd');
    sheet.style.removeProperty('--genre');
    if (genre.value) tint(sheet, genre.value);
  };
  day.addEventListener('input', show);
  genre.addEventListener('change', show);
  const video = data.playlist
    ? field('YouTube', el('input', { name: 'video', type: 'url', placeholder: 'Link', maxlength: 500 }))
    : null;
  sheet.append(
    el('strong', { class: 'to-be-title', text: h.title }),
    h.note ? el('span', { class: 'to-be-note', text: h.note }) : null);
  const form = el('form', { class: 'promote', 'aria-label': `Add "${h.title}" as a song` },
    sheet,
    el('div', { class: 'to-be-fields' },
      field('Artist(s)', el('input', { name: 'artists', value: h.artists, required: true, maxlength: 300 })),
      field('Genre', genre),
      field('Day No', day),
      video),
    el('div', { class: 'actions' },
      go,
      el('button', { type: 'button', class: 'quiet small', text: 'Cancel', onclick: () => closeEditor() })),
    el('p', { class: 'asked', role: 'alert' }));
  show();
  form.addEventListener('submit', (e) => {
    e.preventDefault();
    const f = e.currentTarget;
    const body = { title: h.title, artists: f.artists.value, genre: f.genre.value, fromHold: h.id };
    if (f.day.value !== '') body.day = Number(f.day.value);
    if (f.video && f.video.value.trim()) {
      if (!videoOf(f.video.value)) {
        f.video.setCustomValidity('No video');
        f.video.reportValidity();
        f.video.addEventListener('input', () => f.video.setCustomValidity(''), { once: true });
        return;
      }
      body.video = f.video.value.trim();
    }
    const add = (check) => once(f, async () => {
      const left = leaving(h.id);
      const ask = (like) => question(f, like, 'Add anyway', () => add(false));
      const song = await send('api/songs', { method: 'POST', body: { ...body, check } }, { table: 'holds', id: h.id, ask });
      if (song) showAdded({ id: song.id, held: song.held || [], gone: [left] });
    });
    add(true);
  });
  return el('tr', { class: 'editing promoting' }, el('td', { colspan: 6 }, form));
}

// ---- moving a hold: drag its grip (mouse, pen or finger), or its arrow keys --------------------------------

let drag = null; // { id, row, rows, startY, y, at, scroller, frame }

// Not while a row is open: redrawing the list would throw away what's typed in it.
function startDrag(e, id) {
  if (e.button !== 0 || drag || open) return;
  e.preventDefault();
  const handle = e.currentTarget;
  const row = handle.closest('tr');
  const rows = [...document.querySelectorAll('#holds tr[data-hold]')];
  drag = { id, row, rows, startY: e.clientY, y: e.clientY, at: null, scroller: row.closest('.scroll'), startScroll: 0, frame: 0 };
  drag.startScroll = drag.scroller.scrollTop;
  handle.setPointerCapture(e.pointerId);
  row.classList.add('dragging');
  document.body.classList.add('dragging-hold');
  const move = (ev) => { drag.y = ev.clientY; follow(); };
  const end = (ev) => {
    handle.removeEventListener('pointermove', move);
    handle.removeEventListener('pointerup', end);
    handle.removeEventListener('pointercancel', end);
    finishDrag(ev.type === 'pointerup');
  };
  handle.addEventListener('pointermove', move);
  handle.addEventListener('pointerup', end);
  handle.addEventListener('pointercancel', end);
  edgeScroll();
}

// The dragged row follows the pointer; a line shows the gap it would drop into.
function follow() {
  const { row, rows, scroller } = drag;
  row.style.transform = `translateY(${drag.y - drag.startY + scroller.scrollTop - drag.startScroll}px)`;
  const others = rows.filter((r) => r !== row);
  let at = others.findIndex((r) => { const b = r.getBoundingClientRect(); return drag.y < b.top + b.height / 2; });
  if (at < 0) at = others.length;
  drag.at = at;
  for (const r of others) r.classList.remove('drop-above', 'drop-below');
  if (at < others.length) others[at].classList.add('drop-above');
  else if (others.length) others[others.length - 1].classList.add('drop-below');
}

// Held near the top or bottom of the list, it scrolls on.
function edgeScroll() {
  if (!drag) return;
  const box = drag.scroller.getBoundingClientRect();
  const edge = 48;
  const by = drag.y < box.top + edge ? -8 : drag.y > box.bottom - edge ? 8 : 0;
  if (by) { drag.scroller.scrollTop += by; follow(); }
  drag.frame = requestAnimationFrame(edgeScroll);
}

function finishDrag(dropped) {
  const { id, row, rows, at, frame } = drag;
  cancelAnimationFrame(frame);
  drag = null;
  row.classList.remove('dragging');
  row.style.removeProperty('transform');
  document.body.classList.remove('dragging-hold');
  for (const r of rows) r.classList.remove('drop-above', 'drop-below');
  if (!dropped || at === null) return;
  const shown = rows.map((r) => Number(r.dataset.hold));
  moveHold(id, holdDrop(shown, id, at));
}

// Up and down arrows on a grip move its hold one place among those on show.
function stepHold(e, id) {
  if ((e.key !== 'ArrowUp' && e.key !== 'ArrowDown') || e.altKey || e.ctrlKey || e.metaKey || e.shiftKey || open) return;
  e.preventDefault();
  const shown = holdList(data, holdFilters()).map((h) => h.id);
  const from = shown.indexOf(id);
  const at = e.key === 'ArrowUp' ? from - 1 : from + 1;
  if (at < 0 || at >= shown.length) return;
  moveHold(id, holdDrop(shown, id, at), true);
}

// Shown moved at once; the server's order comes back and is kept, unless another move has been made
// since. If one didn't get through, the order goes back to what the server last had, and the list is
// read again.
let moves = 0;
let settled = null; // that order, while a move is on its way
async function moveHold(id, where, refocus = false) {
  if (!where) return;
  const mine = ++moves;
  settled ??= data.holds;
  data.holds = movedHolds(data.holds, id, where);
  kept.tag = null; // if the server refuses it, the order it has is what's needed
  renderHolds();
  if (refocus) document.querySelector(`#holds tr[data-hold="${id}"] button.grip`)?.focus();
  try {
    const doc = await api(`api/holds/${id}/move`, { method: 'POST', body: where });
    settled = mine === moves ? null : doc.holds;
    if (!drag && mine === moves) {
      data.holds = doc.holds;
      if (!open) renderHolds();
      if (refocus) document.querySelector(`#holds tr[data-hold="${id}"] button.grip`)?.focus();
    }
  } catch (err) {
    if (err instanceof Stop) return;
    if (mine === moves) {
      data.holds = settled ?? data.holds;
      settled = null;
      if (!drag) renderHolds();
    }
    if (err.status !== 404) alert(saveLabel(err));
    await load({ quiet: true });
  }
}

async function addHold(check) {
  const f = $('#add-hold');
  const body = { title: f.title.value, artists: f.artists.value, genre: f.genre.value, note: f.note.value, check };
  const ask = (like) => question(f, like, 'Hold anyway', () => once(f, () => addHold(false)), () => emptied(f));
  if (await send('api/holds', { method: 'POST', body }, { ask })) emptied(f);
}

$('#add-hold').addEventListener('submit', (e) => {
  e.preventDefault();
  once(e.currentTarget, () => addHold(true));
});

// On a phone the rows to add to fold into one button, to leave the screen to the list.
for (const opener of document.querySelectorAll('.opener')) {
  opener.addEventListener('click', () => {
    const row = opener.closest('tbody');
    const show = !row.classList.contains('open');
    row.classList.toggle('open', show);
    opener.setAttribute('aria-expanded', String(show));
    if (show) row.querySelector('input').focus();
  });
}

// ---- writing ----------------------------------------------------------------------------------------

// What's typed in [form] looks like a song already there, or a hold ([like], the server's answer): a line
// in it names that one, with [label] to go on all the same ([go]) and, where the form has none of its
// own, Cancel ([cancel]). Changing anything in the form takes the question back.
function question(form, like, label, go, cancel = null) {
  const line = form.querySelector('.asked');
  const song = 'day' in like;
  const names = [like.title, like.artists, song && `Day ${like.day}`, like.genre].filter(Boolean).join(' · ');
  line.replaceChildren(
    el('span', { text: `${song ? 'Already in Songs' : 'Already on hold'}: ${names}` }),
    el('button', { type: 'button', class: 'primary small', text: label, onclick: go }),
    ...(cancel ? [el('button', { type: 'button', class: 'quiet small', text: 'Cancel', onclick: cancel })] : []));
  form.addEventListener('input', () => line.replaceChildren(), { once: true });
}

// A row that adds, ready for the next.
function emptied(form) {
  for (const input of form.querySelectorAll('input, select')) input.value = '';
  form.querySelector('.asked').replaceChildren();
}

// One save from a form at a time: a second tap on its button before the first was answered added twice.
const saving = new WeakSet();
async function once(form, save) {
  if (saving.has(form)) return;
  saving.add(form);
  try { await save(); } finally { saving.delete(form); }
}

// [record] is the one a form is fixing: a save that lost a race with another device keeps that form
// and what was typed in it, with the record's tag moved on, so Save again puts it on top. Reloading
// closed the form and threw the typing away. [table] and [id] name the record this is about, whose
// row closes once it's done; a row open for another stays, with what's typed in it. [ask] is given
// the song or hold a new one looks like, when the server asks about it and has saved nothing. The
// server's answer comes back, or false when it didn't do what was asked.
async function send(path, opts, { table, id, record, ask } = {}) {
  let answer = false;
  try {
    answer = await api(path, opts) ?? true;
  } catch (err) {
    if (err instanceof Stop) return false;
    if (err.status === 409 && ask && err.doc && err.doc.like) {
      ask(err.doc.like);
      return false;
    }
    if (err.status === 412 && record && err.doc && err.doc.current) {
      record.updated = err.doc.current.updated;
      alert('Changed elsewhere. Save again to keep yours.');
      return false;
    }
    if (err.status === 412) alert('Changed elsewhere');
    else if (err.status === 404) alert('Deleted elsewhere');
    else { alert(saveLabel(err)); return false; }
  }
  if (table && openIn(table) === id) drop();
  await load();
  return answer;
}

function change(table, record, body) {
  return send(`api/${table}/${record.id}`, { method: 'PUT', body, tag: record.updated }, { table, id: record.id, record });
}

function remove(table, record, question) {
  if (confirm(question)) send(`api/${table}/${record.id}`, { method: 'DELETE', tag: record.updated }, { table, id: record.id });
}

// ---- the sheet's tabs -----------------------------------------------------------------------------------

function showTab(name) {
  for (const b of document.querySelectorAll('[role=tab]')) b.setAttribute('aria-selected', String(b.dataset.tab === name));
  for (const s of document.querySelectorAll('.tab')) s.hidden = s.id !== `tab-${name}`;
  try { localStorage.setItem('xrnins.tab', name); } catch { /* private window */ }
  if (data && stale.has(name)) RENDER[name]();
}

for (const b of document.querySelectorAll('[role=tab]')) b.addEventListener('click', () => showTab(b.dataset.tab));
try { const saved = localStorage.getItem('xrnins.tab'); if (saved) showTab(saved); } catch { /* private window */ }

load();
