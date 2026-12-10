// xrnins's page: the sheet's Dashboard, its Songs and its OnHold, on the home server.
// Everything a person typed goes in through textContent: the host is shared with other apps' pages.

import {
  botLabel, coverFigure, coverLabel, dashboard, failLabel, holdList, linkedSong, linkedVideo, playlistCount, secondClick, shouldRefresh, songList,
  tubeChange, tubeLabel, tubeMark, watchLink,
} from './model.js';

const $ = (sel) => document.querySelector(sel);
const CLIENT = { 'X-Xrn-Client': 'xrnins' };
// A mouse and keyboard: put the cursor in a row that opens. On a phone that would pop the keyboard.
const POINTER = matchMedia('(hover: hover) and (pointer: fine)');

let data = null; // {genres, colors, nextDay, songs, holds, playlist, youtube}
let open = null; // the record being edited: "song:<id>", "hold:<id>" or "promote:<id>"
let linked = null; // the id of the song a link opened, picked out until another row is clicked
let lastClick = null; // the row clicked last, { key, at }, so a second click on it opens it

class Stop extends Error {}
class ApiError extends Error {
  constructor(status, message, doc) { super(message); this.status = status; this.doc = doc; }
}

async function api(path, { method = 'GET', body, tag, auth } = {}) {
  const headers = { ...CLIENT };
  if (body !== undefined) headers['Content-Type'] = 'application/json';
  if (tag !== undefined) headers['If-Match'] = `"${tag}"`;
  if (auth) headers.Authorization = auth;
  const r = await fetch(path, { method, headers, credentials: 'same-origin', body: body === undefined ? undefined : JSON.stringify(body) });
  if (r.status === 401 && !auth) { showSignin(); throw new Stop(); }
  const text = await r.text();
  let doc = null;
  try { doc = JSON.parse(text); } catch { /* plain text */ }
  if (!r.ok) throw new ApiError(r.status, doc && doc.error ? doc.error : text, doc);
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

// Fills a cell with its genre's colour from the sheet, or marks a genre the bot doesn't know.
function tint(node, genre) {
  const color = data.colors[genre];
  node.classList.add('g');
  if (color) node.style.setProperty('--genre', color);
  else node.classList.add('odd');
  return node;
}

function genreSelect(select, { all = false, value } = {}) {
  select.replaceChildren(...(all ? ['ALL'] : []).concat(data.genres).map((g) => el('option', { value: g, text: g })));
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
    for (const row of document.querySelectorAll('tr.picked')) row.classList.remove('picked');
    e.currentTarget.classList.add('picked');
  };
}

// A double click would also select the word under it: the row opens instead. A drag still selects.
const keepWords = (e) => { if (e.detail > 1) e.preventDefault(); };

// Opens one row for fixing, and so closes any other, in either table.
function edit(key) {
  open = key;
  renderSongs();
  renderHolds();
  const row = document.querySelector('tr.editing');
  if (!row) return;
  row.scrollIntoView({ block: 'nearest' });
  if (POINTER.matches) row.querySelector('input:not([type=hidden]), select, textarea')?.focus({ preventScroll: true });
}

function closeEditor() {
  open = null;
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
// The songs are read again first: it may be one the bot added since.
window.addEventListener('hashchange', () => { if (!open) load({ quiet: true }); });

// Escape puts a row being fixed back as it was, wherever the focus is.
document.addEventListener('keydown', (e) => {
  if (e.key !== 'Escape' || !open || e.defaultPrevented) return;
  e.preventDefault();
  closeEditor();
});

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

// Shown again (the tab, or the hub window it lives in, gets focus): the songs the bot added since.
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
// can't be reached for a moment; a missing sign-in still asks for one.
async function load({ quiet = false } = {}) {
  loading = true;
  try {
    data = await api('api/data');
  } catch (err) {
    if (!(err instanceof Stop) && !quiet) showFailure(err);
    return;
  } finally {
    loading = false;
    loadedAt = performance.now();
  }
  $('#signin').hidden = true;
  $('#failed').hidden = true;
  $('#app').hidden = false;
  if (!$('#artist-genre').options.length) {
    genreSelect($('#artist-genre'), { all: true });
    genreSelect($('#song-genre'), { all: true });
    genreSelect($('#add-song [name=genre]'));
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
  render();
  followLink();
  api('api/status').then(showBot).catch(() => {});
}

function showBot(status) {
  const banner = $('#bot');
  const words = [botLabel(status), coverLabel(status.covers), tubeLabel(status.youtube)].filter(Boolean).join(' · ');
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
}

// ---- the Dashboard --------------------------------------------------------------------------------

function renderArtists() {
  stale.delete('artists');
  const genre = $('#artist-genre').value || 'ALL';
  const board = dashboard(data, { genre, oldest: $('#artist-sort').value === 'old', words: $('#find').value });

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
  showSong(id);
  edit(`song:${id}`);
  document.querySelector('#songs tr.editing')?.scrollIntoView({ block: 'center' });
}

$('#artist-genre').addEventListener('change', renderArtists);
$('#artist-sort').addEventListener('change', renderArtists);

// ---- Songs ----------------------------------------------------------------------------------------

function songFilters() {
  return { words: $('#find').value, genre: $('#song-genre').value || 'ALL', oldest: $('#song-sort').value === 'old' };
}

function renderSongs() {
  stale.delete('songs');
  const rows = songList(data, songFilters());
  $('#song-count').textContent = rows.length === data.songs.length ? `${rows.length} songs` : `${rows.length} of ${data.songs.length} songs`;
  $('#songs').replaceChildren(...(rows.length
    ? rows.map((s) => (open === `song:${s.id}` ? songForm(s) : songRow(s)))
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
    if (!(err instanceof Stop)) alert(err.message);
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
  findTimer = setTimeout(() => {
    if (!data) return;
    const shown = document.querySelector('[role=tab][aria-selected=true]')?.dataset.tab || 'artists';
    for (const name of Object.keys(RENDER)) if (name !== shown) stale.add(name);
    RENDER[shown]();
  }, 100);
});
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
  let read = null;
  try {
    read = await api(`api/video?link=${encodeURIComponent(typed.trim())}`);
  } catch (err) {
    if (err instanceof Stop || input.value !== typed) return;
    if (err.status === 400 || err.status === 404) {
      input.setCustomValidity('Video unavailable');
      input.reportValidity();
      return;
    }
  }
  if (input.value !== typed) return; // typed on while YouTube was asked
  // Not read (YouTube out of reach): the video stays, and the title is typed.
  input.value = read ? read.title : '';
  if (read && read.artists) f.artists.value = read.artists;
  setAddVideo(read || { video });
  (input.value && f.artists.value ? f.genre : input).focus();
});

$('#add-song').addEventListener('submit', async (e) => {
  e.preventDefault();
  const f = e.currentTarget;
  const body = { title: f.title.value, artists: f.artists.value, genre: f.genre.value };
  if (f.day.value !== '') body.day = Number(f.day.value);
  if (addVideo) body.video = addVideo.video;
  if (await send('api/songs', { method: 'POST', body })) {
    f.title.value = f.artists.value = f.day.value = '';
    setAddVideo(null);
    f.title.focus();
  }
});

// ---- OnHold ---------------------------------------------------------------------------------------

function renderHolds() {
  stale.delete('holds');
  const n = data.holds.length;
  const rows = holdList(data, { words: $('#find').value });
  const total = n === 1 ? '1 song on hold' : `${n} songs on hold`;
  $('#hold-count').textContent = rows.length === n ? total : `${rows.length} of ${total}`;
  $('#holds').replaceChildren(...(rows.length ? rows.map((h) => {
    if (open === `hold:${h.id}`) return holdForm(h);
    if (open === `promote:${h.id}`) return promoteForm(h);
    return holdRow(h);
  }) : [emptyRow(4, 'Nothing on hold')]));
}

function holdRow(h) {
  const key = `hold:${h.id}`;
  return el('tr', { class: 'rec', onclick: opens(key), onmousedown: keepWords },
    // On a phone the Note column folds away and the note sits under the title.
    el('td', {}, h.title, h.note ? el('span', { class: 'note-under', text: h.note }) : null),
    el('td', { text: h.artists }),
    el('td', { class: 'note', text: h.note }),
    el('td', { class: 'act' },
      el('button', { type: 'button', class: 'primary small', 'aria-label': `Add "${h.title}" as a song`, onclick: () => edit(`promote:${h.id}`) },
        el('span', { class: 'long', text: 'Add as a song' }), el('span', { class: 'short', text: 'Add' })),
      el('button', { type: 'button', class: 'quiet small fix', text: 'Fix', 'aria-label': `Fix "${h.title}"`, onclick: () => edit(key) }),
      el('button', { type: 'button', class: 'danger small', text: 'Delete', 'aria-label': `Delete "${h.title}"`, onclick: () => remove('holds', h, `Take "${h.title}" off hold?`) })));
}

function holdForm(h) {
  const form = el('form', { class: 'rowform', 'aria-label': `Fix "${h.title}"` },
    field('Title', el('input', { name: 'title', value: h.title, required: true, maxlength: 200 })),
    field('Artist(s)', el('input', { name: 'artists', value: h.artists, maxlength: 300 })),
    // A textarea, so a note's line breaks come back as they went in.
    field('Note', el('textarea', { name: 'note', maxlength: 1000, rows: 1, text: h.note })),
    el('span', { class: 'go' },
      el('button', { class: 'primary small', text: 'Save' }),
      el('button', { type: 'button', class: 'quiet small', text: 'Cancel', onclick: () => closeEditor() })));
  form.addEventListener('submit', (e) => {
    e.preventDefault();
    const f = e.currentTarget;
    change('holds', h, { title: f.title.value, artists: f.artists.value, note: f.note.value });
  });
  return el('tr', { class: 'editing' }, el('td', { colspan: 4 }, form));
}

function promoteForm(h) {
  const genre = el('select', { name: 'genre', required: true });
  genreSelect(genre);
  const form = el('form', { class: 'rowform', 'aria-label': `Add "${h.title}" as a song` },
    el('span', { class: 'fixed' }, el('span', { class: 'f-label', text: 'Title' }), el('strong', { text: h.title })),
    field('Artist(s)', el('input', { name: 'artists', value: h.artists, required: true, maxlength: 300 })),
    el('span', { class: 'pair' },
      field('Genre', genre),
      field('Day No', el('input', { name: 'day', type: 'number', step: 1, placeholder: String(data.nextDay), inputmode: 'numeric' }))),
    el('span', { class: 'go' },
      el('button', { class: 'primary small', text: 'Add to songs' }),
      el('button', { type: 'button', class: 'quiet small', text: 'Cancel', onclick: () => closeEditor() })));
  form.addEventListener('submit', (e) => {
    e.preventDefault();
    const f = e.currentTarget;
    const body = { title: h.title, artists: f.artists.value, genre: f.genre.value, fromHold: h.id };
    if (f.day.value !== '') body.day = Number(f.day.value);
    send('api/songs', { method: 'POST', body });
  });
  return el('tr', { class: 'editing' }, el('td', { colspan: 4 }, form));
}

$('#add-hold').addEventListener('submit', async (e) => {
  e.preventDefault();
  const f = e.currentTarget;
  if (await send('api/holds', { method: 'POST', body: { title: f.title.value, artists: f.artists.value, note: f.note.value } })) {
    f.title.value = f.artists.value = f.note.value = '';
  }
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

// [record] is the one a form is fixing: a save that lost a race with the bot keeps that form and
// what was typed in it, with the record's tag moved on, so Save again puts it on top. Reloading
// closed the form and threw the typing away.
async function send(path, opts, record) {
  try {
    await api(path, opts);
  } catch (err) {
    if (err instanceof Stop) return false;
    if (err.status === 412 && record && err.doc && err.doc.current) {
      record.updated = err.doc.current.updated;
      alert('Changed elsewhere. Save again to keep yours.');
      return false;
    }
    if (err.status === 412) alert('Changed elsewhere');
    else if (err.status === 404) alert('Deleted elsewhere');
    else { alert(err.message); return false; }
  }
  open = null;
  await load();
  return true;
}

function change(table, record, body) {
  return send(`api/${table}/${record.id}`, { method: 'PUT', body, tag: record.updated }, record);
}

function remove(table, record, question) {
  if (confirm(question)) send(`api/${table}/${record.id}`, { method: 'DELETE', tag: record.updated });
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
