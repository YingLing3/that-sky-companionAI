'use strict';
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const web = path.resolve(__dirname, '../../app/web');
const html = fs.readFileSync(path.join(web, 'desktop.html'), 'utf8');
const js = fs.readFileSync(path.join(web, 'desktop.js'), 'utf8');
const start = js.indexOf('// T116: read the local menu');
const end = js.indexOf('\n})();', start);
assert.ok(start >= 0 && end > start, 'production T116 menu not found');
const src = js.slice(start, end + 6);

class Element {
  constructor(tag) {
    this.tag = tag;
    this.children = [];
    this.events = new Map();
    this.textContent = '';
  }
  prepend(e) { this.children.unshift(e); }
  append(e) { this.children.push(e); }
  replaceChildren() { this.children = []; }
  addEventListener(key, f) { this.events.set(key, f); }
  async emit(key) { await this.events.get(key)?.(); }
}

async function run(scenario) {
  const ids = new Map();
  const document = { getElementById(id) {
    assert.ok(html.includes("id='" + id + "'"), id);
    if (!ids.has(id)) ids.set(id, new Element(id));
    return ids.get(id);
  }, createElement: tag => new Element(tag) };
  const api = '/api/special-actions';
  const row = { en: 'GroundSit', kind: 'emote', name: '测试坐姿',
    icon: api + '/icon/GroundSit', level_list: [3, 1], app_enabled: scenario !== 'disabled' };
  const calls = [], replies = [];
  const menuData = { items: [{en: 'Seek', kind: 'minigame'}, row], ok: true };
  function response(body, ok = true) { return { ok, status: ok ? 200 : 409, json: async () => body }; }
  const fetch = async (url, options) => {
    calls.push([url, options]);
    assert.ok(replies.length, 'unexpected fetch');
    const next = replies.shift();
    if (next instanceof Error) throw next;
    return next;
  };
  vm.runInNewContext(src, { document, fetch }, {filename: 'desktop-t116.js'});
  const menu = ids.get('desktop-sit-menu'), levels = ids.get('desktop-sit-levels'),
    name = ids.get('desktop-sit-name'), note = ids.get('desktop-sit-note');
  const toggle = async open => { menu.open = open; await menu.emit('toggle'); };
  assert.equal(calls.length, 0);
  await toggle(false);
  assert.equal(calls.length, 0);
  if (scenario === 'failure') {
    replies.push(new Error('mock disconnected'));
    await toggle(true);
    assert.match(note.textContent, /菜单暂不可用/);
    assert.equal(levels.children.length, 0);
    await toggle(false);
  }
  replies.push(response(menuData));
  await toggle(true);
  assert.equal(calls.at(-1)[0], api);
  assert.equal(calls.at(-1)[1].method ?? 'GET', 'GET');
  assert.equal(name.textContent, row.name);
  assert.equal(name.children[0].tag, 'img');
  assert.equal(name.children[0].src, row.icon);
  // Deliberately non-ascending subset: fail if the UI makes up the full catalog.
  assert.deepEqual(levels.children.map(b => b.textContent), ['3 级', '1 级']);
  if (scenario === 'disabled') {
    assert.ok(levels.children.every(b => b.disabled));
    await levels.children[0].emit('click');
    assert.match(note.textContent, /未启用/);
    assert.equal(calls.length, 1);
  } else if (scenario === 'failure') {
    replies.push(response({ok: false, message: 'mock rejected'}, false));
    await levels.children[0].emit('click');
    assert.match(note.textContent, /提交未确认.*mock rejected/);
    assert.doesNotMatch(note.textContent, /已排队/);
    assert.ok(levels.children.every(b => !b.disabled));
  } else {
    assert.equal(scenario, 'levels');
    replies.push(response({ok: true, message: '测试意图已排队'}));
    await levels.children[0].emit('click');
    const [url, options] = calls.at(-1);
    assert.equal(url, api + '/play');
    assert.equal(options.method, 'POST');
    assert.equal(options.headers['Content-Type'], 'application/json');
    assert.deepEqual(JSON.parse(options.body), {name: row.en, ui_level: 3});
    assert.equal(note.textContent, '测试意图已排队');
    assert.equal(calls.length, 2);
  }
  assert.equal(replies.length, 0);
}
const scenario = process.argv[2];
run(scenario).then(() => console.log(scenario + ' OK')).catch(e => {
  console.error(e);
  process.exitCode = 1;
});
