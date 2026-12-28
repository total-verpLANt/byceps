'use strict';

const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

const read = (file) => fs.readFileSync(path.join(__dirname, file), 'utf8');
const SOURCE = read('../../byceps/static/behavior/lan_tournament_bracket.js');
const GV_SOURCE = read(
  '../../sites/genial-verplant/static/behavior/gv-bracket.js'
);

const STRINGS = {
  statusBye: 'Freilos',
  statusDefwin: 'Defwin',
  statusRandomDefwin: 'Zufalls-Defwin',
  statusDisqualified: 'Disqualifiziert',
  statusDisputed: 'Prüfung erforderlich',
  statusLocked: 'Gesperrt'
};

function load(strings = STRINGS) {
  const sandbox = {
    document: {
      addEventListener() {}, getElementById() { return null; },
      createElement(tagName) {
        return {
          tagName, style: {}, attributes: {},
          setAttribute(key, value) { this.attributes[key] = value; },
          getAttribute(key) { return this.attributes[key]; }
        };
      }
    },
    window: { addEventListener() {} }
  };
  vm.createContext(sandbox);
  vm.runInContext(SOURCE, sandbox);
  sandbox._ltStrings = { ...strings };
  return sandbox;
}

const side = (name, id, score = null) => ({
  name, participant_id: id, score
});

function raw(overrides = {}) {
  return {
    id: 'm', round: 0, match_order: 0, bracket: null, confirmed: true,
    contestants: [side('Alice', 'a'), side('Bob', 'b')],
    ruling: null, disputed: false, locked: false, winner_id: null,
    ...overrides
  };
}

function parse(sandbox, rows) {
  return sandbox.parseBracketData({ tournament: {}, matches: rows });
}

function render(sandbox, match, options = {}) {
  match.geom = { boxLeft: 0, boxTop: 0 };
  return sandbox.createMatchEl(match, {
    matchWidth: 240, padding: 8, rowGap: 4, labelHeight: 24,
    teamHeight: 28, fontScale: 1
  }, options, {});
}

function card(sandbox, row, options) {
  return render(sandbox, parse(sandbox, [row]).matchMap['R1 M1'], options);
}

const header = (el) => el.innerHTML.split('<div class="lt-team')[0];
const pills = (el) => [
  ...el.innerHTML.matchAll(/<span class="(lt-score-pill[^"]*)"[^>]*>([^<]*)</g)
].map((found) => [found[1], found[2]]);
const rows = (el) => [
  ...el.innerHTML.matchAll(/<div class="(lt-team(?: [^"]*)?)" /g)
].map((found) => found[1]);

for (const [ruling, word] of [
  ['defwin', 'Defwin'],
  ['random_defwin', 'Zufalls-Defwin'],
  ['disqualification', 'Disqualifiziert']
]) {
  test(`${ruling}: header word, a check mark and no score`, () => {
    const sandbox = load();
    const match = parse(sandbox, [raw({ ruling, winner_id: 'b' })])
      .matchMap['R1 M1'];
    assert.equal(match.winnerIndex, 2);
    assert.equal(match.isComplete, true);
    const el = render(sandbox, match);

    assert.ok(header(el).includes(`>${word}</span>`));
    assert.doesNotMatch(header(el), /Done|Bestätigt/);
    assert.ok(el.attributes['aria-label'].includes(`(${word})`));
    assert.deepEqual(pills(el), [
      ['lt-score-pill', ''],
      ['lt-score-pill lt-score-pill--check', '✓']
    ]);
    // The winner carries the mark, not the winner highlight.
    assert.deepEqual(rows(el), ['lt-team lt-team--beaten', 'lt-team']);
    assert.match(el.className, /\bmatch-ruled\b/);
    assert.match(el.className, /\bmatch-done\b/);
  });
}

test('a ruling without string table falls back to English', () => {
  const sandbox = load({});
  const el = card(sandbox, raw({ ruling: 'random_defwin', winner_id: 'a' }));
  assert.ok(header(el).includes('>Random defwin</span>'));
});

test('a ruled winner advances in placements', () => {
  const sandbox = load();
  const parsed = parse(sandbox, [raw({
    ruling: 'disqualification', winner_id: 'b'
  })]);
  sandbox._ltComputePlacements(parsed);
  const match = parsed.matchMap['R1 M1'];
  assert.equal(match.winnerEntrant.id, 'b');
  assert.equal(match.loserEntrant.id, 'a');
  assert.equal(match.topPlacement, 2);
  assert.equal(match.bottomPlacement, 1);
});

test('a disputed result keeps its scores and says it is under review', () => {
  const sandbox = load();
  const el = card(sandbox, raw({
    disputed: true,
    contestants: [side('Alice', 'a', 13), side('Bob', 'b', 9)]
  }));
  assert.ok(header(el).includes('>Prüfung erforderlich</span>'));
  assert.match(el.className, /\bmatch-disputed\b/);
  assert.doesNotMatch(el.className, /match-locked|match-ruled/);
  assert.deepEqual(pills(el).map((pill) => pill[1]), ['13', '9']);
  assert.deepEqual(rows(el), ['lt-team winner', 'lt-team']);
});

test('a locked match replaces the readiness badge', () => {
  const sandbox = load();
  const el = card(sandbox, raw({
    confirmed: false,
    locked: true,
    readiness: {
      supported: true, status: 'open', label: 'Gesperrt', ready_sides: []
    }
  }));
  assert.match(el.className, /\bmatch-locked\b/);
  assert.match(el.className, /\bmatch-open\b/);
  assert.match(
    header(el), /class="lt-match-readiness"[^>]*>Gesperrt<\/span>/
  );
  assert.doesNotMatch(header(el), /class="lt-match-status/);
  // The word is said once.
  assert.equal(el.attributes['aria-label'].match(/Gesperrt/g).length, 1);
  assert.equal(el.title.match(/Gesperrt/g).length, 1);
});

test('a locked match without readiness still says so', () => {
  const sandbox = load();
  const el = card(sandbox, raw({ confirmed: false, locked: true }));
  assert.ok(header(el).includes('>Gesperrt</span>'));
  assert.match(el.className, /\bmatch-locked\b/);
});

test('an ordinary match carries no flag', () => {
  const sandbox = load();
  const el = card(sandbox, raw({
    contestants: [side('Alice', 'a', 3), side('Bob', 'b', 1)]
  }));
  assert.doesNotMatch(el.className, /match-(ruled|disputed|locked)/);
  assert.deepEqual(pills(el).map((pill) => pill[1]), ['3', '1']);
});

test('a bye says Freilos, never the ruling word', () => {
  for (const [confirmed, key] of [[false, 'auto'], [true, 'done']]) {
    const sandbox = load();
    const el = card(sandbox, raw({
      confirmed, contestants: [side('Alice', 'a')]
    }));
    assert.equal(el.attributes['data-match-status'], key);
    assert.ok(header(el).includes('>Freilos</span>'));
    assert.doesNotMatch(el.innerHTML, /Defwin|DEFWIN/);
  }
});

test('the genial-verplant wording names the bye, not the ruling', () => {
  const window = {};
  vm.runInNewContext(GV_SOURCE, {
    AbortController,
    window,
    document: {
      getElementById: () => null,
      querySelector: () => null,
      querySelectorAll: () => [],
      addEventListener() {}
    }
  });
  const { strings } = window.ltBracketSettings;
  assert.equal(strings.statusBye, 'Freilos');
  assert.equal(strings.statusDefwin, undefined);
});
