// Run with: node --test tests/js/lan_tournament_bracket_three.test.js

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
    document: {addEventListener() {}, getElementById() { return null; }},
    window: {addEventListener() {}},
  };
  vm.createContext(sandbox);
  vm.runInContext(SOURCE, sandbox);
  return sandbox;
}

const side = (name, score) => ({name, participant_id: name, score});

function bracketOfThree(finalLoserTarget, playLast) {
  const match = (id, round, order, contestants, more) => ({
    id, round, match_order: order, contestants, confirmed: true,
    incoming_feed_count: 0, next_match_id: null, loser_next_match_id: null,
    ...more,
  });
  return {
    tournament: {elimination_mode: 'SINGLE_ELIMINATION'},
    matches: [
      match('bye', 0, 0, [side('A', null)], {next_match_id: 'f'}),
      match('g1', 0, 1, [side('B', 3), side('C', 1)], {
        next_match_id: 'f', loser_next_match_id: 'p3',
      }),
      match('f', 1, 0, [side('A', 3), side('B', 0)], {
        loser_next_match_id: finalLoserTarget, incoming_feed_count: 2,
      }),
      match('p3', 1, 0, [
        side('C', playLast ? 4 : null), side('B', playLast ? 2 : null),
      ], {bracket: 'P3', incoming_feed_count: 2, confirmed: playLast}),
    ],
  };
}

function placed(finalLoserTarget, playLast) {
  const sandbox = load();
  const parsed = sandbox.parseBracketData(
    bracketOfThree(finalLoserTarget, playLast)
  );
  sandbox._ltComputePlacements(parsed);
  const ranks = {};
  for (const m of Object.values(parsed.matchMap)) {
    for (const [slot, rank] of [
      [m.topResolved, m.topPlacement], [m.bottomResolved, m.bottomPlacement],
    ]) {
      if (rank) ranks[slot.entrant.name || slot.entrant.label] = rank;
    }
  }
  return {parsed, ranks, decides: sandbox._ltDecidesSecondPlace(parsed)};
}

test('the last game gives ranks 2 and 3, the final only rank 1', () => {
  const open = placed('p3', false);
  assert.equal(open.decides, true);
  assert.deepEqual(open.ranks, {A: 1});
  assert.deepEqual(placed('p3', true).ranks, {A: 1, C: 2, B: 3});
});

test('both losers are named as the sources of the last game', () => {
  const {parsed} = placed('p3', false);
  const last = parsed.matchMap['P3 M1'];
  assert.deepEqual(
    [last.topResolved, last.bottomResolved].map(
      (slot) => [parsed.matchMap[slot.sourceRef].id, slot.sourceOutcome]
    ),
    [['g1', 'loser'], ['f', 'loser']]
  );
});

test('a bracket generated before keeps its ranks', () => {
  const old = placed(null, false);
  assert.equal(old.decides, false);
  assert.equal(old.ranks.A, 1);
  assert.equal(old.ranks.B, 2);
});
