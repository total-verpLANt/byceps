// Run with: node --test tests/js/lan_tournament_schedule.test.js

'use strict';

const test = require('node:test');
const assert = require('node:assert/strict');

const {plan, ESTIMATE_MSGID, OVERRUN_MSGID} = require(
  '../../byceps/static/behavior/lan_tournament_schedule.js'
);

function settings(overrides) {
  return Object.assign(
    {
      game_format: 'ONE_V_ONE',
      elimination_mode: 'SINGLE_ELIMINATION',
      match_minutes: '30',
      changeover_minutes: '5',
      parallel_matches: '4',
      start_time: '2026-10-10T12:00',
    },
    overrides
  );
}

const labels = result => result.rounds.map(r => r.label);
const counts = result => result.rounds.map(r => r.count);

test('single elimination counts the third-place match', () => {
  for (const [count, byes] of [[8, 0], [12, 4], [16, 0]]) {
    const result = plan(settings(), count);
    assert.equal(result.matches, count);
    assert.equal(result.byes, byes);
    assert.equal(result.extraMatch, false);
    assert.ok(labels(result).includes('Third place match'));
  }
  const eight = plan(settings(), 8);
  assert.deepEqual(labels(eight), [
    'Quarterfinals', 'Semifinals', 'Final', 'Third place match',
  ]);
  assert.equal(eight.slots, 4);
  assert.equal(eight.minutes, 4 * 35 - 5);
  assert.equal(eight.minPerEntrant, 1);
  assert.equal(eight.maxPerEntrant, 3);
});

test('no third-place match for two entrants', () => {
  assert.equal(plan(settings(), 2).matches, 1);
  assert.equal(plan(settings(), 4).matches, 4);
});

test('three entrants play a last game for places 2 and 3', () => {
  const result = plan(settings({best_of_third_place: '3'}), 3);
  assert.equal(result.matches, 3);
  assert.equal(result.slots, 1 + 1 + 3);
  assert.equal(labels(result).at(-1), 'Match for places 2 and 3');
  // The winner of the bye plays one match, or two if beaten in the final;
  // whoever loses the first match and then the last one plays three.
  assert.equal(result.minPerEntrant, 1);
  assert.equal(result.maxPerEntrant, 3);
  assert.equal(result.avgPerEntrant, 2);
});

test('only a field of three states an average per entrant', () => {
  assert.equal(plan(settings(), 2).avgPerEntrant, null);
  assert.equal(plan(settings(), 8).avgPerEntrant, null);
});

test('best-of lengthens the time blocks of its rounds only', () => {
  const result = plan(
    settings({
      best_of: '1', best_of_semifinal: '3', best_of_final: '5',
      best_of_third_place: '3',
    }),
    8
  );
  assert.equal(result.matches, 8);
  assert.equal(result.slots, 1 + 3 + 5 + 3);
});

test('consolation round adds matches in single elimination', () => {
  assert.equal(plan(settings({consolation_round: true}), 8).matches, 11);
});

test('double elimination with and without bracket reset', () => {
  const double = {elimination_mode: 'DOUBLE_ELIMINATION'};
  const without = plan(settings(double), 8);
  const withReset = plan(
    settings({...double, use_bracket_reset: true, best_of_final: '3'}), 8
  );
  assert.equal(without.matches, 14);
  assert.equal(without.extraMatch, false);
  assert.equal(without.extraMinutes, 0);
  assert.equal(without.minPerEntrant, 2);
  assert.equal(without.maxPerEntrant, 6);
  assert.ok(!labels(without).includes('Third place match'));
  assert.equal(withReset.matches, 14);
  assert.equal(withReset.extraMatch, true);
  assert.equal(withReset.extraMinutes, 3 * 35);
});

test('groups with playoffs', () => {
  const groups = {
    elimination_mode: 'ROUND_ROBIN',
    playoff_enabled: true,
    playoff_group_count: '4',
    playoff_qualifiers_per_group: '2',
    playoff_elimination_mode: 'SINGLE_ELIMINATION',
    playoff_break_minutes: '20',
  };
  const result = plan(settings(groups), 16);
  assert.deepEqual(labels(result), [
    '%(count)s groups', 'Quarterfinals', 'Semifinals', 'Final',
    'Third place match',
  ]);
  assert.deepEqual(result.rounds[0].params, {count: 4});
  assert.equal(result.matches, 24 + 8);
  assert.equal(result.minPerEntrant, 3);
  assert.equal(result.maxPerEntrant, 6);
  assert.equal(result.slots, 6 + 4);
  assert.equal(result.minutes, 10 * 35 - 5 + 20);
});

test('round robin without playoffs is one group', () => {
  const result = plan(settings({elimination_mode: 'ROUND_ROBIN'}), 5);
  assert.deepEqual(labels(result), ['One group']);
  assert.equal(result.matches, 10);
  assert.equal(result.slots, 5);
});

test('free-for-all shrinks the field to one lobby', () => {
  const ffa = {
    game_format: 'FREE_FOR_ALL', group_size_max: '4', advancement_count: '2',
  };
  const single = plan(settings(ffa), 16);
  assert.deepEqual(counts(single), [4, 2, 1]);
  assert.equal(single.maxPerEntrant, 3);

  const double = plan(
    settings({...ffa, elimination_mode: 'DOUBLE_ELIMINATION'}), 16
  );
  assert.deepEqual(counts(double), [4, 2, 1, 6]);
  assert.equal(double.maxPerEntrant, 6);
});

test('free-for-all settings that never shrink stop after one round', () => {
  const result = plan(
    settings({
      game_format: 'FREE_FOR_ALL', group_size_max: '4', advancement_count: '4',
    }),
    16
  );
  assert.deepEqual(counts(result), [4]);
});

test('highscore with and without playoffs', () => {
  const highscore = {
    game_format: 'HIGHSCORE', elimination_mode: 'NONE', attempts: '3',
  };
  const plain = plan(settings(highscore), 10);
  assert.deepEqual(labels(plain), ['Attempts']);
  assert.equal(plain.matches, 30);
  assert.equal(plain.slots, 8);
  assert.equal(plain.maxPerEntrant, 3);

  const playoffs = plan(
    settings({
      ...highscore,
      playoff_enabled: true,
      playoff_qualifier_count: '8',
      playoff_elimination_mode: 'SINGLE_ELIMINATION',
      group_size_max: '4',
      advancement_count: '2',
    }),
    10
  );
  assert.deepEqual(counts(playoffs), [30, 2, 1]);
  assert.equal(playoffs.maxPerEntrant, 5);
});

test('end after midnight is not an overrun', () => {
  const result = plan(
    settings({
      start_time: '2026-10-10T23:00', planned_end: '2026-10-11T01:15',
    }),
    8
  );
  assert.equal(result.minutes, 135);
  assert.equal(result.overrunMinutes, 0);
});

test('overrun includes the possible reset match', () => {
  const late = {start_time: '2026-10-10T23:00', planned_end: '2026-10-11T00:00'};
  assert.equal(plan(settings(late), 8).overrunMinutes, 135 - 60);

  const reset = plan(
    settings({
      ...late, elimination_mode: 'DOUBLE_ELIMINATION', use_bracket_reset: 'y',
    }),
    8
  );
  assert.equal(
    reset.overrunMinutes, reset.minutes + reset.extraMinutes - 60
  );
});

test('unknown or impossible times give no overrun', () => {
  for (const planned_end of ['', 'soon', '2026-10-09T12:00', undefined]) {
    assert.equal(plan(settings({planned_end}), 16).overrunMinutes, 0);
  }
  assert.equal(
    plan(settings({start_time: '', planned_end: '2026-10-10T12:01'}), 16)
      .overrunMinutes,
    0
  );
});

test('count is clamped to 2 to 1024', () => {
  assert.equal(plan(settings(), 0).matches, 1);
  assert.equal(plan(settings(), 5000).matches, 1024);
  assert.equal(plan(settings(), undefined).matches, 16);
});

test('every format survives 2, 3 and 1024 entrants and empty values', () => {
  const formats = [
    {},
    {elimination_mode: 'DOUBLE_ELIMINATION', use_bracket_reset: true},
    {elimination_mode: 'ROUND_ROBIN'},
    {elimination_mode: 'ROUND_ROBIN', playoff_enabled: true},
    {game_format: 'FREE_FOR_ALL'},
    {game_format: 'HIGHSCORE', playoff_enabled: true},
  ];
  const keys = [
    'match_minutes', 'changeover_minutes', 'parallel_matches',
    'playoff_break_minutes', 'attempts', 'group_size_max',
    'advancement_count', 'playoff_group_count',
    'playoff_qualifiers_per_group', 'playoff_qualifier_count',
  ];
  for (const format of formats) {
    for (const bad of ['', '0', 'abc', '-3', 'Infinity', null]) {
      const values = settings(format);
      keys.forEach(key => { values[key] = bad; });
      for (const count of [2, 3, 1024]) {
        const result = plan(values, count);
        for (const [key, value] of Object.entries(result)) {
          if (typeof value === 'number') {
            assert.ok(Number.isFinite(value) && value >= 0, `${key}: ${value}`);
          }
        }
        for (const round of result.rounds) {
          assert.ok(Number.isInteger(round.count) && round.count > 0);
        }
      }
    }
  }
});

test('empty minutes fall back to the defaults and are reported', () => {
  const result = plan(
    settings({
      match_minutes: '', changeover_minutes: '', parallel_matches: '',
    }),
    8
  );
  assert.equal(result.parallelMatches, 4);
  assert.equal(result.changeoverMinutes, 5);
  assert.equal(result.minutes, 4 * 40 - 5);
});

test('estimate texts are msgids with params', () => {
  assert.match(ESTIMATE_MSGID, /%\(parallel\)s.*%\(changeover\)s/);
  assert.match(OVERRUN_MSGID, /%\(minutes\)s/);
});

test('double elimination playoffs below four qualifiers run as single', () => {
  const groups = {
    elimination_mode: 'ROUND_ROBIN',
    playoff_enabled: true,
    playoff_group_count: '1',
    use_bracket_reset: true,
  };
  for (const per of ['2', '3', '4']) {
    const single = plan(settings({
      ...groups, playoff_qualifiers_per_group: per,
      playoff_elimination_mode: 'SINGLE_ELIMINATION',
    }), 8);
    const double = plan(settings({
      ...groups, playoff_qualifiers_per_group: per,
      playoff_elimination_mode: 'DOUBLE_ELIMINATION',
    }), 8);
    if (per === '4') {
      assert.ok(double.extraMatch);
      assert.ok(labels(double).includes('Grand final'));
    } else {
      assert.deepEqual(double, single);
    }
  }
});

test('double elimination gives no plan below four contestants', () => {
  const double = {elimination_mode: 'DOUBLE_ELIMINATION'};
  for (const count of [2, 3]) {
    const result = plan(settings(double), count);
    assert.equal(result.tooFew, true);
    assert.deepEqual(result.rounds, []);
    assert.equal(result.matches, 0);
    assert.equal(result.minutes, 0);
  }
  assert.ok(plan(settings(double), 4).rounds.length > 0);
  assert.ok(plan(settings(), 2).rounds.length > 0);
});
