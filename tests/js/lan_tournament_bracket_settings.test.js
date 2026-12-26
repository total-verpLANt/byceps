'use strict';

const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

const SOURCE = fs.readFileSync(path.join(
  __dirname, '../../byceps/static/behavior/lan_tournament_bracket.js'
), 'utf8');

function load() {
  const sandbox = {
    document: {
      addEventListener() {},
      getElementById(id) { return id === 'root' ? { clientWidth: 1000 } : null; },
      createElement(tagName) {
        return {
          tagName, style: {}, attributes: {},
          setAttribute(key, value) { this.attributes[key] = value; },
          getAttribute(key) { return this.attributes[key]; }
        };
      }
    },
    window: { innerWidth: 1440, addEventListener() {} }
  };
  vm.createContext(sandbox);
  vm.runInContext(SOURCE, sandbox);
  return sandbox;
}

const DIMS = {
  matchWidth: 240, padding: 8, rowGap: 4, labelHeight: 24,
  teamHeight: 28, fontScale: 1
};

function player(name, id) {
  return { name, participant_id: id, score: null };
}

function raw(id, bracket, round, order, extra) {
  return {
    id, bracket, round, match_order: order, confirmed: false,
    contestants: [], ...extra
  };
}

/** The match map of an instance, so the settings pass through its wiring. */
function matchMap(sandbox, matches, settings) {
  return sandbox.createBracketInstance({
    rootId: 'root', data: { tournament: {}, matches }, settings
  }).getMatchMap();
}

function render(sandbox, match, options) {
  match.geom = { boxLeft: 0, boxTop: 0 };
  return sandbox.createMatchEl(match, DIMS, options || {}, {});
}

function refText(el) {
  return /<span class="lt-match-ref-text">([^<]*)<\/span>/.exec(el.innerHTML)[1];
}

/** 8 players, double elimination, grand final without reset. */
function doubleElimination() {
  const matches = [];
  const add = (bracket, sizes) => sizes.forEach((size, round) => {
    for (let order = 0; order < size; order++) {
      matches.push(raw(`${bracket}${round}-${order}`, bracket, round, order));
    }
  });
  add('WB', [4, 2, 1]);
  add('LB', [2, 2, 1, 1]);
  add('GF', [1]);
  return matches;
}

test('defaults keep the label, the badges and the sizes', () => {
  const sandbox = load();
  const map = matchMap(sandbox, [raw('m', 'WB', 0, 0, {
    contestants: [player('Alice', 'a'), player('Bob', 'b')]
  })]);
  const el = render(sandbox, map['WB R1 M1']);

  assert.ok(refText(el).startsWith('WB R1 – '));
  assert.ok(!el.innerHTML.includes('lt-badge'));
  assert.ok(!el.innerHTML.includes('data-entrant'));
  const dims = sandbox.getFittedDims(1, [], {}, {}, { clientWidth: 1000 });
  assert.equal(dims.matchWidth, 300);
  assert.equal(dims.slotHeight, 68);
});

test('short codes count through the rounds of each bracket', () => {
  const sandbox = load();
  const map = matchMap(sandbox, doubleElimination(), { shortRefs: true });

  assert.deepEqual(
    Object.values(map).map((m) => m.shortRef),
    ['W1', 'W2', 'W3', 'W4', 'W5', 'W6', 'W7',
      'L1', 'L2', 'L3', 'L4', 'L5', 'L6', 'G1']
  );
  const el = render(sandbox, map['WB R2 M1']);
  assert.equal(refText(el), 'W5');
  assert.ok(el.title.startsWith('WB R2 – Game 1'));
  assert.ok(el.attributes['aria-label'].startsWith('WB R2 – Game 1'));
});

/** W5 (open) and W6 feed W7; `standing` already holds a place in W7. */
function finalWithFeeders(w6, standing) {
  const sandbox = load();
  const matches = doubleElimination().map((m) => {
    if (m.id === 'WB1-0') return { ...m, next_match_id: 'WB2-0' };
    if (m.id === 'WB1-1') return { ...m, next_match_id: 'WB2-0', ...w6 };
    if (m.id === 'WB2-0') return { ...m, contestants: standing };
    return m;
  });
  const map = matchMap(sandbox, matches, {
    shortRefs: true, inlineSources: true
  });
  return render(sandbox, map['WB R3 M1']).innerHTML;
}

const DONE = {
  confirmed: true,
  contestants: [
    { ...player('Carol', 'c'), score: 2 }, { ...player('Dan', 'd'), score: 0 }
  ]
};

function names(html) {
  return [...html.matchAll(/class="lt-team-text"[^>]*>([^<]*)</g)]
    .map((m) => m[1]);
}

test('open slots name their open feeders', () => {
  const html = finalWithFeeders(DONE, [player('Carol', 'c')]);

  assert.deepEqual(names(html), ['Carol', 'Winner W5']);
});

test('a complete feeder leaves the slot as TBD', () => {
  const html = finalWithFeeders(DONE, []);

  // W5 is the only open feeder; W6 is complete, so the second slot is TBD.
  assert.deepEqual(names(html), ['Winner W5', 'TBD']);
});

test('badges escape the letter and use the last hex digit of the ID', () => {
  const sandbox = load();
  const map = matchMap(sandbox, [raw('m', 'WB', 0, 0, {
    contestants: [player('<script>', 'id-0b'), player('bob', 'id-07')]
  })]);
  const html = render(sandbox, map['WB R1 M1'], { entrantBadges: true })
    .innerHTML;

  assert.ok(html.includes(
    '<span class="lt-badge" data-tone="3" aria-hidden="true">&lt;</span>'
  ));
  assert.ok(html.includes(
    '<span class="lt-badge" data-tone="7" aria-hidden="true">B</span>'
  ));
  assert.ok(html.includes('data-entrant="id-0b"'));

  const emoji = matchMap(sandbox, [raw('e', 'WB', 0, 0, {
    contestants: [player('🦊 Pack', 'id-01'), player('bob', 'id-02')]
  })]);
  assert.ok(render(sandbox, emoji['WB R1 M1'], { entrantBadges: true })
    .innerHTML.includes('aria-hidden="true">🦊</span>'));

  // Without a feeder an empty slot is a DEFWIN row, so wire one.
  const open = matchMap(sandbox, [
    raw('f', 'WB', 0, 0, { next_match_id: 'n' }),
    raw('n', 'WB', 1, 0)
  ])['WB R2 M1'];
  const openHtml = render(sandbox, open, { entrantBadges: true }).innerHTML;
  assert.ok(openHtml.includes(
    '<span class="lt-badge" aria-hidden="true">?</span>'
  ));
  assert.ok(!openHtml.includes('data-entrant'));
});

test('fixed sizes share the free width and respect the minimum', () => {
  const sandbox = load();
  const fixedDims = {
    desktop: { leftInset: 10, connectorGap: 40, minMatchWidth: 200 },
    mobile: { leftInset: 4, connectorGap: 20, minMatchWidth: 180 }
  };
  const fit = (columns, width) => sandbox.getFittedDims(
    columns, [], {}, { fixedDims }, { clientWidth: width }
  );

  // (1000 - 2 * 10 - 2 * 40) / 3
  assert.equal(fit(3, 1000).matchWidth, 300);
  assert.equal(fit(3, 500).matchWidth, 200);
  assert.equal(fit(1, 1000).matchWidth, 320);

  sandbox.window.innerWidth = 390;
  const mobile = fit(2, 350);
  assert.equal(mobile.mobile, true);
  assert.equal(mobile.matchWidth, 180);
  assert.equal(mobile.connectorGap, 20);
});

function labelOf(el) {
  return el.attributes['aria-label'];
}

test('a linked card is named by match, entrants and status', () => {
  const sandbox = load();
  const map = matchMap(sandbox, [raw('m', 'WB', 0, 0, {
    label_long: 'Winners, Round 1, Match 1',
    contestants: [player('Alice', 'a'), player('Bob', 'b')]
  })]);
  const match = map['WB R1 M1'];
  match.geom = { boxLeft: 0, boxTop: 0 };
  const el = sandbox.createMatchEl(match, DIMS, {}, { m: '/m' });

  assert.equal(el.href, '/m');
  assert.equal(labelOf(el), 'Winners, Round 1, Match 1: Alice vs Bob (Open)');
});

test('plain names leave out the hover card and the title duplicates', () => {
  const sandbox = load();
  const map = matchMap(sandbox, [raw('m', 'WB', 0, 0, {
    contestants: [player('Alice', 'a'), player('Bob', 'b')]
  })]);
  const hoverData = { seats: { a: 'D-11' }, team_members: {} };
  const plain = render(sandbox, map['WB R1 M1'], { hoverData, plainNames: true });
  const usual = render(sandbox, map['WB R1 M1'], { hoverData });

  assert.ok(usual.innerHTML.includes('lt-hover-card'));
  assert.ok(!plain.innerHTML.includes('lt-hover-card'));
  assert.ok(!/class="lt-team-text"[^>]*title=/.test(plain.innerHTML));
  assert.equal(plain.title, undefined);
});

/** Five entrants: only one first-round match of the winners has a loser. */
function fiveEntrants() {
  const sizes = { '0-0': 1, '0-1': 2, '0-2': 1, '0-3': 1 };
  return doubleElimination().map((m) => {
    const [round, order] = m.id.slice(2).split('-').map(Number);
    if (m.bracket === 'WB' && round === 0) {
      return {
        ...m,
        next_match_id: `WB1-${order >> 1}`,
        loser_next_match_id: `LB0-${order >> 1}`,
        contestants: [player('A', `a${order}`), player('B', `b${order}`)]
          .slice(0, sizes[`${round}-${order}`])
      };
    }
    if (m.bracket === 'LB' && round === 0) {
      return { ...m, next_match_id: `LB1-${order}` };
    }
    return m;
  });
}

test('a losers match fed by byes only is void', () => {
  const sandbox = load();
  const map = matchMap(sandbox, fiveEntrants(), { voidLosers: true });

  assert.equal(map['LB R1 M1'].isVoid, undefined);
  assert.equal(map['LB R1 M2'].isVoid, true);
  const el = render(sandbox, map['LB R1 M2']);
  assert.equal(el.attributes['data-match-status'], 'void');
  assert.deepEqual(names(el.innerHTML), ['–', '–']);

  const usual = matchMap(sandbox, fiveEntrants());
  assert.equal(usual['LB R1 M2'].isVoid, undefined);
});

test('double elimination rounds are named or keep the data round', () => {
  const sandbox = load();
  const titles = (settings) => {
    const data = { tournament: {}, matches: doubleElimination() };
    const parsed = sandbox.parseBracketData(data, settings);
    return [...parsed.winnerRounds, ...parsed.loserRounds].map((r) => r.title);
  };

  assert.deepEqual(titles({ namedDoubleRounds: true }), [
    'Quarterfinal', 'Semifinal', 'Winners Final', 'Grand Final',
    'Round 1', 'Round 2', 'Round 3', 'Losers Final'
  ]);
  assert.equal(titles()[0], 'Round 1');
});

test('an unplayed match of a finished tournament is neutral', () => {
  const sandbox = load();
  const matches = [raw('p', 'P3', 1, 0, {
    contestants: [player('Alice', 'a'), player('Bob', 'b')]
  })];
  const status = (tournament, settings) => {
    const map = sandbox.createBracketInstance({
      rootId: 'root', data: { tournament, matches }, settings
    }).getMatchMap();
    return render(sandbox, map['P3 M1']).attributes['data-match-status'];
  };
  const neutral = { neutralUnplayed: true };

  assert.equal(status({ status: 'COMPLETED' }, neutral), 'unplayed');
  assert.equal(status({ status: 'ONGOING' }, neutral), 'open');
  assert.equal(status({ status: 'COMPLETED' }), 'open');
});

test('a confirmed bye stays a bye under a bye text', () => {
  const sandbox = load();
  const matches = [raw('m', 'WB', 0, 0, {
    confirmed: true, contestants: [player('Alice', 'a')]
  })];
  const card = (settings) => render(
    sandbox, matchMap(sandbox, matches, settings)['WB R1 M1'],
    settings
  );

  const bye = card({ byeText: 'Bye' });
  assert.equal(bye.attributes['data-match-status'], 'auto');
  assert.ok(bye.innerHTML.includes('Bye</span>'));
  assert.equal(card().attributes['data-match-status'], 'done');
});

test('a finished match of the finals shows medals in place of badges', () => {
  const sandbox = load();
  const map = matchMap(sandbox, [raw('m', 'WB', 0, 0, DONE)]);
  const match = map['WB R1 M1'];
  Object.assign(match, {
    topPlacement: 1, bottomPlacement: 2, trophyMatch: true
  });
  const html = render(sandbox, match, { entrantBadges: true, medals: true })
    .innerHTML;

  assert.ok(html.includes('data-place="1"'));
  assert.ok(html.includes('data-place="2"'));
  assert.ok(!html.includes('lt-trophy-icon'));
  assert.ok(html.includes('data-entrant="c"'));
});
