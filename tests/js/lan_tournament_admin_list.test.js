'use strict';

const test = require('node:test');
const assert = require('node:assert');
const {readFileSync} = require('node:fs');
const vm = require('node:vm');

const List = require('../../byceps/static/behavior/lan_tournament_admin_list.js');

function row(position, name, status, start, utilisation) {
  return {position, name, status, start, utilisation};
}

const ROWS = [
  row(0, 'Trackmania', 'ONGOING', '2026-10-10T16:00:00Z', '0.5625'),
  row(1, 'blobby Volley', 'COMPLETED', '', '0.7500'),
  row(2, 'Counter-Strike 2', 'ONGOING', '2026-10-09T14:00:00Z', ''),
  row(3, 'Anno 10', 'DRAFT', '2026-10-10T11:00:00Z', '1.0000'),
  row(4, 'Anno 9', 'DRAFT', '2026-10-10T11:00:00Z', '0.0000'),
];

const positions = (rows) => rows.map((r) => r.position);
const found = (query) => positions(ROWS.filter((r) => List.matches(r, query)));

test('filters by text, ignoring case and outer spaces', () => {
  assert.deepStrictEqual(found({text: '  BLOB ', status: ''}), [1]);
  assert.deepStrictEqual(found({text: 'anno', status: ''}), [3, 4]);
  assert.deepStrictEqual(found({text: 'quake', status: ''}), []);
});

test('filters by status, combined with text', () => {
  assert.deepStrictEqual(found({text: '', status: 'ONGOING'}), [0, 2]);
  assert.deepStrictEqual(found({text: 'track', status: 'ONGOING'}), [0]);
  assert.deepStrictEqual(found({text: 'track', status: 'DRAFT'}), []);
});

test('sorts by start time, ties by position, no start last', () => {
  assert.deepStrictEqual(
    positions(List.sortRows(ROWS, 'start')), [2, 3, 4, 0, 1]);
});

test('sorts by name, reading numbers as numbers', () => {
  assert.deepStrictEqual(
    positions(List.sortRows(ROWS, 'name')), [4, 3, 1, 2, 0]);
});

test('sorts by utilisation, fullest first, unlimited last', () => {
  assert.deepStrictEqual(
    positions(List.sortRows(ROWS, 'utilisation')), [3, 1, 0, 4, 2]);
});

test('standard order restores the complete stored order', () => {
  const shuffled = List.sortRows(ROWS, 'name');

  assert.deepStrictEqual(
    positions(List.sortRows(shuffled, 'standard')), [0, 1, 2, 3, 4]);
});

test('sorting and filtering leave the given rows alone', () => {
  const rows = ROWS.slice();
  List.sortRows(rows, 'name');

  assert.deepStrictEqual(positions(rows), [0, 1, 2, 3, 4]);
});

test('dragging works for the unfiltered standard order only', () => {
  const plain = {order: 'standard', text: '', status: '', category: ''};

  assert.strictEqual(List.isDragAllowed(plain), true);
  assert.strictEqual(List.isDragAllowed({...plain, text: '  '}), true);
  for (const change of [
    {order: 'start'},
    {order: 'name'},
    {order: 'utilisation'},
    {text: 'a'},
    {status: 'DRAFT'},
    {category: 'MAIN'},
  ]) {
    assert.strictEqual(
      List.isDragAllowed({...plain, ...change}), false,
      JSON.stringify(change));
  }
});

test('writes the count line', () => {
  assert.strictEqual(
    List.countText('{shown} von {total} Turnieren', 4, 8),
    '4 von 8 Turnieren');
});

test('the drag script stands still while the list is locked', () => {
  let locked = false;
  let options = null;
  const context = {
    document: {
      querySelectorAll: () => [{}],
      querySelector: (selector) => selector === '[data-list-root]'
        ? {hasAttribute: () => locked}
        : {getAttribute: () => '/sort'},
    },
    Sortable: {create: (group, given) => { options = given; }},
  };
  vm.runInNewContext(
    readFileSync('byceps/static/behavior/lan_tournament_sort.js', 'utf8'),
    context);

  assert.strictEqual(options.filter(), false);
  locked = true;
  assert.strictEqual(options.filter(), true);
  assert.strictEqual(
    options.onMove({related: {hasAttribute: () => false}}), false);
});

// The page as far as `init()` and the drag script need it.
function fakeListPage(names, {statuses = [], numbers = []} = {}) {
  const posted = [];
  const listeners = {};
  const windowListeners = {};
  let drag = null;
  const node = (attributes = {}) => ({
    attributes,
    hidden: false,
    getAttribute(name) {
      return name in this.attributes ? this.attributes[name] : null;
    },
    hasAttribute(name) { return name in this.attributes; },
    setAttribute(name, value) { this.attributes[name] = String(value); },
    removeAttribute(name) { delete this.attributes[name]; },
    toggleAttribute(name, on) {
      if (on) { this.attributes[name] = ''; } else { delete this.attributes[name]; }
    },
    addEventListener() {},
    querySelector: () => null,
    querySelectorAll: () => [],
    classList: {toggle() {}},
  });
  const body = node();
  body.rows = names.map((name, index) => {
    const element = node({
      'data-tournament-id': name, 'data-name': name, 'data-position': index,
      'data-status': statuses[index],
    });
    element.parentNode = body;
    return element;
  });
  body.appendChild = (element) => {
    body.rows.splice(body.rows.indexOf(element), 1);
    body.rows.push(element);
  };
  body.querySelectorAll = () => body.rows.slice();
  const groupCount = node();
  body.querySelector = (selector) =>
    selector === '.lt-admin-list__category small' ? groupCount : null;
  const buttons = numbers.map((value) => Object.assign(
    node({'data-list-number': value}), {
      disabled: true,
      addEventListener(type, listener) { this[type] = listener; },
    }));

  const control = (value) => Object.assign(node(), {
    value,
    addEventListener(type, listener) { listeners[this.key] = listener; },
  });
  const search = Object.assign(control(''), {key: 'search'});
  const parts = {
    '[data-list-pane]': node(),
    '[data-list-controls]': node(),
    '[data-list-search]': search,
    '[data-list-status]': Object.assign(control(''), {key: 'status'}),
    '[data-list-sort]': Object.assign(control('standard'), {key: 'sort'}),
    '[data-list-foot]': node({'data-template': '{shown}/{total}'}),
    '[data-list-no-match]': node(),
  };
  const root = node({'data-list-category': ''});
  root.querySelector = (selector) =>
    selector === '.lt-admin-list__row--selected'
      ? body.rows.find((r) => r.attributes['data-name'] === names[0])
      : parts[selector] || null;
  root.querySelectorAll = (selector) =>
    selector === 'tbody[data-tournament-group]' ? [body] : body.rows.slice();
  const page = node();
  page.querySelector = (selector) =>
    selector === '[data-list-root]' ? root : null;
  page.querySelectorAll = (selector) =>
    selector === '[data-list-number]' ? buttons : [];

  const context = {
    module: {exports: {}},
    document: {
      querySelector: (selector) => ({
        '.lt-admin-list': page,
        '[data-list-root]': root,
        'script[data-sort-url]': node({'data-sort-url': '/sort'}),
      })[selector] || null,
      querySelectorAll: () => [body],
    },
    window: {
      addEventListener(type, listener) { windowListeners[type] = listener; },
    },
    Sortable: {create: (group, options) => { drag = options; return {option() {}}; }},
    fetch: (url, options) => {
      posted.push(JSON.parse(options.body).tournament_ids);
      return Promise.resolve({ok: true});
    },
  };
  for (const script of ['admin_list', 'sort']) {
    context.module = script === 'admin_list' ? {exports: {}} : undefined;
    vm.runInNewContext(
      readFileSync(`byceps/static/behavior/lan_tournament_${script}.js`, 'utf8'),
      context);
    if (script === 'admin_list') {
      context.module.exports.init();
    }
  }

  return {
    posted,
    buttons,
    status: parts['[data-list-status]'],
    groupCount: () => groupCount.textContent,
    pressed: () => buttons.map((b) => b.attributes['aria-pressed']),
    visible: () => body.rows.filter((r) => !r.hidden)
      .map((r) => r.attributes['data-name']),
    choose(value) {
      parts['[data-list-status]'].value = value;
      listeners.status();
    },
    comeBack(value) {
      parts['[data-list-status]'].value = value;
      windowListeners.pageshow();
    },
    order: () => body.rows.map((r) => r.attributes['data-name']),
    search(text) {
      search.value = text;
      listeners.search();
    },
    dragBelow(name, target) {
      const moved = body.rows.find((r) => r.attributes['data-name'] === name);
      body.rows.splice(body.rows.indexOf(moved), 1);
      const at = body.rows.findIndex(
        (r) => r.attributes['data-name'] === target);
      body.rows.splice(at + 1, 0, moved);
      drag.onEnd();
    },
  };
}

test('a dragged order survives a search and a second drag', () => {
  const list = fakeListPage(['Alpha', 'Bravo', 'Charlie', 'Delta', 'Echo']);

  list.dragBelow('Alpha', 'Charlie');
  list.search('a');
  list.search('');

  assert.deepStrictEqual(
    list.order(), ['Bravo', 'Charlie', 'Alpha', 'Delta', 'Echo']);

  list.dragBelow('Delta', 'Echo');

  assert.deepStrictEqual(
    list.posted.at(-1), ['Bravo', 'Charlie', 'Alpha', 'Echo', 'Delta']);
});

// The numbers "Tournaments", DRAFT and ONGOING above a list of two.
function fakeNumbersPage() {
  return fakeListPage(['Alpha', 'Bravo'], {
    statuses: ['DRAFT', 'ONGOING'], numbers: ['', 'DRAFT', 'ONGOING'],
  });
}

test('a number sets the status filter and is marked', () => {
  const list = fakeNumbersPage();

  assert.deepStrictEqual(list.buttons.map((b) => b.disabled),
    [false, false, false]);
  assert.deepStrictEqual(list.pressed(), ['true', 'false', 'false']);

  list.buttons[1].click();

  assert.strictEqual(list.status.value, 'DRAFT');
  assert.deepStrictEqual(list.visible(), ['Alpha']);
  assert.deepStrictEqual(list.pressed(), ['false', 'true', 'false']);
});

test('the active number clears the filter', () => {
  const list = fakeNumbersPage();

  list.buttons[1].click();
  list.buttons[1].click();

  assert.strictEqual(list.status.value, '');
  assert.deepStrictEqual(list.visible(), ['Alpha', 'Bravo']);
  assert.deepStrictEqual(list.pressed(), ['true', 'false', 'false']);
});

test('the group heading counts the shown rows', () => {
  const list = fakeNumbersPage();
  assert.strictEqual(list.groupCount(), 2);

  list.buttons[1].click();
  assert.strictEqual(list.groupCount(), 1);

  list.buttons[1].click();
  list.search('Alpha');
  assert.strictEqual(list.groupCount(), 1);

  list.search('');
  assert.strictEqual(list.groupCount(), 2);
});

test('a status restored on the way back filters again', () => {
  const list = fakeNumbersPage();

  list.comeBack('DRAFT');

  assert.deepStrictEqual(list.visible(), ['Alpha']);
  assert.deepStrictEqual(list.pressed(), ['false', 'true', 'false']);
});

test('changing the select marks the matching number', () => {
  const list = fakeNumbersPage();

  list.choose('DRAFT');
  assert.deepStrictEqual(list.pressed(), ['false', 'true', 'false']);

  list.choose('COMPLETED');
  assert.deepStrictEqual(list.pressed(), ['false', 'false', 'false']);
});

// A page with one button that opens the import dialog, as far as `init()`.
function fakeDialogPage() {
  const listeners = {};
  const focused = [];
  const submitted = [];
  const frames = [];
  const element = (parts = {}) => Object.assign({
    getAttribute: () => null,
    hasAttribute: () => false,
    addEventListener() {},
    querySelector: () => null,
    querySelectorAll: () => [],
    closest: () => null,
  }, parts);

  const file = element({
    value: 'old.json',
    hasAttribute: (name) => name === 'data-list-import-file',
  });
  file.form = {submit: () => submitted.push(file.value)};
  const close = element({focus: () => focused.push('close')});
  const dialog = element({
    showModal() {},
    querySelector: (selector) => ({
      '.lt-admin-list__close': close,
      '[data-list-import-file]': file,
    })[selector] || null,
  });
  const opener = element({
    getAttribute: (name) => name === 'data-list-open' ? 'import' : null,
  });
  opener.closest = (selector) =>
    selector === '[data-list-open], [data-list-duplicate]' ? opener : null;
  const page = element({
    addEventListener(type, listener) {
      listeners[type] = listeners[type] || [];
      listeners[type].push(listener);
    },
    querySelector: (selector) =>
      selector === '[data-list-box="import"]' ? dialog : null,
  });
  const context = {
    module: {exports: {}},
    document: {querySelector: () => page},
    requestAnimationFrame: (callback) => frames.push(callback),
    setTimeout,
  };
  vm.runInNewContext(
    readFileSync('byceps/static/behavior/lan_tournament_admin_list.js', 'utf8'),
    context);
  context.module.exports.init();

  const fire = (type, event) => listeners[type].forEach((l) => l(event));
  return {
    file,
    focused,
    submitted,
    open(modifiers = {}) {
      let prevented = false;
      fire('click', Object.assign({
        button: 0, target: opener,
        preventDefault() { prevented = true; },
      }, modifiers));
      frames.splice(0).forEach((frame) => frame());
      return prevented;
    },
    choose(name) {
      file.value = name;
      fire('change', {target: file});
    },
  };
}

test('a dialog opens with the focus on its close button', () => {
  const page = fakeDialogPage();

  assert.strictEqual(page.open(), true);
  assert.deepStrictEqual(page.focused, ['close']);
  assert.strictEqual(page.file.value, '');
});

test('a modified click keeps the link of the import page', () => {
  const page = fakeDialogPage();

  assert.strictEqual(page.open({ctrlKey: true}), false);
  assert.deepStrictEqual(page.focused, []);
});

test('a chosen file is sent at once, an emptied field is not', () => {
  const page = fakeDialogPage();

  page.choose('');
  page.choose('cup.json');

  assert.deepStrictEqual(page.submitted, ['cup.json']);
});

// The pane link and the participation dialog, as far as `init()`.
function fakeParticipationPage(
  {status = 200, answer = 'T1', postStatus = 200} = {}
) {
  const listeners = {};
  const documentListeners = {};
  const timers = [];
  const server = {html: 'one of three'};
  const typed = {value: '', defaultValue: ''};
  const newer = {hidden: true};
  const calls = {
    fetched: [], shown: 0, assigned: [], focused: [], slot: null,
    notes: [], posted: [],
  };
  const frames = [];
  const element = (parts = {}) => Object.assign({
    getAttribute: () => null,
    hasAttribute: () => false,
    addEventListener() {},
    querySelector: () => null,
    querySelectorAll: () => [],
    closest: () => null,
  }, parts);

  const link = element({
    href: '/participants',
    getAttribute: (name) => ({
      'data-list-participation': 'T1',
      'data-fragment-url': '/participation',
    })[name] || null,
  });
  link.closest = (selector) =>
    selector === '[data-list-participation]' ? link : null;
  const slot = element({replaceChildren: (node) => { calls.slot = node; }});
  const messages = element({appendChild: (note) => calls.notes.push(note)});
  const counted = {textContent: '1 of 2'};
  const line = {textContent: '0 of 2'};
  const form = {getAttribute: () => '/check-in'};
  const input = element({
    id: 'box-1', form, disabled: false,
    hasAttribute: (name) => name === 'data-list-check-in',
    focus: () => calls.focused.push('box'),
  });
  const close = element({focus: () => calls.focused.push('close')});
  const dialog = element({
    open: false,
    showModal() { this.open = true; calls.shown++; },
    querySelector: (selector) => ({
      '[data-list-participation-newer]': newer,
      '[data-list-participation-slot]': slot,
      '[data-list-participation-messages]': messages,
      '[data-list-check-in-count] b': counted,
      '#box-1': input,
      '.lt-admin-list__close': close,
    })[selector] || null,
    querySelectorAll: (selector) =>
      selector === 'input[type="text"]' ? [typed] : [input],
  });
  const page = element({
    addEventListener(type, listener) {
      listeners[type] = listeners[type] || [];
      listeners[type].push(listener);
    },
    querySelector: (selector) => ({
      '[data-list-participation-dialog]': dialog,
      '[data-list-participation]': link,
      '[data-list-check-in-line] b': line,
    })[selector] || null,
  });
  const body = element({getAttribute: () => answer});
  const context = {
    module: {exports: {}},
    document: {
      querySelector: () => page,
      importNode: (node) => node,
      addEventListener: (type, listener) => {
        documentListeners[type] = listener;
      },
    },
    window: {location: {assign: (href) => calls.assigned.push(href)}},
    fetch: (url, options) => {
      calls.fetched.push(url);
      const code = options.method === 'POST' ? postStatus : status;
      if (options.method === 'POST') {
        calls.posted.push(options.body);
      }
      return Promise.resolve({
        ok: code === 200, status: code,
        text: () => Promise.resolve(server.html),
      });
    },
    FormData: class {},
    URLSearchParams: class {},
    DOMParser: class {
      parseFromString() {
        return {
          querySelector: () => answer === null ? null : body,
          querySelectorAll: () => [element()],
        };
      }
    },
    requestAnimationFrame: (callback) => frames.push(callback),
    setTimeout: (callback, delay) => timers.push({callback, delay}),
    clearTimeout: (id) => {
      if (id) {
        timers[id - 1] = null;
      }
    },
  };
  vm.runInNewContext(
    readFileSync('byceps/static/behavior/lan_tournament_admin_list.js', 'utf8'),
    context);
  context.module.exports.init();

  const settle = async () => {
    for (let i = 0; i < 3; i++) {
      await new Promise((resolve) => setImmediate(resolve));
    }
  };

  return {
    calls,
    server,
    typed,
    newer,
    dialog,
    pending: () => timers.filter(Boolean),
    async expire() {
      const due = timers.splice(0).filter(Boolean);
      due.forEach((timer) => timer.callback());
      await settle();
    },
    async comeBack() {
      documentListeners.visibilitychange();
      await settle();
    },
    hide(hidden) { context.document.hidden = hidden; },
    body,
    input,
    line,
    async tick() {
      listeners.change.forEach((listener) => listener({target: input}));
      for (let i = 0; i < 3; i++) {
        await new Promise((resolve) => setImmediate(resolve));
      }
    },
    async click(modifiers = {}) {
      let prevented = false;
      listeners.click.forEach((listener) => listener(Object.assign({
        button: 0, target: link,
        preventDefault() { prevented = true; },
      }, modifiers)));
      await new Promise((resolve) => setImmediate(resolve));
      frames.splice(0).forEach((frame) => frame());
      return prevented;
    },
  };
}

test('the participation link opens the fetched dialog', async () => {
  const page = fakeParticipationPage();

  assert.strictEqual(await page.click(), true);
  assert.deepStrictEqual(page.calls.fetched, ['/participation']);
  assert.strictEqual(page.calls.slot, page.body);
  assert.strictEqual(page.calls.shown, 1);
  assert.deepStrictEqual(page.calls.focused, ['close']);
  assert.deepStrictEqual(page.calls.assigned, []);
});

test('a failed participation load goes to the participants page', async () => {
  for (const options of [{status: 500}, {answer: null}, {answer: 'T2'}]) {
    const page = fakeParticipationPage(options);

    await page.click();

    assert.deepStrictEqual(
      page.calls.assigned, ['/participants'], JSON.stringify(options));
    assert.strictEqual(page.calls.shown, 0);
  }
});

test('a modified click keeps the participants link', async () => {
  for (const modifiers of [
    {ctrlKey: true}, {metaKey: true}, {shiftKey: true}, {altKey: true},
    {button: 1},
  ]) {
    const page = fakeParticipationPage();

    assert.strictEqual(await page.click(modifiers), false);
    assert.deepStrictEqual(page.calls.fetched, []);
  }
});

test('a check box posts its form and reloads the dialog', async () => {
  const page = fakeParticipationPage();

  await page.tick();

  assert.deepStrictEqual(
    page.calls.fetched, ['/check-in', '/participation']);
  assert.strictEqual(page.calls.posted.length, 1);
  assert.strictEqual(page.input.disabled, true);
  assert.strictEqual(page.calls.slot, page.body);
  assert.strictEqual(page.calls.notes.length, 1);
  assert.strictEqual(page.line.textContent, '1 of 2');
  assert.deepStrictEqual(page.calls.focused, ['box']);
  assert.deepStrictEqual(page.calls.assigned, []);
});

test('a failed check-in goes to the participants page', async () => {
  const page = fakeParticipationPage({postStatus: 500});

  await page.tick();

  assert.deepStrictEqual(page.calls.assigned, ['/participants']);
  assert.strictEqual(page.calls.slot, null);
});

const Schedule =
  require('../../byceps/static/behavior/lan_tournament_schedule.js');

const DOUBLE = {
  game_format: 'ONE_V_ONE', elimination_mode: 'DOUBLE_ELIMINATION',
};

test('the double elimination slider starts at four', () => {
  assert.deepStrictEqual(
    List.sliderRange(Schedule, DOUBLE, 16), {min: 4, tooFew: false});
  assert.deepStrictEqual(
    List.sliderRange(Schedule, DOUBLE, 4), {min: 4, tooFew: false});
});

test('a maximum below four has no double elimination plan', () => {
  assert.deepStrictEqual(
    List.sliderRange(Schedule, DOUBLE, 3), {min: 2, tooFew: true});
});

test('other modes start at two', () => {
  const single = {...DOUBLE, elimination_mode: 'SINGLE_ELIMINATION'};

  assert.deepStrictEqual(
    List.sliderRange(Schedule, single, 3), {min: 2, tooFew: false});
});

test('an open dialog is loaded anew on return and after a while', async () => {
  for (const trigger of ['comeBack', 'expire']) {
    const page = fakeParticipationPage();
    await page.click();
    assert.ok(page.pending()[0].delay >= 30000, 'no tight polling');

    page.server.html = 'two of three';
    page.calls.slot = null;
    page.line.textContent = '0 of 2';
    await page[trigger]();

    assert.strictEqual(page.calls.slot, page.body, trigger);
    assert.strictEqual(page.line.textContent, '1 of 2', trigger);
    assert.strictEqual(page.newer.hidden, true, trigger);
    assert.strictEqual(page.pending().length, 1, trigger);
  }
});

test('typed input is kept and a newer state is only offered', async () => {
  const page = fakeParticipationPage();
  await page.click();
  page.typed.value = 'Test_User_6';
  page.calls.slot = null;

  await page.comeBack();
  assert.strictEqual(page.newer.hidden, true, 'nothing changed');

  page.server.html = 'two of three';
  await page.comeBack();

  assert.strictEqual(page.calls.slot, null);
  assert.strictEqual(page.newer.hidden, false);
});

test('a hidden tab or a closed dialog fetches nothing', async () => {
  const page = fakeParticipationPage();
  await page.click();

  page.hide(true);
  await page.comeBack();
  assert.strictEqual(page.calls.fetched.length, 1);

  page.hide(false);
  page.dialog.open = false;
  await page.expire();
  assert.strictEqual(page.calls.fetched.length, 1);
  assert.strictEqual(page.pending().length, 0);
});

// Two tournaments with their rows and one pane, as far as `init()`. Every
// pane request stays open until the test answers it.
function fakePanePage() {
  const listeners = {};
  const requests = [];
  const history = [];
  let selected = 'Alpha';
  const node = (attributes = {}) => ({
    attributes,
    hidden: false,
    getAttribute(name) {
      return name in this.attributes ? this.attributes[name] : null;
    },
    hasAttribute(name) { return name in this.attributes; },
    setAttribute(name, value) { this.attributes[name] = String(value); },
    removeAttribute(name) { delete this.attributes[name]; },
    toggleAttribute(name, on) {
      if (on) {
        this.attributes[name] = '';
      } else {
        delete this.attributes[name];
      }
    },
    addEventListener() {},
    querySelector: () => null,
    querySelectorAll: () => [],
    classList: {toggle() {}},
    closest: () => null,
  });

  const body = node();
  body.rows = ['Alpha', 'Bravo'].map((name, index) => {
    const element = node({
      'data-tournament-id': name, 'data-name': name, 'data-position': index,
    });
    const link = node({'data-pane-url': `/pane/${name}`});
    link.href = `/list/${name}`;
    element.parentNode = body;
    element.querySelector = () => link;
    element.classList = {
      toggle(className, on) {
        if (on) {
          selected = name;
        }
      },
    };
    return element;
  });
  body.appendChild = (element) => {
    body.rows.splice(body.rows.indexOf(element), 1);
    body.rows.push(element);
  };
  body.querySelectorAll = () => body.rows.slice();

  const control = (value, key) => Object.assign(node(), {
    value,
    addEventListener(type, listener) { listeners[key] = listener; },
  });
  const search = control('', 'search');
  const pane = node();
  pane.shown = 'Alpha';
  pane.replaceChildren = (detail) => { pane.shown = detail.id; };
  const errorLink = {href: ''};
  const error = Object.assign(node(), {querySelector: () => errorLink});
  error.hidden = true;
  const parts = {
    '[data-list-pane]': pane,
    '[data-list-pane-error]': error,
    '[data-list-controls]': node(),
    '[data-list-search]': search,
    '[data-list-status]': control('', 'status'),
    '[data-list-sort]': control('standard', 'sort'),
    '[data-list-foot]': node({'data-template': '{shown}/{total}'}),
  };
  const root = node({'data-list-category': ''});
  root.querySelector = (selector) =>
    selector === '.lt-admin-list__row--selected'
      ? body.rows.find((r) => r.attributes['data-name'] === selected)
      : parts[selector] || null;
  root.querySelectorAll = (selector) =>
    selector === 'tbody[data-tournament-group]' ? [body] : body.rows.slice();
  const page = node();
  page.querySelector = (selector) =>
    selector === '[data-list-root]' ? root : null;

  const context = {
    module: {exports: {}},
    document: {querySelector: () => page, importNode: (given) => given},
    window: {addEventListener() {}},
    history: {replaceState: (state, title, href) => history.push(href)},
    DOMParser: class {
      parseFromString(id) {
        return {querySelector: () => ({id, getAttribute: () => id})};
      }
    },
    fetch: (url) => new Promise((resolve, reject) => requests.push({
      url,
      answer: () => resolve({
        ok: true, text: () => Promise.resolve(url.split('/').pop()),
      }),
      fail: () => reject(new Error('offline')),
    })),
  };
  vm.runInNewContext(
    readFileSync('byceps/static/behavior/lan_tournament_admin_list.js', 'utf8'),
    context);
  context.module.exports.init();

  return {
    pane,
    error,
    errorLink,
    history,
    requests,
    search(text) {
      search.value = text;
      listeners.search();
    },
    async tick() {
      for (let i = 0; i < 3; i++) {
        await new Promise((resolve) => setImmediate(resolve));
      }
    },
  };
}

test('the old pane is inert while the next one loads', async () => {
  const page = fakePanePage();

  page.search('Bravo');

  assert.strictEqual(page.pane.shown, 'Alpha');
  assert.strictEqual(page.pane.hasAttribute('inert'), true);

  page.requests[0].answer();
  await page.tick();

  assert.strictEqual(page.pane.shown, 'Bravo');
  assert.strictEqual(page.pane.hasAttribute('inert'), false);
});

test('a late reply for a filtered-away row changes nothing', async () => {
  const page = fakePanePage();

  page.search('Bravo');
  page.search('Alpha');
  page.requests[0].answer();
  await page.tick();

  assert.strictEqual(page.pane.shown, 'Alpha');
  assert.strictEqual(page.pane.hasAttribute('inert'), false);
  assert.deepStrictEqual(page.history, []);
});

test('a failed load hides the pane and links to the row', async () => {
  const page = fakePanePage();

  page.search('Bravo');
  page.requests[0].fail();
  await page.tick();

  assert.strictEqual(page.pane.hidden, true);
  assert.strictEqual(page.error.hidden, false);
  assert.strictEqual(page.errorLink.href, '/list/Bravo');
});
