// The page itself (web/app.js) in headless Chromium, against a made-up server run here: what's typed
// in it is never lost without a word.
//     node --test test/page.e2e.mjs
// Chromium is XRNINS_CHROME, Playwright's headless shell in ~/.cache/ms-playwright, or the system's;
// without one these are skipped. Every song here is made up; never put real ones in this repo.
import assert from 'node:assert/strict';
import { spawn } from 'node:child_process';
import { existsSync, mkdtempSync, readdirSync, readFileSync, rmSync } from 'node:fs';
import { createServer } from 'node:http';
import { homedir, tmpdir } from 'node:os';
import { extname, join } from 'node:path';
import { after, before, beforeEach, test } from 'node:test';

function findChrome() {
  const cache = join(homedir(), '.cache', 'ms-playwright');
  const shells = existsSync(cache) ? readdirSync(cache).filter((d) => d.startsWith('chromium_headless_shell-')).sort().reverse() : [];
  return [process.env.XRNINS_CHROME, ...shells.map((d) => join(cache, d, 'chrome-headless-shell-linux64', 'chrome-headless-shell')),
    '/usr/bin/google-chrome', '/usr/bin/chromium', '/usr/bin/chromium-browser'].find((exe) => exe && existsSync(exe));
}
const CHROME = findChrome();
const skip = CHROME ? false : 'no Chromium here';

// ---- the made-up server: the page's files, and just enough of its API ----------------------------------

const WEB = new URL('../web/', import.meta.url).pathname;
const TYPES = { '.html': 'text/html; charset=utf-8', '.js': 'text/javascript', '.css': 'text/css', '.woff2': 'font/woff2', '.svg': 'image/svg+xml' };
let db; // what it holds
let down; // null, or the status it answers every write with, and an empty body: a proxy whose server is gone
let video; // what it reads from a YouTube link, or the promise of it
let near; // what it says is like the words it's asked for; null for a server that has no such thing
let searches; // those words
let writes; // the writes it was sent, [method, path, body]

const song = (id, title, artists, day, genre) => ({ id, title, artists, day, genre, updated: 1 });
const hold = (id, title, artists, genre, note) => ({ id, title, artists, genre, note, updated: 1 });
function fresh() {
  db = {
    genres: ['VPOP', 'USUK', 'JPOP'], colors: { VPOP: '#ffcccc', USUK: '#ccccff', JPOP: '#ccffcc' }, playlist: '', youtube: {},
    songs: [song(1, 'Paper Lanterns', 'Mai Linh', 1, 'VPOP'), song(2, 'Low Tide', 'The Gulls', 2, 'USUK'), song(3, 'Glass Garden', 'Aoi Sora', 3, 'JPOP')],
    holds: [hold(1, 'Tin Robot', 'Bitwise', '', ''), hold(2, 'Night Bus', 'Ada', 'USUK', 'live one'), hold(3, 'Snow Day', 'Ben', '', '')],
  };
  down = null;
  video = {};
  near = null;
  searches = [];
  writes = [];
}

const api = createServer(async (req, res) => {
  const path = new URL(req.url, 'http://x').pathname.replace('/xrnins/', '');
  const answer = (status, doc) => { res.writeHead(status, { 'Content-Type': 'application/json' }); res.end(doc === undefined ? '' : JSON.stringify(doc)); };
  if (!path.startsWith('api/')) {
    const file = join(WEB, path || 'index.html');
    if (!existsSync(file)) return answer(404);
    res.writeHead(200, { 'Content-Type': TYPES[extname(file)] || 'application/octet-stream' });
    return res.end(readFileSync(file));
  }
  if (path === 'api/video') return answer(200, await video);
  if (path === 'api/search') {
    searches.push(new URL(req.url, 'http://x').searchParams.get('find'));
    return near ? answer(200, near) : answer(404, { error: 'not found' });
  }
  if (req.method === 'GET') return answer(200, path === 'api/data' ? { ...db, nextDay: 1 + Math.max(...db.songs.map((s) => s.day)) } : {});
  let text = '';
  for await (const part of req) text += part;
  const body = text ? JSON.parse(text) : null;
  writes.push([req.method, path, body]);
  if (down) return answer(down);
  const [, table, id, move] = path.split('/');
  if (move) {
    const it = db.holds.find((h) => h.id === Number(id));
    db.holds = db.holds.filter((h) => h !== it);
    db.holds.splice(db.holds.findIndex((h) => h.id === body.before), 0, it);
    return answer(200, { holds: db.holds });
  }
  const like = body?.check && [...db.songs, ...(table === 'holds' ? db.holds : [])].find((it) => it.title.toLowerCase() === body.title.toLowerCase());
  if (like) return answer(409, { error: 'looks like one already there', like });
  if (req.method === 'POST') {
    const { check, fromHold, ...it } = { id: 10 + writes.length, ...(table === 'songs' ? { day: 9 } : { note: '' }), ...body, updated: 1 };
    db[table].push(it);
    db.holds = db.holds.filter((h) => h.id !== fromHold);
    return answer(201, table === 'songs' ? { ...it, held: db.holds.filter((h) => h.title === it.title).map((h) => h.id) } : it);
  }
  if (req.method === 'DELETE') db[table] = db[table].filter((it) => it.id !== Number(id));
  else db[table] = db[table].map((it) => (it.id === Number(id) ? { ...it, ...body, updated: it.updated + 1 } : it));
  return answer(200, {});
});

// ---- the browser, over its own DevTools protocol ----------------------------------------------------------

let page;
let stop = () => {};
async function openBrowser() {
  const profile = mkdtempSync(join(tmpdir(), 'xrnins-chrome-'));
  const proc = spawn(CHROME, [...(CHROME.endsWith('headless-shell') ? [] : ['--headless=new']), '--remote-debugging-port=0', `--user-data-dir=${profile}`,
    '--no-first-run', '--no-default-browser-check', '--password-store=basic', '--disable-background-networking', '--disable-component-update', '--disable-sync',
    // Headless on a machine with no mouse says it has none: the page is a laptop's unless a test says a phone.
    '--blink-settings=primaryPointerType=4,availablePointerTypes=4,primaryHoverType=2,availableHoverTypes=2',
    '--disable-gpu', '--window-size=1000,800', 'about:blank'], { stdio: 'ignore', env: { ...process.env, XDG_RUNTIME_DIR: profile, DBUS_SESSION_BUS_ADDRESS: 'disabled:' } });
  const gone = new Promise((r) => { proc.once('exit', r); });
  stop = async () => { proc.kill('SIGKILL'); await gone; await pause(300); rmSync(profile, { recursive: true, force: true, maxRetries: 10 }); };
  const port = join(profile, 'DevToolsActivePort');
  for (let i = 0; !existsSync(port) || !readFileSync(port, 'utf8').includes('\n'); i += 1) {
    if (i > 600) throw new Error("Chromium didn't start");
    await pause(50);
  }
  const [at, path] = readFileSync(port, 'utf8').trim().split('\n');
  const ws = new WebSocket(`ws://127.0.0.1:${at}${path}`);
  await new Promise((resolve, reject) => { ws.onopen = resolve; ws.onerror = () => reject(new Error('Chromium refused the connection')); });
  const waiting = new Map();
  let next = 0;
  let sessionId;
  const call = (method, params = {}) => new Promise((resolve, reject) => {
    next += 1;
    waiting.set(next, { resolve, reject });
    setTimeout(() => reject(new Error(`${method}: no answer`)), 10_000).unref();
    ws.send(JSON.stringify({ id: next, method, params, sessionId }));
  });
  page = { asked: [], answer: true, errors: [], call };
  ws.onmessage = ({ data }) => {
    const m = JSON.parse(data);
    if (m.id) {
      const w = waiting.get(m.id);
      waiting.delete(m.id);
      if (m.error) w.reject(new Error(m.error.message)); else w.resolve(m.result);
    } else if (m.method === 'Page.javascriptDialogOpening') {
      page.asked.push(m.params.type === 'beforeunload' ? 'leave?' : m.params.message);
      call('Page.handleJavaScriptDialog', { accept: page.answer });
    } else if (m.method === 'Runtime.exceptionThrown') {
      page.errors.push(m.params.exceptionDetails.exception?.description ?? m.params.exceptionDetails.text);
    }
  };
  const { targetId } = await call('Target.createTarget', { url: 'about:blank' });
  ({ sessionId } = await call('Target.attachToTarget', { targetId, flatten: true }));
  await call('Page.enable');
  await call('Runtime.enable');
}

const pause = (ms) => new Promise((r) => { setTimeout(r, ms); });
async function run(js) {
  const { result, exceptionDetails } = await page.call('Runtime.evaluate', { expression: js, awaitPromise: true, returnByValue: true, userGesture: true });
  if (exceptionDetails) throw new Error(exceptionDetails.exception?.description ?? exceptionDetails.text);
  return result.value;
}
async function until(js, what) {
  for (let i = 0; i < 100; i += 1) {
    if (await run(js).catch(() => false)) return; // a page on its way out has nothing to say
    await pause(50);
  }
  throw new Error([`never: ${what}`, ...page.errors].join('; '));
}
const q = (sel) => `document.querySelector(${JSON.stringify(sel)})`;
const value = (sel) => run(`${q(sel)}?.value ?? null`);
const click = (sel) => run(`${q(sel)}.click()`);
/** [text] typed into a field in place of what it holds. */
async function type(sel, text) {
  await run(`${q(sel)}.focus(); ${q(sel)}.select?.()`);
  await page.call('Input.insertText', { text });
}
/** A key; one that brings up a question gets no answer from the browser, so none is waited for. */
async function press(key, code) {
  for (const t of ['rawKeyDown', 'keyUp']) page.call('Input.dispatchKeyEvent', { type: t, key, code: key, windowsVirtualKeyCode: code }).catch(() => {});
  await pause(150);
}

before(async () => {
  if (skip) return;
  await new Promise((r) => { api.listen(0, '127.0.0.1', r); });
  await openBrowser();
});
after(async () => {
  await stop();
  api.close();
});
beforeEach(async () => {
  if (skip) return;
  fresh();
  Object.assign(page, { asked: [], answer: true, errors: [] });
  await page.call('Page.navigate', { url: `http://127.0.0.1:${api.address().port}/xrnins/` });
  await until(`${q('#songs')}?.rows.length === 3`, 'the songs');
  page.asked = [];
});

const FIX = (table, title) => `#${table} button[aria-label='Fix "${title}"']`;
const TITLE = 'tr.editing [name=title]';

test('what is typed in a row being fixed stays while Find and the filters redraw the list', { skip }, async () => {
  await click('[data-tab=songs]');
  await click(FIX('songs', 'Low Tide'));
  await type(TITLE, 'Low Tide (live)');
  await type('#find', 'paper');
  await until('document.querySelectorAll("#songs tr.rec").length === 1', 'Find');
  assert.equal(await value(TITLE), 'Low Tide (live)', 'and the row is still on show');
  await run(`${q('#song-genre')}.value = 'JPOP'; ${q('#song-genre')}.dispatchEvent(new Event('change'))`);
  assert.equal(await value(TITLE), 'Low Tide (live)');
  await click('tr.editing button.primary');
  await until(`!${q('tr.editing')}`, 'the save');
  assert.equal(db.songs[1].title, 'Low Tide (live)');
  assert.deepEqual([page.asked, page.errors], [[], []]);
});

test('a row with changes is asked about before another opens, Escape or a Dashboard song closes it', { skip }, async () => {
  await click('[data-tab=holds]');
  await click(FIX('holds', 'Tin Robot'));
  await type('tr.editing textarea', 'the slow one');
  page.answer = false;
  await click(FIX('holds', 'Snow Day'));
  assert.deepEqual(page.asked, ['Discard your changes?']);
  assert.equal(await value(TITLE), 'Tin Robot');
  await press('Escape', 27);
  await until(`${q('tr.editing')}`, 'the row');
  await click('[data-tab=artists]');
  await run(`const row = document.querySelector('#artists tr.rec'); row.click(); row.click()`);
  assert.equal(page.asked.length, 3);
  assert.equal(await run(`${q('#tab-holds')}.hidden`), false, 'back at the row');
  assert.equal(await value('tr.editing textarea'), 'the slow one');
  // Let go, the other opens; one just looked at closes without a question.
  page.answer = true;
  await click(FIX('holds', 'Snow Day'));
  assert.equal(page.asked.length, 4);
  assert.equal(await value(TITLE), 'Snow Day');
  await click(FIX('holds', 'Night Bus'));
  await press('Escape', 27);
  assert.equal(await run(`${q('tr.editing')}`), null);
  assert.equal(page.asked.length, 4);
  assert.deepEqual(page.errors, []);
});

test('a row with changes stays open when something else is saved or deleted, and is asked about on leaving', { skip }, async () => {
  await click('[data-tab=holds]');
  await click(FIX('holds', 'Night Bus'));
  await type(TITLE, 'Night Bus Home');
  await click(`#holds button[aria-label='Delete "Snow Day"']`);
  await until('document.querySelectorAll("#holds tr.rec").length === 1', 'the deletion');
  assert.equal(await value(TITLE), 'Night Bus Home');
  await type('#add-hold [name=title]', 'Third Rail');
  await run(`${q('#add-hold')}.requestSubmit()`);
  await until('document.querySelectorAll("#holds tr.rec").length === 2', 'the new hold');
  assert.equal(await value(TITLE), 'Night Bus Home');
  page.asked = [];
  await run('window.before = true; location.reload()');
  await until('!window.before && document.readyState === "complete"', 'the page again');
  assert.deepEqual(page.asked, ['leave?']);
});

test("a new song's genre is picked, never the list's first by default", { skip }, async () => {
  await click('[data-tab=songs]');
  assert.equal(await value('#add-song [name=genre]'), '');
  assert.equal(await run(`${q('#add-song [name=genre]')}.selectedOptions[0].text`), 'Genre');
  await type('#add-song [name=title]', 'Third Rail');
  await type('#add-song [name=artists]', 'Ada');
  await click('#add-song button');
  await pause(200);
  assert.deepEqual(writes, [], 'nothing goes without one');
  await run(`${q('#add-song [name=genre]')}.value = 'USUK'`);
  await click('#add-song button');
  await until('document.querySelectorAll("#songs tr.rec").length === 4', 'the song');
  assert.deepEqual(writes, [['POST', 'api/songs', { title: 'Third Rail', artists: 'Ada', genre: 'USUK', check: true }]]);
  // The next one starts without a genre too, as a new hold does.
  assert.equal(await value('#add-song [name=genre]'), '');
  assert.deepEqual([page.asked, page.errors], [[], []]);
});

test('a song that looks like one already there is asked about, and nothing is added till the answer', { skip }, async () => {
  const typed = async () => {
    await type('#add-song [name=title]', 'low tide');
    await type('#add-song [name=artists]', 'The Gulls');
    await run(`${q('#add-song [name=genre]')}.value = 'USUK'`);
    await click('#add-song button.primary');
    await until(`${q('#add-song .asked')}.textContent`, 'the question');
  };
  await click('[data-tab=songs]');
  await typed();
  assert.equal(await run(`${q('#add-song .asked span')}.textContent`), 'Already in Songs: Low Tide · The Gulls · Day 2 · USUK');
  assert.equal(db.songs.length, 3);
  assert.equal(await value('#add-song [name=title]'), 'low tide');
  // Put right, it's no longer the question's: it goes, and Add asks afresh.
  await type('#add-song [name=title]', 'Low Tide at Night');
  assert.equal(await run(`${q('#add-song .asked')}.textContent`), '');
  await type('#add-song [name=title]', '');
  await typed();
  await click('#add-song .asked button.quiet');
  assert.deepEqual([await value('#add-song [name=title]'), await value('#add-song [name=artists]'), await run(`${q('#add-song .asked')}.textContent`)], ['', '', '']);
  await typed();
  // Two taps on it add it once.
  await run(`const go = ${q('#add-song .asked button.primary')}; go.click(); go.click()`);
  await until('document.querySelectorAll("#songs tr.rec").length === 4', 'the song');
  await pause(100);
  assert.equal(db.songs.length, 4);
  assert.deepEqual([await value('#add-song [name=title]'), await run(`${q('#add-song .asked')}.textContent`)], ['', '']);
  assert.deepEqual([page.asked, page.errors], [[], []]);
});

test('a hold already held is asked about, and so is a held song made a song twice', { skip }, async () => {
  await click('[data-tab=holds]');
  await type('#add-hold [name=title]', 'tin robot');
  await click('#add-hold button.primary');
  await until(`${q('#add-hold .asked')}.textContent`, 'the question');
  assert.equal(await run(`${q('#add-hold .asked span')}.textContent`), 'Already on hold: Tin Robot · Bitwise');
  assert.equal(db.holds.length, 3);
  await click('#add-hold .asked button.primary');
  await until('document.querySelectorAll("#holds tr.rec").length === 4', 'the hold');
  assert.equal(await value('#add-hold [name=title]'), '');
  db.songs.push(song(4, 'Night Bus', 'Ada', 4, 'USUK'));
  await click(`#holds button[aria-label='Add "Night Bus" as a song']`);
  await click('form.promote button.primary');
  await until(`${q('form.promote .asked')}.textContent`, 'the question');
  assert.equal(await run(`${q('form.promote .asked span')}.textContent`), 'Already in Songs: Night Bus · Ada · Day 4 · USUK');
  await click('form.promote .asked button.primary');
  await until(`!${q('form.promote')}`, 'the song');
  assert.equal(db.songs.length, 5);
  assert.deepEqual(writes.at(-1)[2], { title: 'Night Bus', artists: 'Ada', genre: 'USUK', fromHold: 2, check: false });
  assert.deepEqual([page.asked, page.errors], [[], []]);
});

test('a song just added is named with Undo, and the same song on hold can go with it', { skip }, async () => {
  const add = async (title, artists) => {
    await type('#add-song [name=title]', title);
    await type('#add-song [name=artists]', artists);
    await run(`${q('#add-song [name=genre]')}.value = 'USUK'`);
    await click('#add-song button.primary');
    await until(`!${q('#added')}.hidden && ${q('#added')}.textContent.includes(${JSON.stringify(title)})`, 'the song named');
  };
  const shown = () => run(`[...${q('#added')}.children].map((it) => it.textContent)`);
  const press = async (label) => { await run(`[...${q('#added')}.querySelectorAll('button')].find((b) => b.textContent === ${JSON.stringify(label)}).click()`); };
  await click('[data-tab=songs]');
  await add('Third Rail', 'Ben');
  assert.deepEqual(await shown(), ['Added: Day 9 · Third Rail · Ben', 'Undo']);
  await press('Undo');
  await until(`${q('#added')}.hidden`, 'it gone');
  assert.deepEqual(db.songs.map((s) => s.title), ['Paper Lanterns', 'Low Tide', 'Glass Garden']);

  await add('Night Bus', 'Ada');
  assert.deepEqual(await shown(), ['Added: Day 9 · Night Bus · Ada', 'Undo', 'On hold: Night Bus · Ada', 'Take off hold']);
  await press('Take off hold');
  await until(`${q('#added')}.children.length === 2`, 'the hold gone');
  assert.deepEqual(db.holds.map((h) => h.title), ['Tin Robot', 'Snow Day']);
  await press('Undo');
  await until(`${q('#added')}.hidden`, 'it gone');
  assert.deepEqual(db.holds.map((h) => [h.title, h.genre, h.note]), [['Tin Robot', '', ''], ['Night Bus', 'USUK', 'live one'], ['Snow Day', '', '']]);
  assert.equal(db.songs.length, 3);

  // A hold added as a song goes back on hold, in its place. With the server away for a moment, Undo
  // is there to be pressed again, and puts it back once.
  await click('[data-tab=holds]');
  await click(`#holds button[aria-label='Add "Night Bus" as a song']`);
  await click('form.promote button.primary');
  await until(`!${q('#added')}.hidden`, 'the song named');
  assert.deepEqual([db.holds.length, db.songs.length], [2, 4]);
  down = 502;
  await press('Undo');
  await until('true', 'the answer');
  await pause(100);
  assert.deepEqual(page.asked, ['Not saved. Check the connection.']);
  down = null;
  await press('Undo');
  await until(`${q('#added')}.hidden`, 'it gone');
  assert.deepEqual(db.holds.map((h) => h.title), ['Tin Robot', 'Night Bus', 'Snow Day']);
  assert.equal(db.songs.length, 3);
  assert.deepEqual(page.errors, []);
});

test('words found in nothing are looked up, once, and what is like them shows on every tab', { skip }, async () => {
  const titles = (table) => run(`[...document.querySelectorAll('#${table} tr.rec')].map((r) => r.cells[${table === 'holds' ? 1 : 0}].firstChild.textContent)`);
  await click('[data-tab=songs]');
  await type('#find', 'low');
  await until('document.querySelectorAll("#songs tr.rec").length === 1', 'Find');
  assert.deepEqual(searches, []);
  near = { songs: { 2: 0.9, 3: 0.6 }, holds: { 3: 0.7 } };
  await type('#find', ' lwo tide ');
  await until('document.querySelectorAll("#songs tr.rec").length === 2', 'what is like it');
  assert.deepEqual([await titles('songs'), searches], [['Low Tide', 'Glass Garden'], ['lwo tide']]);
  await click('[data-tab=holds]');
  assert.deepEqual([await titles('holds'), searches], [['Snow Day'], ['lwo tide']]);
  // From a server that has no such thing, nothing is found, as before.
  near = null;
  await type('#find', 'nothing like it');
  await until(`${q('#holds tr.empty')}`, 'nothing');
  await pause(100);
  assert.deepEqual([searches, page.asked, page.errors], [['lwo tide', 'nothing like it'], [], []]);
});

test('a link still being read is not added as a title', { skip }, async () => {
  let read;
  video = new Promise((r) => { read = r; });
  await click('[data-tab=songs]');
  await type('#add-song [name=artists]', 'Ada');
  await run(`${q('#add-song [name=genre]')}.value = 'USUK'`);
  await type('#add-song [name=title]', 'https://youtu.be/madeup00001');
  await click('#add-song button.primary');
  await pause(100);
  assert.deepEqual(writes, []);
  read({ video: 'madeup00001', name: 'Ada - Third Rail (MV)', channel: 'Ada', title: 'Third Rail', artists: 'Ada' });
  await until(`${q('#add-song [name=title]')}.value === 'Third Rail'`, 'the title');
  await click('#add-song button.primary');
  await until(`!${q('#added')}.hidden`, 'the song');
  assert.deepEqual(writes.map((w) => w[2]), [{ title: 'Third Rail', artists: 'Ada', genre: 'USUK', check: true, video: 'madeup00001' }]);
  assert.deepEqual([page.asked, page.errors], [[], []]);
});

test('on a phone the keyboard stays away from the song just added; with a mouse the next is typed at once', { skip }, async () => {
  const add = async (title) => {
    await type('#add-song [name=artists]', 'Ada');
    await run(`${q('#add-song [name=genre]')}.value = 'USUK'`);
    await type('#add-song [name=title]', title);
    await run(`${q('#add-song')}.requestSubmit()`); // Enter, with the title still in focus
    await until(`${q('#added')}.textContent.includes(${JSON.stringify(title)}) && !${q('#add-song [name=title]')}.value`, 'the song');
    return run('document.activeElement.name ?? null');
  };
  await click('[data-tab=songs]');
  assert.equal(await add('Third Rail'), 'title');
  await page.call('Emulation.setDeviceMetricsOverride', { width: 393, height: 760, deviceScaleFactor: 1, mobile: true });
  await page.call('Emulation.setTouchEmulationEnabled', { enabled: true });
  try {
    await click('#tab-songs .opener');
    assert.equal(await run("matchMedia('(pointer: coarse)').matches"), true);
    assert.equal(await add('Fourth Rail'), null);
    // The add row, the song in the list and its Undo all fit the screen above where a keyboard was.
    const at = (sel) => run(`(() => { const r = ${q(sel)}.getBoundingClientRect(); return [r.left >= 0, r.right <= 393, r.top >= 0, r.bottom <= 760]; })()`);
    for (const sel of ['#add-song button.primary', '#songs tr.rec', '#added button']) assert.deepEqual(await at(sel), [true, true, true, true], sel);
  } finally {
    await page.call('Emulation.setTouchEmulationEnabled', { enabled: false });
    await page.call('Emulation.clearDeviceMetricsOverride');
  }
});

test('with the server away a save says so, and what was typed or moved is as it was', { skip }, async () => {
  await click('[data-tab=songs]');
  await type('#add-song [name=title]', 'Third Rail');
  await type('#add-song [name=artists]', 'Ada');
  await run(`${q('#add-song [name=genre]')}.value = 'USUK'`);
  down = 502;
  await click('#add-song button');
  for (let i = 0; i < 40 && !page.asked.length; i += 1) await pause(50);
  assert.deepEqual(page.asked, ['Not saved. Check the connection.']);
  assert.deepEqual([await value('#add-song [name=title]'), await value('#add-song [name=genre]')], ['Third Rail', 'USUK']);
  // Nothing answering at all is the same to whoever typed it.
  await click(FIX('songs', 'Low Tide'));
  await type(TITLE, 'Low Tide (live)');
  await page.call('Network.enable');
  await page.call('Network.emulateNetworkConditions', { offline: true, latency: 0, downloadThroughput: -1, uploadThroughput: -1 });
  await click('tr.editing button.primary');
  for (let i = 0; i < 40 && page.asked.length < 2; i += 1) await pause(50);
  assert.equal(page.asked[1], 'Not saved. Check the connection.');
  assert.equal(await value(TITLE), 'Low Tide (live)');
  await press('Escape', 27);
  // A hold moved goes back to its place, with nothing to read the list from.
  await click('[data-tab=holds]');
  const order = () => run('[...document.querySelectorAll("#holds tr[data-hold]")].map((r) => Number(r.dataset.hold))');
  const up = `${q('#holds tr[data-hold="3"] button.grip')}.dispatchEvent(new KeyboardEvent('keydown', { key: 'ArrowUp', bubbles: true }))`;
  await run(`${up}; ${up}`);
  for (let i = 0; i < 40 && page.asked.length < 5; i += 1) await pause(50);
  assert.equal(page.asked[4], 'Not saved. Check the connection.');
  assert.deepEqual(await order(), [1, 2, 3]);
  await page.call('Network.emulateNetworkConditions', { offline: false, latency: 0, downloadThroughput: -1, uploadThroughput: -1 });
  assert.deepEqual(page.errors, []);
});

test('the window closes without a question unless something is half typed', { skip }, async () => {
  // Asked as the hub's window asks a page before it closes, reloads or drops it.
  const heldBack = () => run(`(() => {
    const event = document.createEvent('BeforeUnloadEvent');
    event.initEvent('beforeunload', false, true);
    dispatchEvent(event);
    return event.defaultPrevented || event.returnValue !== '';
  })()`);
  assert.equal(await heldBack(), false);
  await click('[data-tab=holds]');
  for (const field of ['#add-song [name=title]', '#add-song [name=artists]', '#add-hold [name=title]', '#add-hold [name=note]']) {
    await run(`${q(field)}.value = 'Third Rail'`);
    assert.equal(await heldBack(), true, field);
    await run(`${q(field)}.value = ''`);
    assert.equal(await heldBack(), false, field);
  }
  // Looked at, a row holds nothing; typed in, it does until it's saved.
  await click(FIX('holds', 'Tin Robot'));
  assert.equal(await heldBack(), false);
  await type(TITLE, 'Tin Robots');
  assert.equal(await heldBack(), true);
  await click('tr.editing button.primary');
  await until(`!${q('tr.editing')}`, 'the save');
  assert.equal(await heldBack(), false);
  assert.deepEqual([page.asked, page.errors], [[], []]);
});
