'use strict';

const test = require('node:test');
const assert = require('node:assert');
const fs = require('node:fs');
const path = require('node:path');

const rules = require('../../byceps/static/behavior/lan_tournament_create_wizard_rules.js');

const CASES = JSON.parse(
  fs.readFileSync(
    path.join(
      __dirname,
      '../unit/services/lan_tournament/data/create_wizard_rule_cases.json'
    ),
    'utf8'
  )
);

const VALID_COMBINATIONS = {
  FREE_FOR_ALL: ['DOUBLE_ELIMINATION', 'SINGLE_ELIMINATION'],
  HIGHSCORE: ['NONE'],
  ONE_V_ONE: ['DOUBLE_ELIMINATION', 'ROUND_ROBIN', 'SINGLE_ELIMINATION'],
};

const CTX = {
  validCombinations: VALID_COMBINATIONS,
  limits: {countMax: 1024, pointTableMax: 64},
  capacity: 240,
  requireStructure: true,
};

const CLIENT_ONLY_FIELDS = new Set(rules.STEP_FIELDS[0].concat(['req_map']));

function basics(values) {
  return Object.assign({name: 'Cup', category: 'MAIN'}, values);
}

function errorsOf(values, ctx) {
  return rules.validate(basics(values), Object.assign({}, CTX, ctx)).errors;
}

test('parity cases', async (t) => {
  for (const c of CASES) {
    await t.test(c.name, () => {
      const result = rules.validate(
        c.values,
        Object.assign({}, CTX, {requireStructure: c.require_structure})
      );
      const actual = {};
      for (const [field, msg] of Object.entries(result.errors)) {
        if (!CLIENT_ONLY_FIELDS.has(field)) {
          actual[field] = msg.msgid;
        }
      }
      assert.deepStrictEqual(actual, c.expected);
    });
  }
});

test('parity params match the Python params', () => {
  const solo = errorsOf({
    contestant_type: 'SOLO',
    game_format: 'ONE_V_ONE',
    elimination_mode: 'SINGLE_ELIMINATION',
    min_players: '16',
    max_players: '8',
  });
  assert.deepStrictEqual(solo.max_players.params, {
    other: 'Min. players',
    n: 16,
  });

  const ffa = errorsOf({
    contestant_type: 'TEAM',
    game_format: 'FREE_FOR_ALL',
    elimination_mode: 'DOUBLE_ELIMINATION',
    max_teams: '3',
    point_table: ['10'],
    group_size_min: '4',
    group_size_max: '6',
    advancement_count: '4',
  });
  assert.deepStrictEqual(ffa.group_size_min.params, {n: 3, min: 4});
  assert.deepStrictEqual(ffa.advancement_count.params, {n: 4});
});

test('client form rules', async (t) => {
  await t.test('name is required and stripped', () => {
    assert.strictEqual(errorsOf({name: '   '}).name.msgid, 'Please enter a name.');
    assert.strictEqual(errorsOf({name: ' Cup '}).name, undefined);
  });

  await t.test('length rules count code points', () => {
    const long = errorsOf({name: 'x'.repeat(81)}).name;
    assert.strictEqual(long.msgid, 'At most %(max)d characters – currently %(length)d.');
    assert.deepStrictEqual(long.params, {max: 80, length: 81});
    assert.strictEqual(errorsOf({name: '😀'.repeat(80)}).name, undefined);
    assert.deepStrictEqual(errorsOf({game: 'g'.repeat(81)}).game.params, {max: 80, length: 81});
    assert.strictEqual(errorsOf({description: 'd'.repeat(10001)}).description.params.max, 10000);
    assert.strictEqual(errorsOf({ruleset: 'r'.repeat(10000)}).ruleset, undefined);
  });

  await t.test('image url scheme', () => {
    for (const bad of ['ftp://bilder.local/x', 'javascript:alert(1)', 'https://', 'example.org/x.png']) {
      assert.ok(errorsOf({image_url: bad, urlMode: true}).image_url, bad);
    }
    assert.strictEqual(errorsOf({image_url: 'https://example.org/a.png', urlMode: true}).image_url, undefined);
    assert.strictEqual(errorsOf({image_url: 'ftp://x', urlMode: false}).image_url, undefined);
  });

  await t.test('whole numbers from 1', () => {
    for (const bad of ['0', '-3', '1e2', '2.5', 'abc', '١٢']) {
      const e = errorsOf({max_players: bad}).max_players;
      assert.strictEqual(e && e.msgid, 'Whole numbers from 1 only.', bad);
    }
    assert.strictEqual(errorsOf({max_players: ' 12 '}).max_players, undefined);
    assert.strictEqual(errorsOf({max_players: ''}).max_players, undefined);
    assert.strictEqual(errorsOf({group_size_max: '1'}).group_size_max.msgid, 'At least 2.');
  });

  await t.test('req_map fires only without a decision', () => {
    const ctx = {fromRequest: true};
    const values = {contestant_type: 'SOLO'};
    assert.strictEqual(
      errorsOf(values, ctx).req_map.msgid,
      'Please decide whether to apply the participant values from the request.'
    );
    assert.strictEqual(errorsOf(Object.assign({reqMap: 'applied'}, values), ctx).req_map, undefined);
    assert.strictEqual(errorsOf(Object.assign({reqMap: 'declined'}, values), ctx).req_map, undefined);
    assert.strictEqual(errorsOf(values, {fromRequest: false}).req_map, undefined);
    assert.strictEqual(errorsOf({}, ctx).req_map, undefined);
  });

  await t.test('form errors win over domain errors per field', () => {
    const e = errorsOf({
      contestant_type: 'SOLO',
      game_format: 'FREE_FOR_ALL',
      elimination_mode: 'SINGLE_ELIMINATION',
      point_table: ['1'],
      group_size_max: '1',
    });
    assert.strictEqual(e.group_size_max.msgid, 'At least 2.');
  });

  await t.test('warnings', () => {
    const solo = rules.validate(basics({contestant_type: 'SOLO', max_players: '300'}), CTX);
    assert.deepStrictEqual(solo.errors.max_players, undefined);
    assert.deepStrictEqual(solo.warnings.max_players.params, {seats: 240});

    const team = rules.validate(basics({contestant_type: 'TEAM', max_teams: '100', max_players_in_team: '3'}), CTX);
    assert.deepStrictEqual(team.warnings.max_teams.params, {t: 100, p: 3, n: 300, seats: 240});

    const noCapacity = rules.validate(basics({contestant_type: 'SOLO', max_players: '300'}), {});
    assert.deepStrictEqual(noCapacity.warnings, {});

    const short = rules.validate(basics({
      contestant_type: 'SOLO',
      game_format: 'FREE_FOR_ALL',
      elimination_mode: 'SINGLE_ELIMINATION',
      point_table: ['10', '8'],
      group_size_max: '6',
    }), CTX);
    assert.deepStrictEqual(short.warnings.point_table.params, {from: 3, to: 6});
  });
});

test('count ceiling', () => {
  const e = errorsOf({max_teams: '1025'}, {limits: {countMax: 1024}}).max_teams;
  assert.strictEqual(e.msgid, 'At most %(max)s.');
  assert.deepStrictEqual(e.params, {max: 1024});
  assert.strictEqual(errorsOf({max_teams: '1024'}).max_teams, undefined);
  assert.strictEqual(errorsOf({max_teams: '5'}, {limits: {countMax: 4}}).max_teams.params.max, 4);
  assert.strictEqual(errorsOf({max_teams: '9'.repeat(400)}).max_teams.msgid, 'At most %(max)s.');
});

test('coin cost is a count from 0 to 10000', async (t) => {
  const coin = (raw, ctx) => errorsOf({coin_cost: raw}, ctx).coin_cost;

  await t.test('both ends of the range pass', () => {
    for (const ok of ['0', '10000', ' 25 ']) {
      assert.strictEqual(coin(ok), undefined, ok);
    }
  });

  await t.test('10001 is over the ceiling, which is not the count ceiling', () => {
    const e = coin('10001');
    assert.strictEqual(e.msgid, 'At most %(max)s.');
    assert.deepStrictEqual(e.params, {max: 10000});
    assert.strictEqual(CTX.limits.countMax, 1024);
    assert.strictEqual(coin('1025'), undefined);
  });

  await t.test('a negative or non-numeric value is refused', () => {
    for (const bad of ['-1', 'abc', '2.5', '1e2', '١٢']) {
      const e = coin(bad);
      assert.strictEqual(e && e.msgid, 'Whole numbers from 1 only.', bad);
    }
  });

  await t.test('a blank or absent field is no value', () => {
    for (const none of ['', '   ', undefined, null]) {
      assert.strictEqual(coin(none), undefined, String(none));
    }
    assert.strictEqual(errorsOf({}).coin_cost, undefined);
  });

  await t.test('a served ceiling replaces the default', () => {
    const ctx = {limits: {coinCostMax: 50}};
    assert.strictEqual(coin('50', ctx), undefined);
    assert.deepStrictEqual(coin('51', ctx).params, {max: 50});
  });
});

test('coin cost sits in the participants step right after max players', () => {
  const step = rules.STEP_FIELDS[2];
  assert.strictEqual(step.indexOf('coin_cost'), step.indexOf('max_players') + 1);
  assert.strictEqual(rules.STEP_FIELDS.flat().filter((f) => f === 'coin_cost').length, 1);
  for (const values of [{}, {game_format: 'HIGHSCORE'}, {game_format: 'FREE_FOR_ALL'}]) {
    assert.strictEqual(rules.stepOf('coin_cost', values), 2);
  }
  const visited = {step: 0, visited: {2: true}, values: {coin_cost: '3'}};
  assert.strictEqual(rules.stepStatus(2, visited, {}), 'done');
  assert.strictEqual(rules.stepStatus(2, visited, {coin_cost: {msgid: 'x'}}), 'err');
});

test('dependent change notices', async (t) => {
  await t.test('FFA to 1v1 warns about the dropped FFA settings and undoes', () => {
    const prev = {
      game_format: 'FREE_FOR_ALL',
      elimination_mode: 'SINGLE_ELIMINATION',
      point_table: ['10', '5'],
      group_size_max: '4',
    };
    const {values, notices} = rules.dependentChange(prev, 'game_format', 'ONE_V_ONE', CTX);
    assert.strictEqual(values.game_format, 'ONE_V_ONE');
    assert.strictEqual(values.elimination_mode, 'SINGLE_ELIMINATION');
    assert.strictEqual(notices.length, 1);
    assert.deepStrictEqual(notices[0].params, {format: '1v1'});
    assert.deepStrictEqual(Object.assign({}, values, notices[0].undo), prev);
    assert.strictEqual(prev.game_format, 'FREE_FOR_ALL');
  });

  await t.test('round robin to FFA resets the mode', () => {
    const prev = {game_format: 'ONE_V_ONE', elimination_mode: 'ROUND_ROBIN'};
    const {values, notices} = rules.dependentChange(prev, 'game_format', 'FREE_FOR_ALL', CTX);
    assert.strictEqual(values.elimination_mode, null);
    assert.strictEqual(notices.length, 1);
    assert.deepStrictEqual(notices[0].params, {mode: 'Everyone plays everyone', format: 'Free-for-All'});
    assert.deepStrictEqual(Object.assign({}, values, notices[0].undo), prev);
  });

  await t.test('a mode kept by the new format raises no notice', () => {
    const {notices} = rules.dependentChange(
      {game_format: 'ONE_V_ONE', elimination_mode: 'DOUBLE_ELIMINATION'}, 'game_format', 'FREE_FOR_ALL', CTX
    );
    assert.deepStrictEqual(notices, []);
  });

  await t.test('Highscore sets mode NONE; leaving it silently clears NONE', () => {
    const toHigh = rules.dependentChange({game_format: 'ONE_V_ONE', elimination_mode: 'ROUND_ROBIN'}, 'game_format', 'HIGHSCORE', CTX);
    assert.strictEqual(toHigh.values.elimination_mode, 'NONE');
    assert.deepStrictEqual(toHigh.notices, []);

    const fromHigh = rules.dependentChange({game_format: 'HIGHSCORE', elimination_mode: 'NONE', score_ordering: 'HIGHER_IS_BETTER'}, 'game_format', 'ONE_V_ONE', CTX);
    assert.strictEqual(fromHigh.values.elimination_mode, null);
    assert.strictEqual(fromHigh.notices.length, 1);
    assert.strictEqual(fromHigh.notices[0].msgid, 'Score ordering no longer applies. It is only saved for Highscore.');
  });

  await t.test('Solo to Teams lists the dropped Solo values and undoes', () => {
    const prev = {contestant_type: 'SOLO', min_players: '4', max_players: '32', reqMap: 'declined'};
    const {values, notices} = rules.dependentChange(prev, 'contestant_type', 'TEAM', CTX);
    assert.strictEqual(values.contestant_type, 'TEAM');
    assert.strictEqual(values.reqMap, null);
    assert.strictEqual(notices.length, 1);
    assert.strictEqual(notices[0].params.type, 'Teams');
    assert.strictEqual(notices[0].params.other, 'Solo');
    assert.deepStrictEqual(notices[0].params.fields, [
      {label: 'Min. players', value: '4'},
      {label: 'Max. players', value: '32'},
    ]);
    assert.deepStrictEqual(Object.assign({}, values, notices[0].undo), prev);
  });

  await t.test('no notice for an empty first choice or an unchanged value', () => {
    assert.deepStrictEqual(rules.dependentChange({}, 'contestant_type', 'SOLO', CTX).notices, []);
    const same = rules.dependentChange({game_format: 'ONE_V_ONE'}, 'game_format', 'ONE_V_ONE', CTX);
    assert.deepStrictEqual(same.notices, []);
  });

  await t.test('at most two notices', () => {
    const ctx = {validCombinations: {ONE_V_ONE: ['SINGLE_ELIMINATION']}};
    const prev = {
      game_format: 'FREE_FOR_ALL',
      elimination_mode: 'DOUBLE_ELIMINATION',
      point_table: ['1'],
      score_ordering: 'HIGHER_IS_BETTER',
    };
    const {notices} = rules.dependentChange(prev, 'game_format', 'ONE_V_ONE', ctx);
    assert.strictEqual(notices.length, 2);
  });

  await t.test('other fields pass through', () => {
    const {values, notices} = rules.dependentChange({name: 'a'}, 'name', 'b', CTX);
    assert.deepStrictEqual(values, {name: 'b'});
    assert.deepStrictEqual(notices, []);
  });
});

test('step status without skipped steps', async (t) => {
  const state = (over) => Object.assign({step: 1, visited: {}, values: {}}, over);

  const SE_1V1 = {game_format: 'ONE_V_ONE', elimination_mode: 'SINGLE_ELIMINATION'};

  await t.test('next and previous move by one step for every format', () => {
    for (const v of [
      SE_1V1,
      {game_format: 'HIGHSCORE', elimination_mode: 'NONE'},
      {game_format: 'FREE_FOR_ALL'},
      {},
    ]) {
      for (let i = 0; i < 6; i++) {
        assert.strictEqual(rules.nextStep(i, v), i + 1);
        assert.strictEqual(rules.prevStep(i + 1, v), i);
      }
      assert.strictEqual(rules.nextStep(6, v), 6);
      assert.strictEqual(rules.prevStep(0, v), 0);
    }
  });

  await t.test('cur, done, err, todo', () => {
    const s = state({
      visited: {0: true, 1: true, 2: true},
      values: Object.assign({name: 'Cup', category: 'MAIN'}, SE_1V1),
    });
    assert.strictEqual(rules.stepStatus(1, s, {}), 'cur');
    assert.strictEqual(rules.stepStatus(0, s, {}), 'done');
    assert.strictEqual(rules.stepStatus(0, s, {name: {msgid: 'x'}}), 'err');
    assert.strictEqual(rules.stepStatus(2, s, {min_players: {msgid: 'x'}}), 'err');
    assert.strictEqual(rules.stepStatus(3, s, {}), 'todo');
    assert.strictEqual(rules.stepStatus(6, s, {}), 'todo');
  });

  await t.test('a highscore without playoffs has a complete rules step', () => {
    const hs = state({
      visited: {0: true, 1: true, 2: true, 3: true},
      values: {game_format: 'HIGHSCORE', score_ordering: 'HIGHER_IS_BETTER'},
    });
    assert.strictEqual(rules.stepStatus(3, hs, {}), 'done');
    assert.strictEqual(
      rules.stepStatus(3, hs, {playoff_release_mode: {msgid: 'x'}}), 'err');
    assert.strictEqual(
      rules.stepStatus(3, hs, {point_table: {msgid: 'x'}}), 'err');
  });

  await t.test('errors on an unvisited step stay todo', () => {
    assert.strictEqual(rules.stepStatus(0, state(), {name: {msgid: 'x'}}), 'todo');
  });
});

test('applicable scopes', () => {
  const s = rules.applicableScopes({
    contestant_type: 'TEAM',
    game_format: 'FREE_FOR_ALL',
    elimination_mode: 'DOUBLE_ELIMINATION',
  });
  assert.deepStrictEqual(s, {
    solo: false, team: true, highscore: false, ffa: true, ffaFormat: true,
    ffaPlayoff: false, ffaDe: true, oneVOne: false, tmt2: false, tmt2Off: false,
    playoffNone: true,
    playoffEligible: false, playoffKindRr: false, playoffKindHs: false,
    playoffRr: false, playoffHs: false, playoffOn: false, bracketReset: false,
  });
  assert.strictEqual(rules.applicableScopes({game_format: 'FREE_FOR_ALL', elimination_mode: 'SINGLE_ELIMINATION'}).ffaDe, false);
  assert.strictEqual(rules.applicableScopes({}).solo, false);
});

test('format placeholders', () => {
  assert.strictEqual(rules.format('Step %(n)s of %(total)s', {n: 2, total: 5}), 'Step 2 of 5');
  assert.strictEqual(rules.format('At most %(max)d characters – currently %(length)d.', {max: 80, length: 81}), 'At most 80 characters – currently 81.');
  assert.strictEqual(rules.format('%(n)s and %(n)s', {n: 4}), '4 and 4');
  assert.strictEqual(rules.format('Keep %(missing)s', {}), 'Keep %(missing)s');
  assert.strictEqual(rules.format('100%% sure %(n)s', {n: 1}), '100% sure 1');
  assert.strictEqual(rules.format('%(n)s', {n: 0}), '0');
});

test('request values', async (t) => {
  const team = {derivedContestantType: 'TEAM', teamSize: 3, participantLimit: 16};
  const solo = {derivedContestantType: 'SOLO', teamSize: 1, participantLimit: 32};

  await t.test('initialReqMap', () => {
    assert.strictEqual(rules.initialReqMap({contestant_type: 'TEAM'}, team), 'applied');
    assert.strictEqual(rules.initialReqMap({contestant_type: 'SOLO'}, team), null);
    assert.strictEqual(rules.initialReqMap({contestant_type: 'SOLO'}, solo), 'applied');
    assert.strictEqual(rules.initialReqMap({contestant_type: 'TEAM'}, null), null);
    assert.strictEqual(rules.initialReqMap({}, team), null);
  });

  await t.test('a Solo/Teams change resets to undecided', () => {
    const prev = {contestant_type: 'TEAM', reqMap: 'applied'};
    const {values} = rules.dependentChange(prev, 'contestant_type', 'SOLO', CTX);
    assert.strictEqual(values.reqMap, null);
    assert.strictEqual(rules.dependentChange(prev, 'game_format', 'ONE_V_ONE', CTX).values.reqMap, 'applied');
  });

  await t.test('applyRequestValues maps TEAM and SOLO', () => {
    const t = rules.applyRequestValues({contestant_type: 'TEAM', max_players: '9'}, team);
    assert.deepStrictEqual(
      [t.min_players_in_team, t.max_players_in_team, t.max_teams, t.max_players, t.reqMap],
      ['3', '3', '16', '9', 'applied']
    );
    const s = rules.applyRequestValues({contestant_type: 'SOLO', max_teams: '7'}, solo);
    assert.deepStrictEqual([s.max_players, s.max_teams, s.reqMap], ['32', '7', 'applied']);
  });

  await t.test('applyRequestValues does not mutate its input', () => {
    const input = {contestant_type: 'SOLO'};
    rules.applyRequestValues(input, solo);
    assert.deepStrictEqual(input, {contestant_type: 'SOLO'});
  });

  await t.test('declineRequestValues clears only values equal to the request', () => {
    const values = {
      contestant_type: 'TEAM',
      min_players_in_team: '3',
      max_players_in_team: '5',
      max_teams: ' 16 ',
      reqMap: 'applied',
    };
    const d = rules.declineRequestValues(values, team);
    assert.strictEqual(d.reqMap, 'declined');
    assert.strictEqual(d.min_players_in_team, '');
    assert.strictEqual(d.max_players_in_team, '5');
    assert.strictEqual(d.max_teams, '');
    assert.strictEqual(values.max_teams, ' 16 ');

    const s = rules.declineRequestValues({contestant_type: 'SOLO', max_players: '20'}, solo);
    assert.strictEqual(s.max_players, '20');
  });
});

function summaryOf(i, values) {
  return rules.stepSummary(i, values).map((part) =>
    Object.hasOwn(part, 'text')
      ? part.text
      : rules.format(part.msgid, part.params)
  );
}

test('stepSummary of the competition step names the choices', () => {
  assert.deepStrictEqual(
    summaryOf(1, {
      contestant_type: 'TEAM',
      game_format: 'FREE_FOR_ALL',
      elimination_mode: 'DOUBLE_ELIMINATION',
    }),
    ['Teams', 'Free-for-All', 'Double elimination']
  );
  assert.deepStrictEqual(
    summaryOf(1, {
      contestant_type: 'SOLO',
      game_format: 'ONE_V_ONE',
      elimination_mode: 'ROUND_ROBIN',
    }),
    ['Solo', '1v1', 'Everyone plays everyone']
  );
});

test('stepSummary of the competition step hides the mode for Highscore', () => {
  assert.deepStrictEqual(
    summaryOf(1, {
      contestant_type: 'SOLO',
      game_format: 'HIGHSCORE',
      elimination_mode: 'NONE',
    }),
    ['Solo', 'Highscore']
  );
  assert.deepStrictEqual(
    summaryOf(1, {
      contestant_type: 'SOLO',
      game_format: 'HIGHSCORE',
      elimination_mode: 'SINGLE_ELIMINATION',
    }),
    ['Solo', 'Highscore']
  );
});

test('stepSummary ignores values that are no known choice', () => {
  assert.deepStrictEqual(
    summaryOf(1, {contestant_type: 'constructor', game_format: null}),
    []
  );
});

test('stepSummary of the participants step gives the ranges', () => {
  assert.deepStrictEqual(
    summaryOf(2, {contestant_type: 'SOLO', min_players: '4', max_players: '16'}),
    ['4 to 16 players']
  );
  assert.deepStrictEqual(
    summaryOf(2, {
      contestant_type: 'TEAM',
      min_teams: '8',
      max_teams: '24',
      min_players_in_team: '2',
      max_players_in_team: '3',
    }),
    ['8 to 24 teams', '2 to 3 per team']
  );
  assert.deepStrictEqual(
    summaryOf(2, {contestant_type: 'SOLO', min_players: '', max_players: '32'}),
    ['– to 32 players']
  );
  assert.deepStrictEqual(
    summaryOf(2, {contestant_type: 'SOLO', min_players: '4', max_players: ''}),
    ['4 to ∞ players']
  );
});

test('stepSummary of the participants step is empty without limits', () => {
  assert.deepStrictEqual(
    summaryOf(2, {contestant_type: 'SOLO', min_players: '', max_players: ''}),
    []
  );
  assert.deepStrictEqual(summaryOf(2, {contestant_type: null}), []);
});

test('stepSummary of the rules step depends on the format', () => {
  assert.deepStrictEqual(summaryOf(3, {game_format: 'ONE_V_ONE'}), []);
  assert.deepStrictEqual(summaryOf(3, {game_format: 'HIGHSCORE'}), [
    'Score sorting',
  ]);
  assert.deepStrictEqual(summaryOf(3, {game_format: 'FREE_FOR_ALL'}), [
    'Points, groups',
  ]);
  assert.deepStrictEqual(summaryOf(3, {game_format: null}), [
    'Depends on the format',
  ]);
});

test('stepSummary of the name step and the review step', () => {
  assert.deepStrictEqual(summaryOf(0, {name: '  Cup  '}), ['Cup']);
  assert.deepStrictEqual(summaryOf(0, {name: '  '}), []);
  assert.deepStrictEqual(summaryOf(6, {game_format: 'ONE_V_ONE'}), []);
});

function subtitleOf(status, errorCount, summary, compact) {
  return rules.stepSubtitle(status, errorCount, summary, compact).map((part) =>
    Object.hasOwn(part, 'text')
      ? part.text
      : rules.format(part.msgid, part.params)
  );
}

test('stepSubtitle puts the error count in front of the summary', () => {
  assert.deepStrictEqual(
    subtitleOf('err', 1, [{text: 'Blitzschach'}], false),
    ['1 error', 'Blitzschach']
  );
  assert.deepStrictEqual(
    subtitleOf('err', 2, [{msgid: 'Score sorting'}], false),
    ['2 errors', 'Score sorting']
  );
});

test('stepSubtitle prints nothing for a step without a summary', () => {
  assert.deepStrictEqual(subtitleOf('err', 1, [], false), []);
  assert.deepStrictEqual(subtitleOf('done', 0, [], false), []);
});

test('stepSubtitle shows the summary of a step that is not an error', () => {
  assert.deepStrictEqual(
    subtitleOf('done', 0, [{text: 'Solo'}], false),
    ['Solo']
  );
  assert.deepStrictEqual(
    subtitleOf('cur', 0, [{text: 'Solo'}], false),
    ['Solo']
  );
});

test('stepSubtitle hides the summary of a step that is still open', () => {
  assert.deepStrictEqual(subtitleOf('todo', 0, [{text: 'Solo'}], false), []);
});

test('stepSubtitle of the compact list is only the error count', () => {
  assert.deepStrictEqual(
    subtitleOf('err', 1, [{text: 'Blitzschach'}], true),
    ['1 error']
  );
  assert.deepStrictEqual(subtitleOf('done', 0, [{text: 'Solo'}], true), []);
});

test('point values are bounded in absolute value', async (t) => {
  const ffa = (points, ctx) => errorsOf({
    contestant_type: 'SOLO',
    game_format: 'FREE_FOR_ALL',
    elimination_mode: 'SINGLE_ELIMINATION',
    point_table: points,
    group_size_max: '4',
  }, ctx).point_table;

  await t.test('above the ceiling', () => {
    const error = ffa(['10', '1000000000']);
    assert.strictEqual(error.msgid, 'Points may be at most %(max)s.');
    assert.deepStrictEqual(error.params, {max: 999999999});
  });

  await t.test('far above the ceiling', () => {
    assert.ok(ffa(['1000000000000']));
    assert.ok(ffa('10,1e25'));
  });

  await t.test('below the floor', () => {
    const error = ffa(['10', '-1000000000']);
    assert.strictEqual(error.msgid, 'Points may be at least %(min)s.');
    assert.deepStrictEqual(error.params, {min: -999999999});
    assert.strictEqual(
      ffa('10,-1e25').msgid, 'Points may be at least %(min)s.'
    );
  });

  await t.test('a value above the ceiling wins over one below the floor', () => {
    const error = ffa(['-1000000000', '1000000000']);
    assert.strictEqual(error.msgid, 'Points may be at most %(max)s.');
  });

  await t.test('a value too long for a number is out of range', () => {
    const error = ffa(['10', '9'.repeat(309)]);
    assert.strictEqual(error.msgid, 'Points may be at most %(max)s.');
    assert.strictEqual(
      ffa(['-' + '9'.repeat(400)]).msgid, 'Points may be at least %(min)s.'
    );
    assert.ok(ffa(['1'.padEnd(1000, '0')]));
  });

  await t.test('leading zeros and signs do not change the comparison', () => {
    assert.strictEqual(ffa(['0000000000999999999', '+5']), undefined);
    assert.ok(ffa(['0001000000000']));
  });

  await t.test('at the ceiling is valid', () => {
    assert.strictEqual(ffa(['999999999', '0', '-999999999']), undefined);
  });

  await t.test('the limit comes from the context', () => {
    const limits = {countMax: 1024, pointTableMax: 64, pointValueMax: 100};
    assert.ok(ffa(['101'], {limits}));
    assert.strictEqual(ffa(['100'], {limits}), undefined);
  });

  await t.test('too many places win over too high values', () => {
    const error = ffa(Array(65).fill('1000000000000'));
    assert.strictEqual(error.msgid, 'At most %(max)s places.');
  });
});

test('reviewBanner shows the pre-check result unless a refusal stands', () => {
  for (const status of ['pending', 'offline', 'ok']) {
    assert.strictEqual(rules.reviewBanner({status}, false), status);
    assert.strictEqual(rules.reviewBanner({status}, true), null);
  }
  assert.strictEqual(rules.reviewBanner({status: 'errors'}, false), null);
  assert.strictEqual(rules.reviewBanner(null, false), null);
});

test('startParts reads what the input reports and what the server echoes', () => {
  const expected = {year: '2026', month: '10', day: '17', time: '14:00'};
  assert.deepStrictEqual(rules.startParts('2026-10-17T14:00'), expected);
  assert.deepStrictEqual(rules.startParts('2026-10-17 14:00:00'), expected);
  assert.deepStrictEqual(rules.startParts(' 2026-10-17T14:00 '), expected);
  assert.strictEqual(rules.startParts(''), null);
  assert.strictEqual(rules.startParts('2026-10-17'), null);
  assert.strictEqual(rules.startParts(undefined), null);
});

test('summaryLabel names a choice with its drafted label', () => {
  assert.deepStrictEqual(rules.summaryLabel('SINGLE_ELIMINATION'), [{msgid: 'Single elimination'}]);
  assert.deepStrictEqual(rules.summaryLabel('ROUND_ROBIN'), [{msgid: 'Everyone plays everyone'}]);
  assert.deepStrictEqual(rules.summaryLabel('TEAM'), [{msgid: 'Teams'}]);
  assert.deepStrictEqual(rules.summaryLabel('NONE'), []);
  assert.deepStrictEqual(rules.summaryLabel(null), []);
});

test('modeArea picks the view and the available cards per game format', async (t) => {
  const area = (format) => rules.modeArea(format, VALID_COMBINATIONS);
  const available = (format) => area(format).modes
    .filter((m) => m.available).map((m) => m.mode);

  await t.test('no format shows the hint', () => {
    assert.strictEqual(area(null).view, 'hint');
    assert.strictEqual(area('').view, 'hint');
  });

  await t.test('Highscore shows the fixed row', () => {
    assert.strictEqual(area('HIGHSCORE').view, 'fixed');
    assert.deepStrictEqual(available('HIGHSCORE'), ['NONE']);
  });

  await t.test('1v1 offers three cards, all available', () => {
    assert.strictEqual(area('ONE_V_ONE').view, 'cards');
    assert.deepStrictEqual(available('ONE_V_ONE'), [
      'SINGLE_ELIMINATION', 'DOUBLE_ELIMINATION', 'ROUND_ROBIN',
    ]);
  });

  await t.test('Free-for-All keeps Round Robin as an unavailable card', () => {
    assert.deepStrictEqual(available('FREE_FOR_ALL'), [
      'SINGLE_ELIMINATION', 'DOUBLE_ELIMINATION',
    ]);
    const robin = area('FREE_FOR_ALL').modes.find((m) => m.mode === 'ROUND_ROBIN');
    assert.deepStrictEqual(robin, {mode: 'ROUND_ROBIN', offered: true, available: false});
  });

  await t.test('No knockout is never offered as a card', () => {
    for (const format of ['ONE_V_ONE', 'FREE_FOR_ALL', 'HIGHSCORE']) {
      const none = area(format).modes.find((m) => m.mode === 'NONE');
      assert.strictEqual(none.offered, false, format);
    }
  });

  await t.test('without a combination table everything stays available', () => {
    assert.ok(rules.modeArea('FREE_FOR_ALL', null).modes.every((m) => m.available));
  });
});

// ---------------------------------------------------------------------- //
// Playoffs step
// ---------------------------------------------------------------------- //

const RR_PLAYOFFS = {
  contestant_type: 'SOLO',
  game_format: 'ONE_V_ONE',
  elimination_mode: 'ROUND_ROBIN',
  min_players: '12',
  max_players: '12',
  playoff_enabled: true,
  playoff_group_count: '3',
  playoff_qualifiers_per_group: '2',
  playoff_elimination_mode: 'SINGLE_ELIMINATION',
  playoff_release_mode: 'MANUAL',
};

const HS_PLAYOFFS = {
  contestant_type: 'SOLO',
  game_format: 'HIGHSCORE',
  elimination_mode: 'NONE',
  score_ordering: 'HIGHER_IS_BETTER',
  max_players: '48',
  playoff_enabled: true,
  playoff_qualifier_count: '16',
  playoff_elimination_mode: 'DOUBLE_ELIMINATION',
  playoff_release_mode: 'AUTOMATIC',
  point_table: '10, 7, 5, 3',
  group_size_min: '3',
  group_size_max: '4',
  advancement_count: '2',
};

function warningsOf(over) {
  return rules.validate(basics(Object.assign({}, RR_PLAYOFFS, over)), CTX).warnings;
}

function msgids(values, ctx) {
  const errors = errorsOf(values, ctx);
  return Object.fromEntries(
    Object.entries(errors).map(([field, msg]) => [field, msg.msgid])
  );
}

test('the rules step holds the score and playoff fields', () => {
  assert.strictEqual(rules.STEP_FIELDS.length, 7);
  assert.deepStrictEqual(rules.STEP_FIELDS[3].slice(-6), [
    'playoff_enabled',
    'playoff_group_count',
    'playoff_qualifiers_per_group',
    'playoff_qualifier_count',
    'playoff_elimination_mode',
    'playoff_release_mode',
  ]);
  assert.deepStrictEqual(rules.STEP_FIELDS[6], [
    'from_request_id', 'submission_token', 'save_as_template',
  ]);
});

test('stepOf places every format on the rules step', () => {
  for (const values of [{game_format: 'HIGHSCORE'}, {game_format: 'FREE_FOR_ALL'}, {}]) {
    for (const field of [
      'score_ordering', 'point_table', 'group_size_max', 'playoff_release_mode',
    ]) {
      assert.strictEqual(rules.stepOf(field, values), 3, field);
    }
  }
  assert.strictEqual(rules.stepOf('start_time'), 4);
  assert.strictEqual(rules.stepOf('contact'), 5);
  assert.strictEqual(rules.stepOf('submission_token'), 6);
  assert.strictEqual(rules.stepOf('no_such_field'), -1);
});

test('playoff scopes follow the format and the switch', () => {
  const scopes = (values) => rules.applicableScopes(values);

  const none = scopes({game_format: 'ONE_V_ONE', elimination_mode: 'SINGLE_ELIMINATION'});
  assert.strictEqual(none.playoffNone, true);
  assert.strictEqual(none.playoffEligible, false);

  const rrOff = scopes(Object.assign({}, RR_PLAYOFFS, {playoff_enabled: false}));
  assert.strictEqual(rrOff.playoffEligible, true);
  assert.strictEqual(rrOff.playoffKindRr, true);
  assert.strictEqual(rrOff.playoffRr, false);
  assert.strictEqual(rrOff.playoffOn, false);

  const rr = scopes(RR_PLAYOFFS);
  assert.strictEqual(rr.playoffRr, true);
  assert.strictEqual(rr.playoffHs, false);
  assert.strictEqual(rr.playoffOn, true);
  assert.strictEqual(rr.ffa, false);

  const hs = scopes(HS_PLAYOFFS);
  assert.strictEqual(hs.playoffHs, true);
  assert.strictEqual(hs.playoffRr, false);
  // A highscore playoff phase is a Free-for-All phase ...
  assert.strictEqual(hs.ffa, true);
  assert.strictEqual(hs.ffaPlayoff, true);
  assert.strictEqual(hs.ffaDe, true);
  // ... but the sample group of the scoring step stays format-only.
  assert.strictEqual(hs.ffaFormat, false);

  const hsSingle = scopes(Object.assign({}, HS_PLAYOFFS, {playoff_elimination_mode: 'SINGLE_ELIMINATION'}));
  assert.strictEqual(hsSingle.ffaDe, false);

  const hsOff = scopes(Object.assign({}, HS_PLAYOFFS, {playoff_enabled: false}));
  assert.strictEqual(hsOff.ffa, false);
  assert.strictEqual(hsOff.ffaPlayoff, false);
  assert.strictEqual(hsOff.ffaDe, false);

  // A stale switch on a format without playoffs does nothing.
  const stale = scopes({game_format: 'FREE_FOR_ALL', elimination_mode: 'SINGLE_ELIMINATION', playoff_enabled: true});
  assert.strictEqual(stale.playoffOn, false);
  assert.strictEqual(stale.ffaPlayoff, false);
});

test('a valid playoff setup has no errors', () => {
  assert.deepStrictEqual(msgids(RR_PLAYOFFS), {});
  assert.deepStrictEqual(msgids(HS_PLAYOFFS), {});
});

test('the playoff rules only run with the switch on', () => {
  const off = Object.assign({}, RR_PLAYOFFS, {
    playoff_enabled: false,
    playoff_group_count: '1',
    playoff_elimination_mode: null,
    playoff_release_mode: null,
  });
  assert.deepStrictEqual(msgids(off), {});
  const plain = Object.assign({}, RR_PLAYOFFS, {
    elimination_mode: 'SINGLE_ELIMINATION',
    playoff_group_count: '1',
  });
  assert.deepStrictEqual(msgids(plain), {});
});

test('round robin playoff rules', async (t) => {
  const check = (over) => msgids(Object.assign({}, RR_PLAYOFFS, over));

  await t.test('mode and release are required', () => {
    assert.deepStrictEqual(check({playoff_elimination_mode: null, playoff_release_mode: null}), {
      playoff_elimination_mode: 'Please choose a playoff elimination mode.',
      playoff_release_mode: 'Please choose how the playoffs are released.',
    });
  });

  await t.test('groups and qualifiers are required', () => {
    assert.deepStrictEqual(check({playoff_group_count: '', playoff_qualifiers_per_group: ''}), {
      playoff_group_count: 'Please enter the number of groups.',
      playoff_qualifiers_per_group: 'Please enter how many advance from each group.',
    });
  });

  await t.test('a single group is valid', () => {
    assert.deepStrictEqual(check({playoff_group_count: '1'}), {});
  });

  await t.test('a single group needs two qualifiers in total', () => {
    assert.deepStrictEqual(check({playoff_group_count: '1', playoff_qualifiers_per_group: '1'}), {
      playoff_qualifiers_per_group: 'Playoffs need at least 2 qualifiers in total.',
    });
  });

  await t.test('a count must be a whole number from 1', () => {
    assert.strictEqual(check({playoff_group_count: '0'}).playoff_group_count, 'Whole numbers from 1 only.');
    assert.strictEqual(check({playoff_qualifiers_per_group: 'x'}).playoff_qualifiers_per_group, 'Whole numbers from 1 only.');
    assert.strictEqual(check({playoff_group_count: '99999'}).playoff_group_count, 'At most %(max)s.');
  });

  await t.test('the group count stops at the seed code limit', () => {
    const over = errorsOf(Object.assign({}, RR_PLAYOFFS, {min_players: '', max_players: '', playoff_group_count: '256'}));
    assert.strictEqual(over.playoff_group_count.msgid, 'At most %(max)s.');
    assert.deepStrictEqual(over.playoff_group_count.params, {max: 255});
    assert.deepStrictEqual(check({min_players: '', max_players: '', playoff_group_count: '255'}), {});
  });

  await t.test('every group needs two contestants at the maximum', () => {
    const over = errorsOf(Object.assign({}, RR_PLAYOFFS, {
      min_players: '', max_players: '7', playoff_group_count: '4',
    }));
    assert.deepStrictEqual(Object.keys(over), ['playoff_group_count']);
    assert.strictEqual(
      over.playoff_group_count.msgid,
      'With at most %(maximum)s players, no more than %(fit)s groups of 2 can form. Raise "Max. players" or lower the number of groups.'
    );
    assert.deepStrictEqual(over.playoff_group_count.params, {maximum: 7, fit: 3});
    assert.deepStrictEqual(check({min_players: '', max_players: '8', playoff_group_count: '4'}), {});

    const teams = errorsOf(Object.assign({}, RR_PLAYOFFS, {
      contestant_type: 'TEAM', min_teams: '', max_teams: '6', min_players: '', max_players: '',
      playoff_group_count: '4',
    }));
    assert.strictEqual(
      teams.playoff_group_count.msgid,
      'With at most %(maximum)s teams, no more than %(fit)s groups of 2 can form. Raise "Max. teams" or lower the number of groups.'
    );
    assert.deepStrictEqual(teams.playoff_group_count.params, {maximum: 6, fit: 3});
  });

  await t.test('the minimum never blocks the group settings', () => {
    assert.deepStrictEqual(check({min_players: '5', playoff_group_count: '3'}), {});
    assert.deepStrictEqual(check({min_players: '12', playoff_group_count: '3', playoff_qualifiers_per_group: '4'}), {});
    assert.deepStrictEqual(check({
      contestant_type: 'TEAM', min_teams: '2', max_teams: '16', min_players: '', max_players: '',
      playoff_group_count: '4', playoff_qualifiers_per_group: '1',
    }), {});
    assert.deepStrictEqual(check({
      contestant_type: 'TEAM', min_teams: '6', min_players: '', max_players: '',
      playoff_group_count: '3', playoff_qualifiers_per_group: '2',
    }), {});
  });

  await t.test('a minimum too small for the groups only warns', () => {
    const teams = {
      contestant_type: 'TEAM', min_teams: '2', max_teams: '16', min_players: '', max_players: '',
      playoff_group_count: '4', playoff_qualifiers_per_group: '1',
    };
    const result = rules.validate(basics(Object.assign({}, RR_PLAYOFFS, teams)), CTX);
    assert.deepStrictEqual(result.errors, {});
    assert.deepStrictEqual(Object.keys(result.warnings), ['playoff_group_count']);
    assert.strictEqual(
      result.warnings.playoff_group_count.msgid,
      '%(groups)s groups need at least %(need)s teams, but "Min. teams" is %(min)s. Fewer groups will form if fewer register.'
    );
    assert.deepStrictEqual(result.warnings.playoff_group_count.params, {groups: 4, need: 8, min: 2});

    const solo = warningsOf({min_players: '5', playoff_group_count: '3'});
    assert.strictEqual(
      solo.playoff_group_count.msgid,
      '%(groups)s groups need at least %(need)s players, but "Min. players" is %(min)s. Fewer groups will form if fewer register.'
    );
    assert.deepStrictEqual(solo.playoff_group_count.params, {groups: 3, need: 6, min: 5});
  });

  await t.test('the warning goes away when the minimum fits the groups', () => {
    assert.deepStrictEqual(warningsOf({min_players: '6', playoff_group_count: '3', playoff_qualifiers_per_group: '1'}), {});
    assert.deepStrictEqual(warningsOf({min_players: '', playoff_group_count: '3'}), {});
    assert.deepStrictEqual(warningsOf({min_players: '1', playoff_group_count: '1', playoff_qualifiers_per_group: '2'}), {});
  });

  await t.test('qualifiers that reach the smallest group warn on their field', () => {
    const warnings = warningsOf({min_players: '12', playoff_group_count: '3', playoff_qualifiers_per_group: '4'});
    assert.deepStrictEqual(Object.keys(warnings), ['playoff_qualifiers_per_group']);
    assert.strictEqual(
      warnings.playoff_qualifiers_per_group.msgid,
      'The smallest group would hold only %(size)s players while %(n)s advance, so nobody is eliminated from it.'
    );
    assert.deepStrictEqual(warnings.playoff_qualifiers_per_group.params, {size: 4, n: 4});

    const teams = warningsOf({
      contestant_type: 'TEAM', min_teams: '6', min_players: '', max_players: '',
      playoff_group_count: '3', playoff_qualifiers_per_group: '2',
    });
    assert.strictEqual(
      teams.playoff_qualifiers_per_group.msgid,
      'The smallest group would hold only %(size)s teams while %(n)s advance, so nobody is eliminated from it.'
    );
    assert.deepStrictEqual(warningsOf({min_players: '12', playoff_group_count: '3', playoff_qualifiers_per_group: '3'}), {});
  });

  await t.test('the two warnings never show together', () => {
    const warnings = warningsOf({min_players: '5', playoff_group_count: '3', playoff_qualifiers_per_group: '4'});
    assert.deepStrictEqual(Object.keys(warnings), ['playoff_group_count']);
  });

  await t.test('a hard error on the group count hides its warning', () => {
    const result = rules.validate(basics(Object.assign({}, RR_PLAYOFFS, {
      min_players: '5', max_players: '7', playoff_group_count: '4',
    })), CTX);
    assert.deepStrictEqual(Object.keys(result.errors), ['playoff_group_count']);
    assert.deepStrictEqual(result.warnings, {});
  });

  await t.test('the warnings only exist for round robin playoffs', () => {
    assert.deepStrictEqual(warningsOf({min_players: '5', playoff_group_count: '3', playoff_enabled: false}), {});
    assert.deepStrictEqual(Object.keys(rules.validate(basics(HS_PLAYOFFS), CTX).warnings), []);
  });

  await t.test('double knockout takes the same two qualifiers as single knockout', () => {
    assert.deepStrictEqual(check({
      min_players: '', playoff_elimination_mode: 'DOUBLE_ELIMINATION',
      playoff_group_count: '2', playoff_qualifiers_per_group: '1',
    }), {});
    assert.deepStrictEqual(check({
      min_players: '', playoff_elimination_mode: 'DOUBLE_ELIMINATION',
      playoff_group_count: '1', playoff_qualifiers_per_group: '1',
    }), {playoff_qualifiers_per_group: 'Playoffs need at least 2 qualifiers in total.'});
  });

  await t.test('single knockout takes two qualifiers in total', () => {
    assert.deepStrictEqual(check({
      min_players: '', playoff_group_count: '2', playoff_qualifiers_per_group: '1',
    }), {});
  });

  await t.test('without a minimum the size rules do not run', () => {
    assert.deepStrictEqual(check({min_players: '', max_players: '', playoff_group_count: '50', playoff_qualifiers_per_group: '40'}), {});
  });
});

test('highscore playoff rules', async (t) => {
  const check = (over) => msgids(Object.assign({}, HS_PLAYOFFS, over));

  await t.test('the qualifier count is required and at least two', () => {
    assert.deepStrictEqual(check({playoff_qualifier_count: ''}), {
      playoff_qualifier_count: 'Please enter the number of qualifiers.',
    });
    assert.deepStrictEqual(check({playoff_qualifier_count: '1', group_size_min: ''}), {
      playoff_qualifier_count: 'At least two qualifiers are needed.',
    });
  });

  await t.test('the qualifiers reach the minimum lobby size', () => {
    assert.deepStrictEqual(check({playoff_qualifier_count: '2', group_size_min: '3'}), {
      playoff_qualifier_count: 'Qualifiers must be at least the minimum group size.',
    });
    assert.deepStrictEqual(check({playoff_qualifier_count: '2', group_size_min: ''}), {});
  });

  await t.test('the lobby size stops at the seed code limit', () => {
    const over = check({group_size_max: '256'}).group_size_max;
    assert.strictEqual(over, 'At most %(max)s.');
    assert.strictEqual(check({group_size_max: '255'}).group_size_max, undefined);
  });

  await t.test('the free-for-all rules run on the phase-two fields', () => {
    assert.deepStrictEqual(check({point_table: ''}), {point_table: 'Add points for at least place 1.'});
    assert.deepStrictEqual(check({group_size_max: ''}), {group_size_max: 'Required for Free-for-All.'});
    assert.strictEqual(
      check({group_size_min: '5', group_size_max: '4', playoff_qualifier_count: '16'}).group_size_min,
      'Must not be larger than the max. group size (%(n)s).'
    );
    assert.strictEqual(
      check({advancement_count: '4'}).advancement_count,
      'Fewer than %(n)s must advance from the smallest group (%(n)s players).'
    );
  });

  await t.test('the free-for-all fields are not checked without playoffs', () => {
    assert.deepStrictEqual(check({playoff_enabled: false, point_table: '', group_size_max: ''}), {});
  });

  await t.test('the lobby sizes warn like a free-for-all group does', () => {
    const result = rules.validate(
      basics(Object.assign({}, HS_PLAYOFFS, {point_table: '10'})),
      CTX
    );
    assert.ok(result.warnings.point_table);
  });
});

test('stepSummary of the playoffs step', () => {
  assert.deepStrictEqual(summaryOf(3, {game_format: 'ONE_V_ONE', elimination_mode: 'SINGLE_ELIMINATION'}), []);
  assert.deepStrictEqual(summaryOf(3, {}), ['Depends on the format']);
  assert.deepStrictEqual(summaryOf(3, Object.assign({}, RR_PLAYOFFS, {playoff_enabled: false})), ['No playoffs']);
  assert.deepStrictEqual(summaryOf(3, RR_PLAYOFFS), ['3 groups, top 2 each']);
  assert.deepStrictEqual(
    summaryOf(3, Object.assign({}, RR_PLAYOFFS, {playoff_qualifiers_per_group: '1'})),
    ['3 groups, the best one each']
  );
  assert.deepStrictEqual(summaryOf(3, Object.assign({}, RR_PLAYOFFS, {playoff_group_count: ''})), ['Playoffs']);
  assert.deepStrictEqual(
    summaryOf(3, Object.assign({}, RR_PLAYOFFS, {playoff_group_count: '1'})),
    ['One group, top 2']
  );
  assert.deepStrictEqual(
    summaryOf(3, Object.assign({}, RR_PLAYOFFS, {playoff_group_count: '1', playoff_qualifiers_per_group: '1'})),
    ['One group, the best one']
  );
  assert.deepStrictEqual(summaryOf(3, HS_PLAYOFFS), ['Score sorting', 'Top 16 of the leaderboard']);
  assert.deepStrictEqual(summaryOf(3, Object.assign({}, HS_PLAYOFFS, {playoff_qualifier_count: 'x'})), ['Score sorting', 'Playoffs']);
});

function previewOf(values) {
  const segments = rules.playoffPreview(values);
  return segments && segments.map((s) => s.sep + rules.format(s.msgid, s.params)).join('');
}

test('playoffPreview of a round robin phase', async (t) => {
  await t.test('names the groups, the qualifiers and the bracket', () => {
    assert.strictEqual(
      previewOf(RR_PLAYOFFS),
      '12 players · 3 groups of 4 · the best 2 → 6 qualifiers → bracket with 8 places, 2 byes'
    );
  });

  await t.test('counts byes and their absence', () => {
    assert.strictEqual(
      previewOf(Object.assign({}, RR_PLAYOFFS, {max_players: '16', playoff_group_count: '4'})),
      '16 players · 4 groups of 4 · the best 2 → 8 qualifiers → bracket with 8 places, no byes'
    );
    assert.strictEqual(
      previewOf(Object.assign({}, RR_PLAYOFFS, {max_players: '14', playoff_group_count: '7', playoff_qualifiers_per_group: '1'})),
      '14 players · 7 groups of 2 · the best one → 7 qualifiers → bracket with 8 places, 1 bye'
    );
  });

  await t.test('groups of unequal size show their range', () => {
    assert.strictEqual(
      previewOf(Object.assign({}, RR_PLAYOFFS, {max_players: '13'})),
      '13 players · 3 groups of 4 to 5 · the best 2 → 6 qualifiers → bracket with 8 places, 2 byes'
    );
  });

  await t.test('teams are counted as teams', () => {
    assert.strictEqual(
      previewOf(Object.assign({}, RR_PLAYOFFS, {contestant_type: 'TEAM', max_teams: '12', max_players: ''})),
      '12 teams · 3 groups of 4 · the best 2 → 6 qualifiers → bracket with 8 places, 2 byes'
    );
  });

  await t.test('without a maximum the sentence leaves out the sizes', () => {
    assert.strictEqual(
      previewOf(Object.assign({}, RR_PLAYOFFS, {max_players: ''})),
      '3 groups · the best 2 → 6 qualifiers → bracket with 8 places, 2 byes'
    );
  });

  await t.test('one group is named in the singular', () => {
    assert.strictEqual(
      previewOf(Object.assign({}, RR_PLAYOFFS, {playoff_group_count: '1'})),
      '12 players · One group of 12 · the best 2 → 2 qualifiers → bracket with 2 places, no byes'
    );
    assert.strictEqual(
      previewOf(Object.assign({}, RR_PLAYOFFS, {playoff_group_count: '1', max_players: ''})),
      'One group · the best 2 → 2 qualifiers → bracket with 2 places, no byes'
    );
  });

  await t.test('incomplete settings give no preview', () => {
    assert.strictEqual(previewOf(Object.assign({}, RR_PLAYOFFS, {playoff_group_count: ''})), null);
    assert.strictEqual(previewOf(Object.assign({}, RR_PLAYOFFS, {playoff_group_count: '0'})), null);
    assert.strictEqual(previewOf(Object.assign({}, RR_PLAYOFFS, {playoff_enabled: false})), null);
  });
});

test('playoffPreview: double elimination with too few qualifiers', async (t) => {
  const DE = Object.assign({}, RR_PLAYOFFS, {
    playoff_group_count: '2',
    playoff_qualifiers_per_group: '1',
    playoff_elimination_mode: 'DOUBLE_ELIMINATION',
  });

  await t.test('double knockout below four previews the single elimination fallback', () => {
    assert.strictEqual(
      previewOf(DE),
      '12 players · 2 groups of 6 · the best one → 2 qualifiers → bracket with 2 places, no byes · double elimination runs as single elimination (fewer than 4)'
    );
    const segments = rules.playoffPreview(DE);
    assert.strictEqual(
      segments[segments.length - 1].msgid,
      'double elimination runs as single elimination (fewer than 4)'
    );
    assert.strictEqual(segments.some((s) => s.bad), false);
  });

  await t.test('four qualifiers give the normal sentence', () => {
    const four = Object.assign({}, DE, {playoff_qualifiers_per_group: '2'});
    assert.strictEqual(
      previewOf(four),
      '12 players · 2 groups of 6 · the best 2 → 4 qualifiers → bracket with 4 places, no byes'
    );
    assert.strictEqual(rules.playoffPreview(four).some((s) => s.bad), false);
  });

  await t.test('single elimination is not affected', () => {
    const single = Object.assign({}, DE, {playoff_elimination_mode: 'SINGLE_ELIMINATION'});
    assert.match(previewOf(single), /bracket with 2 places, no byes$/);
    assert.doesNotMatch(previewOf(single), /runs as single elimination/);
  });
});

test('playoffPreview of a highscore phase', async (t) => {
  await t.test('names the qualifiers, the lobbies and the advancers', () => {
    assert.strictEqual(
      previewOf(HS_PLAYOFFS),
      'Up to 48 players · the best 16 → 4 lobbies of 4 → each 2 advance'
    );
  });

  await t.test('lobbies of unequal size show their range', () => {
    assert.strictEqual(
      previewOf(Object.assign({}, HS_PLAYOFFS, {playoff_qualifier_count: '10'})),
      'Up to 48 players · the best 10 → 3 lobbies of 3 to 4 → each 2 advance'
    );
  });

  await t.test('without lobby sizes it stops at the qualifiers', () => {
    assert.strictEqual(
      previewOf(Object.assign({}, HS_PLAYOFFS, {group_size_max: '', advancement_count: ''})),
      'Up to 48 players · the best 16'
    );
  });

  await t.test('without a maximum the sentence starts at the qualifiers', () => {
    assert.strictEqual(
      previewOf(Object.assign({}, HS_PLAYOFFS, {max_players: ''})),
      'the best 16 → 4 lobbies of 4 → each 2 advance'
    );
  });

  await t.test('no qualifiers, no preview', () => {
    assert.strictEqual(previewOf(Object.assign({}, HS_PLAYOFFS, {playoff_qualifier_count: ''})), null);
  });
});

test('a change of format resets the playoff settings visibly', async (t) => {
  const ctx = {validCombinations: VALID_COMBINATIONS};

  await t.test('round robin to single knockout', () => {
    const {values, notices} = rules.dependentChange(RR_PLAYOFFS, 'elimination_mode', 'SINGLE_ELIMINATION', ctx);
    assert.strictEqual(values.elimination_mode, 'SINGLE_ELIMINATION');
    assert.strictEqual(values.playoff_enabled, false);
    assert.strictEqual(values.playoff_group_count, '');
    assert.strictEqual(values.playoff_qualifiers_per_group, '');
    assert.strictEqual(values.playoff_elimination_mode, null);
    assert.strictEqual(values.playoff_release_mode, null);
    assert.strictEqual(notices.length, 1);
    assert.strictEqual(notices[0].msgid, 'Playoff settings reset. They do not fit the new format.');
    assert.strictEqual(notices[0].undo.playoff_enabled, true);
    assert.strictEqual(notices[0].undo.playoff_group_count, '3');
    assert.strictEqual(notices[0].undo.elimination_mode, 'ROUND_ROBIN');
  });

  await t.test('highscore to free-for-all', () => {
    const {values, notices} = rules.dependentChange(HS_PLAYOFFS, 'game_format', 'FREE_FOR_ALL', ctx);
    assert.strictEqual(values.playoff_enabled, false);
    assert.strictEqual(values.playoff_qualifier_count, '');
    assert.ok(notices.some((n) => n.msgid.startsWith('Playoff settings reset')));
  });

  await t.test('highscore to round robin', () => {
    const {values, notices} = rules.dependentChange(HS_PLAYOFFS, 'game_format', 'ONE_V_ONE', ctx);
    assert.strictEqual(values.elimination_mode, null);
    assert.strictEqual(values.playoff_enabled, false);
    assert.ok(notices.some((n) => n.undo && n.undo.playoff_qualifier_count === '16'));
  });

  await t.test('a change within the playoff kind keeps the settings', () => {
    const same = rules.dependentChange(RR_PLAYOFFS, 'elimination_mode', 'ROUND_ROBIN', ctx);
    assert.strictEqual(same.values.playoff_enabled, true);
    assert.deepStrictEqual(same.notices, []);
  });

  await t.test('nothing to reset without playoff settings', () => {
    const plain = {game_format: 'ONE_V_ONE', elimination_mode: 'ROUND_ROBIN', playoff_enabled: false};
    const {values, notices} = rules.dependentChange(plain, 'elimination_mode', 'SINGLE_ELIMINATION', ctx);
    assert.strictEqual(values.elimination_mode, 'SINGLE_ELIMINATION');
    assert.deepStrictEqual(notices, []);
  });

  await t.test('a round robin switch from single knockout starts without settings', () => {
    const {values, notices} = rules.dependentChange(
      {game_format: 'ONE_V_ONE', elimination_mode: 'SINGLE_ELIMINATION', playoff_enabled: true},
      'elimination_mode', 'ROUND_ROBIN', ctx
    );
    assert.strictEqual(values.elimination_mode, 'ROUND_ROBIN');
    assert.deepStrictEqual(notices, []);
  });
});

test('ffaCutMissing mirrors the server table', () => {
  const ffa = {
    contestant_type: 'SOLO',
    game_format: 'FREE_FOR_ALL',
    elimination_mode: 'SINGLE_ELIMINATION',
  };
  const hs = {
    contestant_type: 'SOLO',
    game_format: 'HIGHSCORE',
    elimination_mode: null,
    playoff_enabled: true,
    playoff_elimination_mode: 'SINGLE_ELIMINATION',
  };
  const counts = (extra) => Object.assign({
    max_players: null, max_teams: null, playoff_qualifier_count: null,
    advancement_count: null, group_size_max: 4,
  }, extra);
  const de = {elimination_mode: 'DOUBLE_ELIMINATION'};

  // prettier-ignore
  const rows = [
    ['de-single-lobby', Object.assign({}, ffa, de), counts({max_players: 4}), true],
    ['se-no-bound', ffa, counts(), true],
    ['se-bound-above-lobby', ffa, counts({max_players: 8}), true],
    ['se-bound-in-lobby', ffa, counts({max_players: 4}), false],
    ['team-bound-above-lobby', Object.assign({}, ffa, {contestant_type: 'TEAM'}), counts({max_teams: 8}), true],
    ['team-bound-in-lobby', Object.assign({}, ffa, {contestant_type: 'TEAM'}), counts({max_teams: 4}), false],
    ['team-no-bound', Object.assign({}, ffa, {contestant_type: 'TEAM'}), counts(), true],
    ['playoff-above-lobby', hs, counts({playoff_qualifier_count: 8}), true],
    ['playoff-in-lobby', hs, counts({playoff_qualifier_count: 4}), false],
    ['playoff-de-single-lobby', Object.assign({}, hs, {playoff_elimination_mode: 'DOUBLE_ELIMINATION'}), counts({playoff_qualifier_count: 4}), true],
    ['cut-set', ffa, counts({advancement_count: 1}), false],
    ['no-group-max', ffa, counts({group_size_max: null}), false],
    ['non-ffa', Object.assign({}, ffa, {game_format: 'ONE_V_ONE'}), counts(), false],
    ['highscore-without-playoff', Object.assign({}, hs, {playoff_enabled: false}), counts({playoff_qualifier_count: 8}), false],
  ];
  for (const [name, values, c, expected] of rows) {
    assert.strictEqual(rules.ffaCutMissing(values, c), expected, name);
  }
});

const EDIT_EXEMPT = [
  'min_players', 'max_players', 'min_teams', 'max_teams',
  'min_players_in_team', 'max_players_in_team', 'group_size_min',
  'group_size_max', 'advancement_count', 'point_table', 'start_time',
];
const MIN_MAX_PAIRS = [
  ['min_players', 'max_players'],
  ['min_teams', 'max_teams'],
  ['min_players_in_team', 'max_players_in_team'],
];
const AT_MOST = 'At most %(max)s.';
const MIN_ABOVE_MAX = 'Must be at least "%(other)s" (%(n)s).';

function editCtx(storedValues, extra) {
  return Object.assign({
    storedValues,
    editExemptFields: EDIT_EXEMPT,
    minMaxPairs: MIN_MAX_PAIRS,
    lockedFields: [],
  }, extra);
}

function editErrors(values, ctx) {
  const merged = basics(values);
  const found = rules.validate(merged, Object.assign({}, CTX, {requireStructure: false})).errors;
  return rules.dropEditExemptErrors(found, merged, ctx);
}

function idsOf(errors) {
  return Object.fromEntries(Object.entries(errors).map(([k, v]) => [k, v.msgid]));
}

test('canSubmitFromStep: edit allows every step, create only review', () => {
  for (let step = 0; step < rules.STEP_FIELDS.length; step++) {
    assert.strictEqual(rules.canSubmitFromStep('edit', step), true, `edit ${step}`);
    assert.strictEqual(
      rules.canSubmitFromStep('create', step),
      step === rules.STEP_FIELDS.length - 1,
      `create ${step}`
    );
  }
  assert.strictEqual(rules.canSubmitFromStep(undefined, 0), false);
});

test('isControlDisabled: a locked field stays disabled even when available', () => {
  const locked = ['name', 'elimination_mode'];
  assert.strictEqual(rules.isControlDisabled('elimination_mode', locked, false), true);
  assert.strictEqual(rules.isControlDisabled('name', locked, false), true);
  assert.strictEqual(rules.isControlDisabled('elimination_mode', locked, true), true);
});

test('isControlDisabled: an unlocked field follows the wanted state', () => {
  const locked = ['name', 'elimination_mode'];
  assert.strictEqual(rules.isControlDisabled('description', locked, false), false);
  assert.strictEqual(rules.isControlDisabled('description', locked, true), true);
  // Only the exact field name is locked.
  assert.strictEqual(rules.isControlDisabled('name_extra', locked, false), false);
  assert.strictEqual(rules.isControlDisabled('', locked, false), false);
});

test('isControlDisabled: no locked fields is the creation behaviour', () => {
  for (const locked of [undefined, null, [], 'elimination_mode', {elimination_mode: true}]) {
    assert.strictEqual(rules.isControlDisabled('elimination_mode', locked, false), false);
    assert.strictEqual(rules.isControlDisabled('elimination_mode', locked, true), true);
  }
  // A plain string is no list: no substring matching.
  assert.strictEqual(rules.isControlDisabled('mode', 'elimination_mode', false), false);
});

test('isControlDisabled: always returns a boolean', () => {
  assert.strictEqual(rules.isControlDisabled('a', ['a'], undefined), true);
  assert.strictEqual(rules.isControlDisabled('a', [], undefined), false);
  assert.strictEqual(rules.isControlDisabled('a', [], 1), true);
  assert.strictEqual(rules.isControlDisabled('a', [], 0), false);
});

test('controller: every write that can enable a field control goes through isControlDisabled', () => {
  const source = fs.readFileSync(
    path.join(__dirname, '../../byceps/static/behavior/lan_tournament_create_wizard.js'),
    'utf8'
  );
  const writes = [...source.matchAll(/([\w.]+)\.disabled = ([^;]+);/g)];
  // The Save button is no field control; writing `true` only disables.
  const enabling = writes.filter(
    ([, target, value]) => target !== 'submitBtn' && value.trim() !== 'true'
  );
  // The mode cards (paintChoices), the captain check-in option
  // (paintCheckinMode), the scope toggle (applyScopes), the contestant, mode
  // and FFA mode selects with the mode options (paintModeSelects), the sort
  // order and playoff selects (paintChoiceSelects), the team
  // size presets (paintTeamPresets), the limit switches (paintLimitSwitches) and
  // the participant view's join button (participantView).
  assert.strictEqual(enabling.length, 11);
  for (const [write, , value] of enabling) {
    assert.match(value.trim(), /^Rules\.isControlDisabled\(/, write);
  }
});

test('dropEditExemptErrors: unchanged legacy count keeps no error', () => {
  const solo = {contestant_type: 'SOLO', min_players: '2', max_players: '5000'};
  const raw = rules.validate(basics(solo), Object.assign({}, CTX, {requireStructure: false})).errors;
  assert.deepStrictEqual(idsOf(raw), {max_players: AT_MOST});

  const stored = {min_players: '2', max_players: '5000'};
  assert.deepStrictEqual(editErrors(solo, editCtx(stored)), {});
  // Leading zeros and padding do not make a stored number "changed".
  assert.deepStrictEqual(
    editErrors(Object.assign({}, solo, {max_players: ' 05000 '}), editCtx(stored)),
    {}
  );
});

test('dropEditExemptErrors: a changed legacy count keeps its error', () => {
  const stored = {min_players: '2', max_players: '5000'};
  const values = {contestant_type: 'SOLO', min_players: '2', max_players: '6000'};

  assert.deepStrictEqual(idsOf(editErrors(values, editCtx(stored))), {max_players: AT_MOST});
});

test('dropEditExemptErrors: a field outside the exempt list keeps its error', () => {
  const values = {contestant_type: 'SOLO', name: ''};
  const stored = {name: ''};

  assert.deepStrictEqual(
    idsOf(editErrors(values, editCtx(stored))),
    {name: 'Please enter a name.'}
  );
});

test('dropEditExemptErrors: a stored value that is not given exempts nothing', () => {
  const ffa = {
    contestant_type: 'SOLO',
    game_format: 'FREE_FOR_ALL',
    elimination_mode: 'SINGLE_ELIMINATION',
    group_size_min: '2',
    group_size_max: '',
    advancement_count: '1',
    point_table: '10, 5',
  };
  const stored = {
    group_size_min: '2', advancement_count: '1', point_table: '10, 5',
  };

  assert.deepStrictEqual(
    idsOf(editErrors(ffa, editCtx(stored))),
    {group_size_max: 'Required for Free-for-All.'}
  );
  // A stored blank is a stored value: the server forgives it as well.
  assert.deepStrictEqual(
    editErrors(ffa, editCtx(Object.assign({group_size_max: ''}, stored))),
    {}
  );
});

test('dropEditExemptErrors: changed min keeps the pair error on max', () => {
  const stored = {min_players: '2', max_players: '5'};
  const values = {contestant_type: 'SOLO', min_players: '10', max_players: '5'};

  const errors = editErrors(values, editCtx(stored));

  assert.deepStrictEqual(Object.keys(errors), ['max_players']);
  assert.strictEqual(errors.max_players.msgid, MIN_ABOVE_MAX);
  assert.deepStrictEqual(errors.max_players.params, {other: 'Min. players', n: 10});
});

test('dropEditExemptErrors: changed min replaces the legacy error on max by the pair error', () => {
  const stored = {min_players: '2', max_players: '5000'};
  const values = {contestant_type: 'SOLO', min_players: '6000', max_players: '5000'};

  const errors = editErrors(values, editCtx(stored));

  assert.deepStrictEqual(idsOf(errors), {min_players: AT_MOST, max_players: MIN_ABOVE_MAX});
  assert.deepStrictEqual(errors.max_players.params, {other: 'Min. players', n: 6000});
});

test('dropEditExemptErrors: unchanged min and max drop a legacy pair error', () => {
  const stored = {min_players: '8', max_players: '5'};
  const values = {contestant_type: 'SOLO', min_players: '8', max_players: '5'};
  const raw = rules.validate(basics(values), Object.assign({}, CTX, {requireStructure: false})).errors;
  assert.deepStrictEqual(idsOf(raw), {max_players: MIN_ABOVE_MAX});

  assert.deepStrictEqual(editErrors(values, editCtx(stored)), {});
});

test('dropEditExemptErrors: locked fields carry no errors', () => {
  const values = {contestant_type: 'SOLO', name: '', category: 'bogus', min_players: 'x'};
  const ctx = editCtx({}, {lockedFields: ['name', 'category']});

  assert.deepStrictEqual(idsOf(editErrors(values, ctx)), {min_players: 'Whole numbers from 1 only.'});
});

test('dropEditExemptErrors: unchanged point table compares parsed values', () => {
  const TOO_HIGH = 'Points may be at most %(max)s.';
  const ffa = (point_table) => ({
    contestant_type: 'SOLO',
    game_format: 'FREE_FOR_ALL',
    elimination_mode: 'SINGLE_ELIMINATION',
    group_size_min: '2',
    group_size_max: '4',
    advancement_count: '1',
    point_table,
  });
  const stored = {
    point_table: '10, 7, 1000000000',
    group_size_min: '2',
    group_size_max: '4',
    advancement_count: '1',
  };
  const raw = rules.validate(basics(ffa('10,07 , 1000000000')), Object.assign({}, CTX, {requireStructure: false})).errors;
  assert.deepStrictEqual(idsOf(raw), {point_table: TOO_HIGH});

  // Spacing and leading zeros differ, the parsed table does not.
  assert.deepStrictEqual(editErrors(ffa('10,07 , 1000000000'), editCtx(stored)), {});
  // A changed place keeps the error.
  assert.deepStrictEqual(
    idsOf(editErrors(ffa('10, 8, 1000000000'), editCtx(stored))),
    {point_table: TOO_HIGH}
  );
  // So does a longer table.
  assert.deepStrictEqual(
    idsOf(editErrors(ffa('10, 7, 1000000000, 1'), editCtx(stored))),
    {point_table: TOO_HIGH}
  );
});

test('dropEditExemptErrors: unchanged start time compares to the minute', () => {
  const errors = {start_time: {msgid: 'Not a valid date.', params: {}}};
  const same = (value, stored) => rules.dropEditExemptErrors(
    errors, {start_time: value}, editCtx({start_time: stored})
  );

  assert.deepStrictEqual(same('2026-10-17T14:00', '2026-10-17T14:00'), {});
  assert.deepStrictEqual(same('2026-10-17 14:00:30', '2026-10-17T14:00'), {});
  assert.deepStrictEqual(Object.keys(same('2026-10-17T14:01', '2026-10-17T14:00')), ['start_time']);
  assert.deepStrictEqual(same('', ''), {});
  assert.deepStrictEqual(Object.keys(same('', '2026-10-17T14:00')), ['start_time']);
});

test('dropEditExemptErrors: returns a new map and leaves the input alone', () => {
  const errors = {max_players: {msgid: AT_MOST, params: {max: 1024}}, name: {msgid: 'x', params: {}}};
  const ctx = editCtx({max_players: '5000'}, {lockedFields: ['name']});

  const result = rules.dropEditExemptErrors(errors, {max_players: '5000'}, ctx);

  assert.deepStrictEqual(result, {});
  assert.deepStrictEqual(Object.keys(errors), ['max_players', 'name']);
  assert.deepStrictEqual(rules.dropEditExemptErrors(undefined, undefined, undefined), {});
});

test('detail numbers have the ranges of the server', async (t) => {
  const cases = {
    max_substitutes: ['-1', '33', '0', '32'],
    attempts: ['0', '100', '1', '99'],
    match_minutes: ['0', '1441', '1', '1440'],
    changeover_minutes: ['-1', '241', '0', '240'],
    parallel_matches: ['0', '1025', '1', '1024'],
    playoff_break_minutes: ['-1', '1441', '0', '1440'],
  };
  for (const [field, [low, high, min, max]] of Object.entries(cases)) {
    await t.test(field, () => {
      const of = (value) => errorsOf({[field]: value})[field];
      assert.strictEqual(of(low).msgid, 'Number must be at least %(min)s.');
      assert.strictEqual(of(high).msgid, 'At most %(max)s.');
      assert.strictEqual(of(min), undefined);
      assert.strictEqual(of(max), undefined);
      assert.strictEqual(of('x').msgid, 'Whole numbers only.');
      assert.strictEqual(of(''), undefined);
    });
  }
});

test('details of another format or type are not checked', () => {
  assert.strictEqual(
    errorsOf({contestant_type: 'SOLO', max_substitutes: '99'}).max_substitutes,
    undefined);
  assert.strictEqual(
    errorsOf({game_format: 'ONE_V_ONE', attempts: '0'}).attempts, undefined);
  assert.strictEqual(
    errorsOf({game_format: 'HIGHSCORE', map_pool: 'x'.repeat(2001)}).map_pool,
    undefined);
  assert.strictEqual(
    errorsOf({game_format: 'ONE_V_ONE', map_pool: 'x'.repeat(2001)})
      .map_pool.msgid,
    'At most %(max)d characters – currently %(length)d.');
});

test('the planned end must be after the start', () => {
  const end = (planned_end) => errorsOf({
    start_time: '2026-10-03T14:00', planned_end,
  }).planned_end;
  assert.strictEqual(end('2026-10-03T14:00').msgid, 'The end must be after the start.');
  assert.strictEqual(end('2026-10-03T13:59').msgid, 'The end must be after the start.');
  assert.strictEqual(end('2026-10-04T01:00'), undefined);
  assert.strictEqual(end(''), undefined);
});

test('a window must not close before it opens', () => {
  for (const [opens, closes] of [
    ['registration_opens_at', 'registration_closes_at'],
    ['checkin_opens_at', 'checkin_closes_at'],
  ]) {
    const errors = (value) => errorsOf({
      [opens]: '2026-10-03T14:00', [closes]: value,
    })[closes];
    assert.strictEqual(
      errors('2026-10-03T13:00').msgid, 'The end must not be before the start.');
    assert.strictEqual(errors('2026-10-03T14:00'), undefined);
  }
});

test('the bracket reset scope needs a 1v1 double knockout', () => {
  const reset = (values) => rules.applicableScopes(values).bracketReset;
  const de = {game_format: 'ONE_V_ONE', elimination_mode: 'DOUBLE_ELIMINATION'};
  assert.strictEqual(reset(de), true);
  assert.strictEqual(
    reset({game_format: 'ONE_V_ONE', elimination_mode: 'SINGLE_ELIMINATION'}), false);
  assert.strictEqual(
    reset({game_format: 'FREE_FOR_ALL', elimination_mode: 'DOUBLE_ELIMINATION'}), false);
  const rr = {
    game_format: 'ONE_V_ONE', elimination_mode: 'ROUND_ROBIN',
    playoff_elimination_mode: 'DOUBLE_ELIMINATION',
  };
  assert.strictEqual(reset(rr), false);
  assert.strictEqual(reset(Object.assign({playoff_enabled: true}, rr)), true);
});

// A blank new form as the controller reads it.
const BLANK = {
  name: '', game: '', category: 'MAIN', description: '', ruleset: '',
  image_id: '', image_url: '', image_alt_text: '', contestant_type: null,
  game_format: null, elimination_mode: null, seeding_method: null,
  participation_prizes: false, min_players: '', max_players: '',
  min_teams: '', max_teams: '', min_players_in_team: '',
  max_players_in_team: '', max_substitutes: '',
  team_search: false, coin_cost: '0', best_of: '', best_of_semifinal: '',
  best_of_final: '', best_of_third_place: '', consolation_round: false,
  map_pool: '', side_choice: '', map_veto: false, use_bracket_reset: true,
  result_kind: '', score_ordering: null, attempts: '', aggregation: '',
  submission_deadline: '', tie_rule: '', screenshot_required: false,
  orga_verification: false, point_table: '', group_size_min: '',
  group_size_max: '', advancement_count: '', points_carry_to_losers: false,
  playoff_enabled: false, playoff_group_count: '',
  playoff_qualifiers_per_group: '', playoff_qualifier_count: '',
  playoff_elimination_mode: null, playoff_release_mode: null, start_time: '',
  planned_end: '', match_minutes: '', changeover_minutes: '',
  parallel_matches: '', playoff_break_minutes: '', registration_opens_at: '',
  registration_closes_at: '', checkin_opens_at: '', checkin_closes_at: '',
  checkin_mode: '', no_show_rule: '', late_signup: false, reminders: false,
  onsite_only: false, orga_screen_names: '', contact: '', discord: '',
  internal_notes: '',
};

const withValues = (over) => Object.assign({}, BLANK, over);

// Status of step `i` seen from another step, left or not.
function statusOf(i, over, errors, options) {
  const state = Object.assign(
    {step: (i + 1) % 7, visited: {[i]: true}, values: withValues(over)},
    options
  );
  return rules.stepStatus(i, state, errors || {});
}

const FFA = {game_format: 'FREE_FOR_ALL', elimination_mode: 'SINGLE_ELIMINATION'};

const MARK_CASES = [
  // [step, values that fill it, an error field on it]
  [0, {name: 'Cup'}, 'name'],
  [1, {
    contestant_type: 'SOLO', game_format: 'ONE_V_ONE',
    elimination_mode: 'SINGLE_ELIMINATION',
  }, 'elimination_mode'],
  [2, {contestant_type: 'SOLO', max_players: '16'}, 'max_players'],
  [3, Object.assign({point_table: '10,5', group_size_max: '4'}, FFA),
    'group_size_max'],
  [4, {start_time: '2026-10-03T14:00'}, 'start_time'],
  [5, {contact: 'Desk'}, 'contact'],
];

test('a check mark needs a filled step', async (t) => {
  for (const [i, filled, field] of MARK_CASES) {
    await t.test(`step ${i + 1}: opened only, filled, cleared, invalid`, () => {
      assert.strictEqual(statusOf(i, {}), 'todo');
      assert.strictEqual(statusOf(i, filled), 'done');
      assert.strictEqual(statusOf(i, {}), 'todo');
      const errors = {[field]: {msgid: 'x'}};
      assert.strictEqual(statusOf(i, filled, errors), 'err');
    });
    await t.test(`step ${i + 1}: restored`, () => {
      // A new form: not left, no mark, whatever an old session says of it.
      assert.strictEqual(statusOf(i, filled, {}, {visited: {}}), 'todo');
      assert.strictEqual(statusOf(i, {}, {}, {visited: {[i]: true}}), 'todo');
      // Saved values need no visit, and a saved blank still has no mark.
      const stored = {visited: {}, stored: true};
      assert.strictEqual(statusOf(i, filled, {}, stored), 'done');
      assert.strictEqual(statusOf(i, {}, {}, stored), 'todo');
    });
  }
  await t.test('step 7 never has a mark', () => {
    for (const over of [{}, {name: 'Cup', save_as_template: true}]) {
      assert.strictEqual(statusOf(6, over), 'todo');
      assert.strictEqual(statusOf(6, over, {}, {stored: true}), 'todo');
    }
  });
});

test('required steps need every required field', () => {
  assert.strictEqual(statusOf(0, {name: 'Cup', category: ''}), 'todo');
  assert.strictEqual(
    statusOf(1, {contestant_type: 'SOLO', game_format: 'ONE_V_ONE'}), 'todo');
  assert.strictEqual(statusOf(3, Object.assign({point_table: '10'}, FFA)), 'todo');
  const rr = {
    game_format: 'ONE_V_ONE', elimination_mode: 'ROUND_ROBIN',
    playoff_enabled: true, playoff_group_count: '2',
    playoff_qualifiers_per_group: '1',
    playoff_elimination_mode: 'SINGLE_ELIMINATION',
  };
  assert.strictEqual(statusOf(3, rr), 'todo');
  assert.strictEqual(
    statusOf(3, Object.assign({playoff_release_mode: 'MANUAL'}, rr)), 'done');
});

test('defaults, switches and hidden fields do not fill a step', () => {
  const de = {game_format: 'ONE_V_ONE', elimination_mode: 'DOUBLE_ELIMINATION'};
  assert.strictEqual(statusOf(2, {contestant_type: 'SOLO'}), 'todo');
  assert.strictEqual(statusOf(2, {coin_cost: ''}), 'todo');
  assert.strictEqual(statusOf(2, {coin_cost: '2'}), 'done');
  assert.strictEqual(statusOf(3, de), 'todo');
  assert.strictEqual(
    statusOf(3, Object.assign({use_bracket_reset: false}, de)), 'done');
  // Left over from another type or format.
  assert.strictEqual(
    statusOf(2, {contestant_type: 'SOLO', max_teams: '8'}), 'todo');
  assert.strictEqual(
    statusOf(3, Object.assign({attempts: '3', point_table: '1'}, de)), 'todo');
  // Shown for single elimination only.
  assert.strictEqual(
    statusOf(3, Object.assign({consolation_round: true}, de)), 'todo');
  assert.strictEqual(statusOf(3, {
    game_format: 'ONE_V_ONE', elimination_mode: 'SINGLE_ELIMINATION',
    consolation_round: true,
  }), 'done');
});

test('the zone is the one that applies on the shown date', () => {
  const zone = (raw) => rules.zoneDetail(raw, 'Europe/Berlin', 'de-DE');
  assert.strictEqual(zone('2027-01-15T14:00'), 'MEZ, UTC+1');
  assert.strictEqual(zone('2027-07-15T14:00'), 'MESZ, UTC+2');
  assert.strictEqual(
    rules.zoneDetail('2027-07-15T14:00', 'Europe/Berlin', 'en'), 'CEST, UTC+2');
  assert.strictEqual(
    rules.zoneDetail('2027-07-15T14:00', 'Asia/Kolkata', 'de-DE'),
    'UTC+5:30');
  // The hour that does not exist and the hour that happens twice.
  for (const raw of ['2027-03-28T02:30', '2027-10-31T02:30']) {
    assert.match(zone(raw), /^ME(S)?Z, UTC\+[12]$/);
  }
  assert.strictEqual(zone(''), '');
  assert.strictEqual(rules.zoneDetail('2027-07-15T14:00', 'No/Where', 'de'), '');
});

test('unsaved entries and the undo of a format change', () => {
  const before = {name: 'Cup', game_format: 'ONE_V_ONE', x: false};
  assert.strictEqual(rules.sameEntries(before, Object.assign({}, before)), true);
  assert.strictEqual(
    rules.sameEntries(before, Object.assign({}, before, {x: true})), false);
  assert.strictEqual(rules.sameEntries(before, {name: 'Cup'}), false);
  const after = {name: 'Cup', game_format: 'HIGHSCORE', x: false};
  assert.deepStrictEqual(
    rules.changedValues(before, after), {game_format: 'ONE_V_ONE'});
});

test('the side summary lists open errors', async (t) => {
  const error = (msgid) => ({msgid, params: {}});
  const errors = {
    checkin_closes_at: error('The end must not be before the start.'),
    name: error('Please enter a name.'),
    game_format: error('Please choose a game format.'),
    point_table: error('Add points for at least place 1.'),
  };
  const values = withValues({checkin_closes_at: '2026-10-03T10:00'});
  const listed = (ctx) => rules.summaryErrors(errors, values, ctx)
    .map((entry) => [entry.field, entry.msgid]);

  await t.test('a blank new form: missing entries of opened steps only', () => {
    assert.deepStrictEqual(listed({opened: {0: true}}), [
      ['name', 'The tournament name is missing.'],
      ['checkin_closes_at', 'Check-in ends before it starts.'],
    ]);
  });
  await t.test('saved values list everything, in step order', () => {
    assert.deepStrictEqual(listed({stored: true, templateMode: true}), [
      ['name', 'The template name is missing.'],
      ['game_format', null],
      ['point_table', null],
      ['checkin_closes_at', 'Check-in ends before it starts.'],
    ]);
  });
});

test('the format reads as in the design', () => {
  const text = (over) => rules.formatParts(withValues(over))
    .map((part) => part.text || part.msgid).join(' · ');
  assert.strictEqual(text(FFA), 'FFA · Free-for-All');
  assert.strictEqual(
    text({game_format: 'HIGHSCORE', contestant_type: 'SOLO'}),
    'Solo · Highscore');
  assert.strictEqual(text({
    contestant_type: 'TEAM', max_players_in_team: '5',
    game_format: 'ONE_V_ONE', elimination_mode: 'SINGLE_ELIMINATION',
  }), '5v5 · Single elimination');
  assert.strictEqual(text({}), '');
});

test('a manual seeding list is edited, unless it is locked', () => {
  assert.strictEqual(
    rules.seedingActionMsgid('MANUAL', false), 'Edit seeding list');
  assert.strictEqual(
    rules.seedingActionMsgid('MANUAL', true), 'View seeding list');
  assert.strictEqual(
    rules.seedingActionMsgid('RANDOM', false), 'View seeding list');
});

test('the point table takes whole numbers only', () => {
  const ffa = {
    game_format: 'FREE_FOR_ALL',
    elimination_mode: 'SINGLE_ELIMINATION',
  };
  const errorFor = (points) =>
    errorsOf(Object.assign({point_table: points}, ffa)).point_table;
  assert.strictEqual(errorFor(['10', 'x']).msgid,
    'Point table must be comma-separated integers.');
  assert.strictEqual(errorFor(['10', '8.5']).msgid,
    'Point table must be comma-separated integers.');
  assert.strictEqual(errorFor(['10', '8']), undefined);
});

const DE_SIZE = 'Double elimination needs at least four contestants.';
const DOUBLE = {
  game_format: 'ONE_V_ONE',
  elimination_mode: 'DOUBLE_ELIMINATION',
};

test('double elimination: a maximum below 4 is an error at the maximum', () => {
  const solo = errorsOf(Object.assign({contestant_type: 'SOLO', max_players: '3'}, DOUBLE));
  assert.strictEqual(solo.max_players.msgid, DE_SIZE);
  const team = errorsOf(Object.assign({contestant_type: 'TEAM', max_teams: '2'}, DOUBLE));
  assert.strictEqual(team.max_teams.msgid, DE_SIZE);

  for (const over of [
    {max_players: '4'},
    {max_players: ''},
    {max_players: '3', elimination_mode: 'SINGLE_ELIMINATION'},
    {max_players: '3', game_format: 'FREE_FOR_ALL'},
  ]) {
    const found = errorsOf(Object.assign({contestant_type: 'SOLO'}, DOUBLE, over));
    assert.ok(!found.max_players || found.max_players.msgid !== DE_SIZE);
  }
});

test('double elimination: an unchanged stored pair still saves', () => {
  const values = Object.assign({contestant_type: 'SOLO', max_players: '3'}, DOUBLE);
  const stored = {max_players: '3', game_format: 'ONE_V_ONE'};
  assert.deepStrictEqual(
    editErrors(values, editCtx(Object.assign({elimination_mode: 'DOUBLE_ELIMINATION'}, stored))),
    {}
  );
  const changed = editErrors(
    values,
    editCtx(Object.assign({elimination_mode: 'SINGLE_ELIMINATION'}, stored))
  );
  assert.deepStrictEqual(idsOf(changed), {max_players: DE_SIZE});
});

test('isOutsideDays: only a local date beyond the party days', () => {
  const days = ['2027-04-02', '2027-04-05'];
  assert.strictEqual(rules.isOutsideDays('2027-03-20T10:00', days), true);
  assert.strictEqual(rules.isOutsideDays('2027-04-06T00:00', days), true);
  assert.strictEqual(rules.isOutsideDays('2027-04-02T00:00', days), false);
  assert.strictEqual(rules.isOutsideDays('2027-04-05T23:59', days), false);
  assert.strictEqual(rules.isOutsideDays('', days), false);
  assert.strictEqual(rules.isOutsideDays('2027-03-20T10:00', undefined), false);
});

function controller() {
  return fs.readFileSync(
    path.join(__dirname, '../../byceps/static/behavior/lan_tournament_create_wizard.js'),
    'utf8'
  );
}

test('controller: a step left by a link or by Back is recorded as visited', () => {
  const source = controller();
  for (const name of ['goBack', 'goToStep']) {
    const body = source.slice(source.indexOf(`function ${name}(`));
    assert.match(body.slice(0, body.indexOf('goTo(')), /state\.visited\[state\.step\] = true;/);
  }
});

test('controller: the quick setup leaves the simulation count unset', () => {
  const source = controller();
  const body = source.slice(source.indexOf('function setQuickTournament('));
  assert.match(body.slice(0, body.indexOf("t('Quick tournament set.')")), /state\.sim = null;/);
});

test('controller: the quick setup changes nothing while the format is locked', () => {
  const source = controller();
  const body = source.slice(source.indexOf('function setQuickTournament('));
  const guard = body.slice(0, body.indexOf('var preset'));
  assert.match(guard, /isControlDisabled\([\s\S]*t\('Format locked'\)[\s\S]*return;/);
});

test('controller: the review and the preview box use the lobby words', () => {
  const source = controller();
  assert.ok(!source.includes("'Group size'"));
  assert.ok(!source.includes("'Advancing per group'"));
  assert.ok(!source.includes("t('Sample group"));
  assert.ok(source.includes("t('Sample lobby with %(n)s %(unit)s'"));
});

// The controller needs a DOM, so its pure helpers are lifted out of the source.
function controllerHelpers() {
  const source = fs.readFileSync(
    path.join(__dirname, '../../byceps/static/behavior/lan_tournament_create_wizard.js'),
    'utf8'
  );
  const names = ['isOn', 'positiveOrZero', 'waitlistMode', 'rosterSum'];
  const bodies = names.map((name) => {
    const found = source.match(
      new RegExp(`^  function ${name}\\(.*?^  }$`, 'ms')
    );
    assert.ok(found, name);
    return found[0];
  });
  return new Function(`${bodies.join('\n')}\nreturn {${names.join(', ')}};`)();
}

test('step 3 holds both waitlist switches and the substitutes', () => {
  for (const field of ['waitlist_enabled', 'waitlist_auto_promote', 'max_substitutes']) {
    assert.ok(rules.STEP_FIELDS[2].includes(field), field);
  }
});

test('test_summary_waitlist_row', async (t) => {
  const {waitlistMode} = controllerHelpers();
  const on = {waitlist_enabled: true, waitlist_auto_promote: true};
  const limits = {SOLO: 'max_players', TEAM: 'max_teams'};

  for (const [type, limit] of Object.entries(limits)) {
    const other = limit === 'max_teams' ? 'max_players' : 'max_teams';
    const values = Object.assign(
      {contestant_type: type, [limit]: '8', [other]: ''}, on
    );

    await t.test(`${type}: no limit`, () => {
      for (const raw of ['', '0', 'x', undefined]) {
        assert.strictEqual(
          waitlistMode(Object.assign({}, values, {[limit]: raw, [other]: '8'})),
          'off'
        );
      }
    });
    await t.test(`${type}: automatic`, () => {
      assert.strictEqual(waitlistMode(values), 'automatic');
    });
    await t.test(`${type}: by an orga`, () => {
      assert.strictEqual(
        waitlistMode(Object.assign({}, values, {waitlist_auto_promote: false})),
        'orga'
      );
    });
    await t.test(`${type}: off`, () => {
      for (const auto of [true, false]) {
        assert.strictEqual(
          waitlistMode(Object.assign({}, values, {
            waitlist_enabled: false, waitlist_auto_promote: auto
          })),
          'off'
        );
      }
    });
  }

  await t.test('the review row is built for solo and team', () => {
    const source = fs.readFileSync(
      path.join(__dirname, '../../byceps/static/behavior/lan_tournament_create_wizard.js'),
      'utf8'
    );
    assert.match(
      source,
      /if \(scopes\.solo \|\| scopes\.team\) \{\s+people\.push\(row\(null, t\('Waitlist'\), waitlistText\(\)\)\);/
    );
  });
});

test('the roster sum needs two valid numbers', () => {
  const {rosterSum} = controllerHelpers();
  const range = rules.DETAIL_NUMBERS.max_substitutes;
  const sum = (active, substitutes) => rosterSum(
    {max_players_in_team: active, max_substitutes: substitutes}, 1024, range
  );

  assert.deepStrictEqual(sum('5', '2'), {active: 5, substitutes: 2, total: 7});
  assert.deepStrictEqual(sum('5', '0'), {active: 5, substitutes: 0, total: 5});
  for (const [active, substitutes] of [
    ['', '2'], ['5', ''], [undefined, '2'], ['0', '2'], ['1025', '2'],
    ['5', '33'], ['5', '-1'], ['5,5', '2'], ['5', 'x']
  ]) {
    assert.strictEqual(sum(active, substitutes), null, `${active}+${substitutes}`);
  }
});

const CONNECTOR = {
  game_format: 'ONE_V_ONE', elimination_mode: 'SINGLE_ELIMINATION',
  tmt2_enabled: true,
};
const SEVEN = 'de_ancient, de_anubis, de_dust2, de_inferno, de_mirage,\nde_nuke, de_overpass';
const connectorErrors = (values) => errorsOf(Object.assign({}, CONNECTOR, values));
const msgidOf = (error) => error && error.msgid;

test('the connector scopes follow the format and the switch', () => {
  const scopes = (values) => {
    const {tmt2, tmt2Off} = rules.applicableScopes(values);
    return [tmt2, tmt2Off];
  };
  assert.deepStrictEqual(scopes(CONNECTOR), [true, false]);
  assert.deepStrictEqual(
    scopes(Object.assign({}, CONNECTOR, {tmt2_enabled: false})), [false, true]);
  assert.deepStrictEqual(
    scopes(Object.assign({}, CONNECTOR, {game_format: 'HIGHSCORE'})), [false, false]);
  assert.strictEqual(rules.fieldApplies('side_choice', CONNECTOR), false);
  assert.strictEqual(rules.fieldApplies('tmt2_step_seconds', CONNECTOR), true);
  assert.strictEqual(
    rules.fieldApplies('tmt2_step_seconds', {game_format: 'ONE_V_ONE'}), false);
});

test('the connector refuses a best of seven', () => {
  const errors = connectorErrors({
    map_pool: SEVEN, best_of: '3', best_of_final: '7',
  });
  assert.strictEqual(
    msgidOf(errors.best_of_final), 'The TMT2 connector plays at most a best of 5.');
  assert.strictEqual(errors.best_of, undefined);
  assert.strictEqual(
    errorsOf({game_format: 'ONE_V_ONE', best_of_final: '7'}).best_of_final,
    undefined);
});

test('a hidden best of does not count for the connector', () => {
  const errors = connectorErrors({
    elimination_mode: 'DOUBLE_ELIMINATION', map_pool: 'de_dust2',
    best_of_third_place: '7',
  });
  assert.strictEqual(errors.best_of_third_place, undefined);
  assert.strictEqual(errors.map_pool, undefined);
});

test('the connector needs as many maps as the longest series', () => {
  const small = 'The TMT2 map pool has fewer maps than the series needs.';
  const pool = (map_pool, best_of_final) => msgidOf(
    connectorErrors({map_pool, best_of_final}).map_pool);
  assert.strictEqual(pool('', ''), small);
  assert.strictEqual(pool('de_dust2', ''), undefined);
  assert.strictEqual(pool('de_dust2, de_nuke, ', '3'), small);
  assert.strictEqual(pool('de_dust2,\r\nde_nuke\nde_inferno', '3'), undefined);
  const many = (n) => Array.from({length: n}, (_, i) => `de_m${i}`).join(',');
  assert.strictEqual(pool(many(16), ''), undefined);
  assert.strictEqual(
    pool(many(17), ''), 'The TMT2 map pool may hold at most 16 maps.');
});

test('the connector times are checked only while it is on', () => {
  const values = {
    map_pool: SEVEN, tmt2_first_step_minutes: '61', tmt2_step_seconds: '14',
    tmt2_ready_alert_minutes: '121',
  };
  const on = connectorErrors(values);
  assert.deepStrictEqual(on.tmt2_first_step_minutes.params, {max: 60});
  assert.deepStrictEqual(on.tmt2_step_seconds.params, {min: 15});
  assert.deepStrictEqual(on.tmt2_ready_alert_minutes.params, {max: 120});
  const off = connectorErrors(Object.assign({}, values, {tmt2_enabled: false}));
  for (const field of Object.keys(values).filter((f) => f.startsWith('tmt2_'))) {
    assert.strictEqual(off[field], undefined, field);
  }
});

test('only a pool size error gets the short side summary', () => {
  const summary = (values) => rules.summaryErrors(
    errorsOf(values), values, {stored: true, opened: {}}
  ).find((entry) => entry.field === 'map_pool');
  assert.strictEqual(
    summary(Object.assign({}, CONNECTOR, {map_pool: ''})).msgid,
    'The map pool does not fit the series.');
  assert.strictEqual(
    summary({game_format: 'ONE_V_ONE', map_pool: 'x'.repeat(2001)}).msgid, null);
});
