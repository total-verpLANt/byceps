/*
 * DOM-free rules of the tournament creation wizard.
 *
 * This is convenience only. The server (`validate_tournament_settings` and
 * the create form) is the actual gate: every rule here has a server twin
 * and the final POST re-validates everything.
 *
 * Messages are English msgids plus params. The caller translates them.
 * Params that name a label (`other`, `mode`, `format`, `type`) hold the
 * English label msgid and need translating too.
 *
 * Node: `module.exports`. Browser: the global `LtCreateWizardRules`.
 */
(function (root, factory) {
  if (typeof module === 'object' && module.exports) {
    module.exports = factory();
  } else {
    root.LtCreateWizardRules = factory();
  }
})(typeof self !== 'undefined' ? self : this, function () {
  'use strict';

  var STEP_FIELDS = [
    [
      'name', 'game', 'category', 'description', 'ruleset', 'image',
      'image_id', 'image_url', 'image_alt_text'
    ],
    [
      'contestant_type', 'game_format', 'elimination_mode', 'seeding_method',
      'participation_prizes'
    ],
    [
      'req_map', 'min_players_in_team', 'max_players_in_team',
      'max_substitutes', 'team_search',
      'waitlist_enabled', 'waitlist_auto_promote', 'min_players',
      'max_players', 'coin_cost', 'min_teams', 'max_teams'
    ],
    [
      'best_of', 'best_of_semifinal', 'best_of_final', 'best_of_third_place',
      'consolation_round', 'map_pool', 'side_choice', 'map_veto',
      'use_bracket_reset', 'result_kind', 'score_ordering', 'attempts',
      'aggregation', 'submission_deadline', 'tie_rule',
      'screenshot_required', 'orga_verification', 'point_table',
      'group_size_min', 'group_size_max', 'advancement_count',
      'points_carry_to_losers', 'tmt2_enabled', 'tmt2_series_score',
      'tmt2_first_step_minutes', 'tmt2_step_seconds',
      'tmt2_ready_alert_minutes', 'playoff_enabled', 'playoff_group_count',
      'playoff_qualifiers_per_group', 'playoff_qualifier_count',
      'playoff_elimination_mode', 'playoff_release_mode'
    ],
    [
      'start_time', 'planned_end', 'match_minutes', 'changeover_minutes',
      'parallel_matches', 'playoff_break_minutes', 'registration_opens_at',
      'registration_closes_at', 'checkin_opens_at', 'checkin_closes_at',
      'checkin_mode', 'no_show_rule', 'late_signup', 'reminders',
      'onsite_only'
    ],
    ['orga_screen_names', 'contact', 'discord', 'internal_notes'],
    ['from_request_id', 'submission_token', 'save_as_template']
  ];

  var LAST_STEP = STEP_FIELDS.length - 1;
  var RULES_STEP = 3;
  var PLAYOFF_COUNTS = [
    'playoff_group_count', 'playoff_qualifiers_per_group',
    'playoff_qualifier_count'
  ];

  var DEFAULT_LIMITS = {
    nameMax: 80,
    gameMax: 80,
    textMax: 10000,
    pointTableMax: 64,
    pointValueMax: 999999999,
    countMax: 1024,
    coinCostMax: 10000,
    playoffGroupMax: 255,
    lobbyMax: 255,
    shortTextMax: 200,
    mapPoolMax: 2000,
    notesMax: 10000
  };

  // Twins of the number ranges and text limits of
  // `tournament_details_domain_service`.
  var DETAIL_NUMBERS = {
    max_substitutes: [0, 32],
    attempts: [1, 99],
    match_minutes: [1, 1440],
    changeover_minutes: [0, 240],
    parallel_matches: [1, 1024],
    playoff_break_minutes: [0, 1440],
    tmt2_first_step_minutes: [1, 60],
    tmt2_step_seconds: [15, 600],
    tmt2_ready_alert_minutes: [1, 120]
  };
  var DETAIL_TEXTS = {
    map_pool: 'mapPoolMax',
    contact: 'shortTextMax',
    discord: 'shortTextMax',
    internal_notes: 'notesMax'
  };
  var TEAM_DETAILS = ['max_substitutes'];
  var ONE_V_ONE_DETAILS = ['map_pool'];
  var HIGHSCORE_DETAILS = ['attempts'];
  var TMT2_DETAILS = [
    'tmt2_first_step_minutes', 'tmt2_step_seconds', 'tmt2_ready_alert_minutes'
  ];
  var BEST_OF_FIELDS = [
    'best_of', 'best_of_semifinal', 'best_of_final', 'best_of_third_place'
  ];
  // Twins of `SERIES_LENGTHS` and `MAX_MAP_POOL` of the TMT2 domain service.
  var TMT2_SERIES = [1, 3, 5];
  var TMT2_MAX_MAPS = 16;
  var MSG_TMT2_BEST_OF = 'The TMT2 connector plays at most a best of 5.';
  var MSG_TMT2_POOL_SMALL =
    'The TMT2 map pool has fewer maps than the series needs.';
  var MSG_TMT2_POOL_LARGE = 'The TMT2 map pool may hold at most 16 maps.';
  var WINDOWS = [
    ['registration_opens_at', 'registration_closes_at'],
    ['checkin_opens_at', 'checkin_closes_at']
  ];

  var TYPE_LABELS = {SOLO: 'Solo', TEAM: 'Teams'};
  var FORMAT_LABELS = {
    ONE_V_ONE: '1v1',
    FREE_FOR_ALL: 'Free-for-All',
    HIGHSCORE: 'Highscore'
  };
  var MODE_LABELS = {
    SINGLE_ELIMINATION: 'Single elimination',
    DOUBLE_ELIMINATION: 'Double elimination',
    ROUND_ROBIN: 'Everyone plays everyone',
    NONE: 'No knockout'
  };
  var FIELD_LABELS = {
    min_players: 'Min. players',
    max_players: 'Max. players',
    min_teams: 'Min. teams',
    max_teams: 'Max. teams',
    min_players_in_team: 'Min. players per team',
    max_players_in_team: 'Max. players per team',
    'coin_cost': 'Coin cost'
  };
  var SUMMARY_LABELS = {
    SOLO: 'Solo',
    TEAM: 'Teams',
    ONE_V_ONE: '1v1',
    FREE_FOR_ALL: 'Free-for-All',
    HIGHSCORE: 'Highscore',
    SINGLE_ELIMINATION: 'Single elimination',
    DOUBLE_ELIMINATION: 'Double elimination',
    ROUND_ROBIN: 'Everyone plays everyone'
  };
  var SOLO_COUNTS = ['min_players', 'max_players'];
  var TEAM_COUNTS = [
    'min_teams', 'max_teams', 'min_players_in_team', 'max_players_in_team'
  ];
  var FFA_FIELDS = [
    'group_size_min', 'group_size_max', 'advancement_count'
  ];

  var MSG_CHOOSE_TYPE = 'Please choose whether individuals or teams compete.';
  var MSG_CHOOSE_FORMAT = 'Please choose a game format.';
  var MSG_CHOOSE_MODE = 'Please choose an elimination mode.';
  var MSG_DE_SIZE = 'Double elimination needs at least four contestants.';
  var MSG_BAD_COMBINATION =
    'This combination of game format and elimination mode is not supported.';
  var MSG_MIN_ABOVE_MAX = 'Must be at least "%(other)s" (%(n)s).';
  var MSG_CHOOSE_ORDERING = 'Please choose which results are better.';
  var MSG_WHOLE = 'Whole numbers from 1 only.';
  var MSG_AT_LEAST_2 = 'At least 2.';
  var MSG_AT_MOST = 'At most %(max)s.';
  var MSG_POINTS_TOO_HIGH = 'Points may be at most %(max)s.';
  var MSG_POINTS_TOO_LOW = 'Points may be at least %(min)s.';
  var MSG_LENGTH = 'At most %(max)d characters – currently %(length)d.';
  var MSG_WHOLE_NUMBER = 'Whole numbers only.';
  var MSG_NUMBER_MIN = 'Number must be at least %(min)s.';
  var MSG_END_AFTER_START = 'The end must be after the start.';
  var MSG_END_BEFORE_START = 'The end must not be before the start.';

  function format(msg, params) {
    params = params || {};
    return String(msg).replace(
      /%%|%\((\w+)\)[sd]/g,
      function (whole, key) {
        if (whole === '%%') {
          return '%';
        }
        return Object.prototype.hasOwnProperty.call(params, key)
          ? String(params[key])
          : whole;
      }
    );
  }

  function isBlank(value) {
    return value === undefined || value === null || String(value).trim() === '';
  }

  function limitsOf(ctx) {
    var given = (ctx && ctx.limits) || {};
    var limits = {};
    Object.keys(DEFAULT_LIMITS).forEach(function (key) {
      limits[key] = given[key] !== undefined ? given[key] : DEFAULT_LIMITS[key];
    });
    return limits;
  }

  function pointTableList(values) {
    var raw = values.point_table;
    if (raw === undefined || raw === null) {
      return [];
    }
    var items = Array.isArray(raw) ? raw : String(raw).split(',');
    return items
      .map(function (item) { return String(item).trim(); })
      .filter(function (item) { return item !== ''; });
  }

  // Whole numbers are compared digit by digit, so that no length is parsed
  // to Infinity and passes.
  // 1 above `max`, -1 below `-max`, 0 in between or not a number.
  function outOfRange(item, max) {
    var text = String(item).trim();
    if (/^[+-]?\d+$/.test(text)) {
      var digits = text.replace(/^[+-]/, '').replace(/^0+(?=\d)/, '');
      var ceiling = String(Math.abs(max));
      var beyond = digits.length > ceiling.length ||
        (digits.length === ceiling.length && digits > ceiling);
      return beyond ? (text.charAt(0) === '-' ? -1 : 1) : 0;
    }
    var n = Number(text);
    if (isNaN(n) || Math.abs(n) <= max) {
      return 0;
    }
    return n < 0 ? -1 : 1;
  }

  function charLength(text) {
    return Array.from(text).length;
  }

  function message(msgid, params) {
    return {msgid: msgid, params: params || {}};
  }

  function parseCount(raw, min, countMax) {
    if (isBlank(raw)) {
      return {value: null, error: null};
    }
    if (!/^\s*\d+\s*$/.test(String(raw))) {
      return {value: null, error: message(MSG_WHOLE)};
    }
    var n = parseInt(raw, 10);
    if (n < min) {
      return {
        value: null,
        error: message(min > 1 ? MSG_AT_LEAST_2 : MSG_WHOLE)
      };
    }
    if (n > countMax) {
      return {value: null, error: message(MSG_AT_MOST, {max: countMax})};
    }
    return {value: n, error: null};
  }

  function isValidUrl(text) {
    return /^https?:\/\/[^\s\/?#]+[^\s]*$/i.test(text);
  }

  // 'rr': 1v1 round robin, 'hs': Highscore; the formats with a playoff phase.
  function playoffKind(values) {
    if (values.game_format === 'HIGHSCORE') {
      return 'hs';
    }
    if (
      values.game_format === 'ONE_V_ONE' &&
      values.elimination_mode === 'ROUND_ROBIN'
    ) {
      return 'rr';
    }
    return null;
  }

  // The twin of `_check_playoffs`. The Free-for-All rules of a highscore
  // playoff phase run with the other Free-for-All rules in `validate`.
  function checkPlayoffs(values, counts, kind, add) {
    if (!values.playoff_elimination_mode) {
      add('playoff_elimination_mode', 'Please choose a playoff elimination mode.');
    }
    if (!values.playoff_release_mode) {
      add(
        'playoff_release_mode',
        'Please choose how the playoffs are released.'
      );
    }
    if (kind === 'rr') {
      checkRoundRobinPlayoffs(values, counts, add);
    } else {
      checkHighscorePlayoffs(counts, add);
    }
  }

  function checkRoundRobinPlayoffs(values, counts, add) {
    var groups = counts.playoff_group_count;
    var perGroup = counts.playoff_qualifiers_per_group;

    if (groups === null) {
      add('playoff_group_count', 'Please enter the number of groups.');
    } else if (groups < 1) {
      add('playoff_group_count', 'At least one group is needed.');
    }
    if (perGroup === null) {
      add(
        'playoff_qualifiers_per_group',
        'Please enter how many advance from each group.'
      );
    }
    if (groups === null || perGroup === null || groups < 1) {
      return;
    }

    var isTeam = values.contestant_type === 'TEAM';
    var maximum = isTeam ? counts.max_teams : counts.max_players;
    if (maximum !== null && groups > Math.floor(maximum / 2)) {
      add(
        'playoff_group_count',
        isTeam
          ? 'With at most %(maximum)s teams, no more than %(fit)s groups of ' +
            '2 can form. Raise "Max. teams" or lower the number of groups.'
          : 'With at most %(maximum)s players, no more than %(fit)s groups ' +
            'of 2 can form. Raise "Max. players" or lower the number of ' +
            'groups.',
        {maximum: maximum, fit: Math.floor(maximum / 2)}
      );
      return;
    }

    if (groups * perGroup < 2) {
      add(
        'playoff_qualifiers_per_group',
        'Playoffs need at least 2 qualifiers in total.'
      );
    }
  }

  // The minimum is only informational: fewer groups form if fewer register.
  // So a minimum that is too small for the groups is a hint, not an error.
  function roundRobinPlayoffWarnings(values, counts, errors, warnings) {
    var groups = counts.playoff_group_count;
    var perGroup = counts.playoff_qualifiers_per_group;
    var isTeam = values.contestant_type === 'TEAM';
    var minimum = isTeam ? counts.min_teams : counts.min_players;
    if (
      minimum === null || groups === null || perGroup === null || groups < 1 ||
      perGroup < 1 || errors.playoff_group_count
    ) {
      return;
    }

    var smallest = Math.floor(minimum / groups);
    if (smallest < 2) {
      if (groups >= 2) {
        warnings.playoff_group_count = message(
          isTeam
            ? '%(groups)s groups need at least %(need)s teams, but ' +
              '"Min. teams" is %(min)s. Fewer groups will form if fewer ' +
              'register.'
            : '%(groups)s groups need at least %(need)s players, but ' +
              '"Min. players" is %(min)s. Fewer groups will form if fewer ' +
              'register.',
          {groups: groups, need: groups * 2, min: minimum}
        );
      }
      return;
    }
    if (perGroup >= smallest && !errors.playoff_qualifiers_per_group) {
      warnings.playoff_qualifiers_per_group = message(
        isTeam
          ? 'The smallest group would hold only %(size)s teams while %(n)s ' +
            'advance, so nobody is eliminated from it.'
          : 'The smallest group would hold only %(size)s players while ' +
            '%(n)s advance, so nobody is eliminated from it.',
        {size: smallest, n: perGroup}
      );
    }
  }

  function ffaLobbiesFit(count, groupMin, groupMax) {
    var lobbies = Math.ceil(count / groupMax);
    return Math.floor(count / lobbies) >= groupMin;
  }

  // The twin of `ffa_cut_missing`. A highscore playoff phase is always
  // Free-for-All in the wizard.
  function ffaCutMissing(values, counts) {
    if (counts.advancement_count !== null || counts.group_size_max === null) {
      return false;
    }
    var mode;
    var bound;
    if (values.game_format === 'FREE_FOR_ALL') {
      mode = values.elimination_mode;
      bound = values.contestant_type === 'TEAM'
        ? counts.max_teams
        : counts.max_players;
    } else if (
      values.game_format === 'HIGHSCORE' && !!values.playoff_enabled
    ) {
      mode = values.playoff_elimination_mode;
      bound = counts.playoff_qualifier_count;
    } else {
      return false;
    }
    if (mode === 'DOUBLE_ELIMINATION') {
      return true;
    }
    return bound === null || bound > counts.group_size_max;
  }

  function checkHighscorePlayoffs(counts, add) {
    var qualifiers = counts.playoff_qualifier_count;
    if (qualifiers === null) {
      add('playoff_qualifier_count', 'Please enter the number of qualifiers.');
    } else if (qualifiers < 2) {
      add('playoff_qualifier_count', 'At least two qualifiers are needed.');
    } else if (
      counts.group_size_min !== null && qualifiers < counts.group_size_min
    ) {
      add(
        'playoff_qualifier_count',
        'Qualifiers must be at least the minimum group size.'
      );
    } else if (
      counts.group_size_max !== null &&
      (counts.group_size_min || 2) <= counts.group_size_max &&
      !ffaLobbiesFit(
        qualifiers, counts.group_size_min || 2, counts.group_size_max
      )
    ) {
      add(
        'playoff_qualifier_count',
        'The qualifiers cannot be split into lobbies between the minimum ' +
          'and maximum group size.'
      );
    }
  }

  // Whether the server keeps the detail for this format and type.
  function detailApplies(field, values) {
    if (TEAM_DETAILS.indexOf(field) !== -1) {
      return values.contestant_type !== 'SOLO';
    }
    if (ONE_V_ONE_DETAILS.indexOf(field) !== -1) {
      return !values.game_format || values.game_format === 'ONE_V_ONE';
    }
    if (HIGHSCORE_DETAILS.indexOf(field) !== -1) {
      return !values.game_format || values.game_format === 'HIGHSCORE';
    }
    if (TMT2_DETAILS.indexOf(field) !== -1) {
      return connectorOn(values);
    }
    return true;
  }

  function connectorOn(values) {
    return values.game_format === 'ONE_V_ONE' && !!values.tmt2_enabled;
  }

  // What the connector can play: the series lengths and the map pool size.
  function checkConnector(values, add) {
    if (!connectorOn(values)) {
      return;
    }
    var longest = 1;
    BEST_OF_FIELDS.forEach(function (field) {
      if (isBlank(values[field]) || !fieldApplies(field, values)) {
        return;
      }
      var bestOf = Number(values[field]);
      if (TMT2_SERIES.indexOf(bestOf) === -1) {
        add(field, MSG_TMT2_BEST_OF);
      } else {
        longest = Math.max(longest, bestOf);
      }
    });
    var maps = String(values.map_pool || '').split(/[,\r\n]+/)
      .filter(function (name) { return name.trim() !== ''; }).length;
    if (maps > TMT2_MAX_MAPS) {
      add('map_pool', MSG_TMT2_POOL_LARGE);
    } else if (maps < longest) {
      add('map_pool', MSG_TMT2_POOL_SMALL);
    }
  }

  // `yyyy-mm-ddThh:mm` of a date-time input value; '' when incomplete.
  function timeKey(raw) {
    var parts = startParts(raw);
    return parts
      ? parts.year + '-' + parts.month + '-' + parts.day + 'T' + parts.time
      : '';
  }

  function checkDetails(values, limits, add) {
    Object.keys(DETAIL_NUMBERS).forEach(function (field) {
      var raw = values[field];
      if (isBlank(raw) || !detailApplies(field, values)) {
        return;
      }
      var range = DETAIL_NUMBERS[field];
      var text = String(raw).trim();
      if (!/^[+-]?\d+$/.test(text)) {
        add(field, MSG_WHOLE_NUMBER);
      } else if (parseInt(text, 10) < range[0]) {
        add(field, MSG_NUMBER_MIN, {min: range[0]});
      } else if (parseInt(text, 10) > range[1]) {
        add(field, MSG_AT_MOST, {max: range[1]});
      }
    });

    Object.keys(DETAIL_TEXTS).forEach(function (field) {
      var raw = values[field];
      var max = limits[DETAIL_TEXTS[field]];
      if (
        !isBlank(raw) && detailApplies(field, values) &&
        charLength(String(raw)) > max
      ) {
        add(field, MSG_LENGTH, {max: max, length: charLength(String(raw))});
      }
    });

    var start = timeKey(values.start_time);
    var end = timeKey(values.planned_end);
    if (start && end && end <= start) {
      add('planned_end', MSG_END_AFTER_START);
    }
    WINDOWS.forEach(function (pair) {
      var opens = timeKey(values[pair[0]]);
      var closes = timeKey(values[pair[1]]);
      if (opens && closes && closes < opens) {
        add(pair[1], MSG_END_BEFORE_START);
      }
    });
  }

  function validate(values, ctx) {
    values = values || {};
    ctx = ctx || {};
    var limits = limitsOf(ctx);
    var requireStructure = ctx.requireStructure !== false;
    var errors = {};
    var warnings = {};

    function add(field, msgid, params) {
      if (!Object.prototype.hasOwnProperty.call(errors, field)) {
        errors[field] = message(msgid, params);
      }
    }

    // Client-side form rules (twins of the create form's validators).
    if (['MAIN', 'FUN', 'STAGE', 'USER_ORGANIZED'].indexOf(values.category) === -1) {
      add('category', 'Please choose a valid tournament category.');
    }
    var name = isBlank(values.name) ? '' : String(values.name).trim();
    if (name === '') {
      add('name', 'Please enter a name.');
    } else if (charLength(name) > limits.nameMax) {
      add('name', MSG_LENGTH, {
        max: limits.nameMax,
        length: charLength(name)
      });
    }
    [
      ['game', limits.gameMax],
      ['description', limits.textMax],
      ['ruleset', limits.textMax]
    ].forEach(function (rule) {
      var text = values[rule[0]];
      if (!isBlank(text) && charLength(String(text)) > rule[1]) {
        add(rule[0], MSG_LENGTH, {
          max: rule[1],
          length: charLength(String(text))
        });
      }
    });

    checkDetails(values, limits, add);
    checkConnector(values, add);

    var url = isBlank(values.image_url) ? '' : String(values.image_url).trim();
    if (url !== '' && values.urlMode !== false && !isValidUrl(url)) {
      add(
        'image_url',
        'Only complete http or https addresses, ' +
          'e.g. https://example.org/image.png'
      );
    }

    var counts = {};
    [
      ['min_players', 1], ['max_players', 1], ['min_teams', 1],
      ['max_teams', 1], ['min_players_in_team', 1],
      ['max_players_in_team', 1], ['coin_cost', 0, 'coinCostMax'],
      ['group_size_min', 2],
      ['group_size_max', 2, 'lobbyMax'], ['advancement_count', 1],
      ['playoff_group_count', 1, 'playoffGroupMax'],
      ['playoff_qualifiers_per_group', 1], ['playoff_qualifier_count', 1]
    ].forEach(function (rule) {
      var parsed = parseCount(
        values[rule[0]], rule[1], limits[rule[2]] || limits.countMax
      );
      counts[rule[0]] = parsed.value;
      if (parsed.error) {
        add(rule[0], parsed.error.msgid, parsed.error.params);
      }
    });

    if (ctx.fromRequest && values.contestant_type && !values.reqMap) {
      add(
        'req_map',
        'Please decide whether to apply the participant values from the ' +
          'request.'
      );
    }

    // Domain rules: the twin of `validate_tournament_settings`.
    var contestantType = values.contestant_type || null;
    var gameFormat = values.game_format || null;
    var eliminationMode = values.elimination_mode || null;
    var combinations = ctx.validCombinations || null;

    function checkPair(minField, maxField, minLabel) {
      var minValue = counts[minField];
      var maxValue = counts[maxField];
      if (minValue !== null && maxValue !== null && minValue > maxValue) {
        add(maxField, MSG_MIN_ABOVE_MAX, {other: minLabel, n: minValue});
      }
    }

    if (requireStructure) {
      if (!contestantType) {
        add('contestant_type', MSG_CHOOSE_TYPE);
      }
      if (!gameFormat) {
        add('game_format', MSG_CHOOSE_FORMAT);
      }
      if (!eliminationMode && gameFormat !== 'HIGHSCORE') {
        add('elimination_mode', MSG_CHOOSE_MODE);
      }
    }

    if (gameFormat && eliminationMode && combinations) {
      var allowed = combinations[gameFormat] || [];
      if (allowed.indexOf(eliminationMode) === -1) {
        add('elimination_mode', MSG_BAD_COMBINATION);
      }
    }

    if (contestantType === 'SOLO') {
      checkPair('min_players', 'max_players', FIELD_LABELS.min_players);
    } else if (contestantType === 'TEAM') {
      checkPair('min_teams', 'max_teams', FIELD_LABELS.min_teams);
      checkPair(
        'min_players_in_team',
        'max_players_in_team',
        FIELD_LABELS.min_players_in_team
      );
    }

    var sizeField = contestantType === 'SOLO' ? 'max_players'
      : contestantType === 'TEAM' ? 'max_teams' : null;
    if (
      gameFormat === 'ONE_V_ONE' &&
      eliminationMode === 'DOUBLE_ELIMINATION' && sizeField &&
      counts[sizeField] !== null && counts[sizeField] < 4
    ) {
      add(sizeField, MSG_DE_SIZE);
    }

    if (gameFormat === 'HIGHSCORE' && !values.score_ordering) {
      add('score_ordering', MSG_CHOOSE_ORDERING);
    }

    var points = pointTableList(values);
    var groupMin = counts.group_size_min;
    var groupMax = counts.group_size_max;
    var kind = playoffKind(values);
    var playoffOn = !!values.playoff_enabled && kind !== null;
    var ffaActive = gameFormat === 'FREE_FOR_ALL' ||
      (playoffOn && kind === 'hs');

    if (ffaActive) {
      var isTeam = contestantType === 'TEAM';
      var advancement = counts.advancement_count;

      if (points.length === 0) {
        add('point_table', 'Add points for at least place 1.');
      } else if (points.length > limits.pointTableMax) {
        add('point_table', 'At most %(max)s places.', {
          max: limits.pointTableMax
        });
      } else if (points.some(function (item) {
        return outOfRange(item, limits.pointValueMax) > 0;
      })) {
        add('point_table', MSG_POINTS_TOO_HIGH, {max: limits.pointValueMax});
      } else if (points.some(function (item) {
        return outOfRange(item, limits.pointValueMax) < 0;
      })) {
        add('point_table', MSG_POINTS_TOO_LOW, {min: -limits.pointValueMax});
      } else if (points.some(function (item) {
        return !/^[+-]?\d+$/.test(item);
      })) {
        add('point_table', 'Point table must be comma-separated integers.');
      }

      var groupMinTooLarge = false;
      if (groupMax === null) {
        add('group_size_max', 'Required for Free-for-All.');
      } else if (groupMin !== null && groupMin > groupMax) {
        groupMinTooLarge = true;
        add(
          'group_size_min',
          'Must not be larger than the max. group size (%(n)s).',
          {n: groupMax}
        );
      }

      var maxContestants = isTeam ? counts.max_teams : counts.max_players;
      var need = groupMin !== null ? groupMin : 2;
      var noGroupForms = !groupMinTooLarge &&
        maxContestants !== null &&
        maxContestants < need;
      if (noGroupForms) {
        if (isTeam) {
          add(
            'group_size_min',
            'With at most %(n)s teams no group of at least %(min)s teams ' +
              'can form. Lower the minimum to %(n)s or raise ' +
              '"Max. teams" in step 3.',
            {n: maxContestants, min: need}
          );
        } else {
          add(
            'group_size_min',
            'With at most %(n)s players no group of at least %(min)s ' +
              'can form. Lower the minimum or raise "Max. players" in ' +
              'step 3.',
            {n: maxContestants, min: need}
          );
        }
      }

      if (advancement !== null) {
        // A roster that fits one lobby is never split, so the minimum
        // group size cannot make a smaller group.
        var oneLobby = !noGroupForms &&
          maxContestants !== null &&
          groupMax !== null &&
          maxContestants <= groupMax;
        var smallest = groupMin !== null && !groupMinTooLarge && !oneLobby
          ? groupMin
          : groupMax;
        if (smallest !== null && advancement >= smallest) {
          add(
            'advancement_count',
            isTeam
              ? 'Fewer than %(n)s must advance from the smallest group ' +
                '(%(n)s teams).'
              : 'Fewer than %(n)s must advance from the smallest group ' +
                '(%(n)s players).',
            {n: smallest}
          );
        }
      }
    }

    if (playoffOn) {
      checkPlayoffs(values, counts, kind, add);
    }
    if (ffaCutMissing(values, counts)) {
      add('advancement_count', 'Please enter how many advance per lobby.');
    }

    // Warnings: hints only, never enforced.
    if (playoffOn && kind === 'rr') {
      roundRobinPlayoffWarnings(values, counts, errors, warnings);
    }
    var seats = ctx.capacity;
    if (seats !== undefined && seats !== null) {
      if (contestantType === 'SOLO') {
        if (!errors.max_players && counts.max_players > seats) {
          warnings.max_players = message(
            'More than the party has seats (%(seats)s).',
            {seats: seats}
          );
        }
      } else if (contestantType === 'TEAM') {
        var teams = counts.max_teams;
        var perTeam = counts.max_players_in_team;
        if (
          teams && perTeam && !errors.max_teams &&
          !errors.max_players_in_team && teams * perTeam > seats
        ) {
          warnings.max_teams = message(
            '%(t)s teams × %(p)s players = %(n)s, more than the party ' +
              'has seats (%(seats)s).',
            {t: teams, p: perTeam, n: teams * perTeam, seats: seats}
          );
        }
      }
    }
    if (
      ffaActive && !errors.point_table &&
      !errors.group_size_max && groupMax !== null && points.length < groupMax
    ) {
      var first = points.length + 1;
      warnings.point_table = first < groupMax
        ? message('Places %(from)s–%(to)s get 0 points.', {
            from: first,
            to: groupMax
          })
        : message('Place %(n)s gets 0 points.', {n: first});
    }

    return {errors: errors, warnings: warnings};
  }

  function applicableScopes(values) {
    values = values || {};
    var ffa = values.game_format === 'FREE_FOR_ALL';
    var kind = playoffKind(values);
    var on = !!values.playoff_enabled && kind !== null;
    var highscorePlayoffs = on && kind === 'hs';
    return {
      solo: values.contestant_type === 'SOLO',
      team: values.contestant_type === 'TEAM',
      highscore: values.game_format === 'HIGHSCORE',
      // A highscore playoff phase is a Free-for-All phase.
      ffa: ffa || highscorePlayoffs,
      ffaFormat: ffa,
      ffaPlayoff: highscorePlayoffs,
      ffaDe: (ffa && values.elimination_mode === 'DOUBLE_ELIMINATION') ||
        (highscorePlayoffs &&
          values.playoff_elimination_mode === 'DOUBLE_ELIMINATION'),
      oneVOne: values.game_format === 'ONE_V_ONE',
      tmt2: connectorOn(values),
      tmt2Off: values.game_format === 'ONE_V_ONE' && !values.tmt2_enabled,
      // The grand-final reset exists in a double knockout of 1v1 matches.
      bracketReset: values.game_format === 'ONE_V_ONE' &&
        (values.elimination_mode === 'DOUBLE_ELIMINATION' ||
          (on && kind === 'rr' &&
            values.playoff_elimination_mode === 'DOUBLE_ELIMINATION')),
      playoffNone: kind === null,
      playoffEligible: kind !== null,
      playoffKindRr: kind === 'rr',
      playoffKindHs: kind === 'hs',
      playoffRr: on && kind === 'rr',
      playoffHs: highscorePlayoffs,
      playoffOn: on
    };
  }

  var MODES = [
    'SINGLE_ELIMINATION', 'DOUBLE_ELIMINATION', 'ROUND_ROBIN', 'NONE'
  ];

  // What the mode area of step 2 shows for a game format: the hint, the
  // fixed Highscore row or the cards. A card is available when the server
  // accepts the pair. "No knockout" is never a card: Highscore sets it.
  function modeArea(gameFormat, combinations) {
    var allowed = (gameFormat && combinations && combinations[gameFormat]) ||
      [];
    return {
      view: !gameFormat ? 'hint' : gameFormat === 'HIGHSCORE' ? 'fixed' : 'cards',
      modes: MODES.map(function (mode) {
        return {
          mode: mode,
          offered: mode !== 'NONE',
          available: !gameFormat || !combinations ||
            allowed.indexOf(mode) !== -1
        };
      })
    };
  }

  function nextStep(i) {
    return Math.min(i + 1, LAST_STEP);
  }

  function prevStep(i) {
    return Math.max(i - 1, 0);
  }

  // The fields whose errors belong to step `i`.
  function stepFields(i) {
    return STEP_FIELDS[i];
  }

  function stepOf(field) {
    for (var i = 0; i < STEP_FIELDS.length; i++) {
      if (STEP_FIELDS[i].indexOf(field) !== -1) {
        return i;
      }
    }
    return -1;
  }

  function wholeNumber(raw) {
    return /^\s*\d+\s*$/.test(String(raw)) ? parseInt(raw, 10) : null;
  }

  function rangeSummary(min, max, msgid) {
    var low = wholeNumber(min);
    var high = wholeNumber(max);
    if (low === null && high === null) {
      return [];
    }
    return [{
      msgid: msgid,
      params: {
        min: low === null ? '–' : low,
        max: high === null ? '∞' : high
      }
    }];
  }

  function summaryLabel(value) {
    return Object.prototype.hasOwnProperty.call(SUMMARY_LABELS, value)
      ? [{msgid: SUMMARY_LABELS[value]}]
      : [];
  }

  function playoffPlan(values) {
    return {
      kind: playoffKind(values),
      enabled: !!values.playoff_enabled,
      groups: wholeNumber(values.playoff_group_count),
      perGroup: wholeNumber(values.playoff_qualifiers_per_group),
      qualifiers: wholeNumber(values.playoff_qualifier_count)
    };
  }

  // What the playoff settings say, for the stepper and the review: one
  // part, or none while they are incomplete.
  function playoffWhat(values) {
    var plan = playoffPlan(values);
    if (plan.kind === 'rr' && plan.groups !== null && plan.perGroup !== null) {
      if (plan.groups === 1) {
        return [{
          msgid: plan.perGroup === 1
            ? 'One group, the best one'
            : 'One group, top %(q)s',
          params: {q: plan.perGroup}
        }];
      }
      return [{
        msgid: plan.perGroup === 1
          ? '%(g)s groups, the best one each'
          : '%(g)s groups, top %(q)s each',
        params: {g: plan.groups, q: plan.perGroup}
      }];
    }
    if (plan.kind === 'hs' && plan.qualifiers !== null) {
      return [{
        msgid: 'Top %(k)s of the leaderboard',
        params: {k: plan.qualifiers}
      }];
    }
    return [];
  }

  function playoffStepSummary(values) {
    var plan = playoffPlan(values);
    if (!plan.enabled) {
      return [{msgid: 'No playoffs'}];
    }
    var what = playoffWhat(values);
    return what.length ? what : [{msgid: 'Playoffs'}];
  }

  // The bracket size after a group phase: the next power of two.
  function bracketSlots(qualifiers) {
    var slots = 2;
    while (slots < qualifiers) {
      slots *= 2;
    }
    return slots;
  }

  function spread(total, parts) {
    var low = Math.floor(total / parts);
    return {low: low, high: Math.ceil(total / parts)};
  }

  // The live preview of the playoff phase as segments of {sep, msgid,
  // params}; null while the settings are incomplete or invalid.
  function playoffPreview(values) {
    var plan = playoffPlan(values);
    if (plan.kind === null || !plan.enabled) {
      return null;
    }
    var team = values.contestant_type === 'TEAM';
    var top = wholeNumber(team ? values.max_teams : values.max_players);
    var segments = [];

    if (plan.kind === 'rr') {
      var groups = plan.groups;
      var per = plan.perGroup;
      if (groups === null || per === null || groups < 1 || per < 1) {
        return null;
      }
      if (top !== null && top >= groups) {
        segments.push({
          sep: '',
          msgid: team ? '%(n)s teams' : '%(n)s players',
          params: {n: top}
        });
        var size = spread(top, groups);
        segments.push({
          sep: ' · ',
          msgid: groups === 1
            ? 'One group of %(s)s'
            : size.low === size.high
              ? '%(g)s groups of %(s)s'
              : '%(g)s groups of %(s)s to %(t)s',
          params: {g: groups, s: size.low, t: size.high}
        });
      } else {
        segments.push({
          sep: '',
          msgid: groups === 1 ? 'One group' : '%(g)s groups',
          params: {g: groups}
        });
      }
      segments.push({
        sep: ' · ',
        msgid: per === 1 ? 'the best one' : 'the best %(q)s',
        params: {q: per}
      });
      var total = groups * per;
      var slots = bracketSlots(total);
      var byes = slots - total;
      segments.push({
        sep: ' → ', msgid: '%(n)s qualifiers', params: {n: total}
      });
      segments.push({
        sep: ' → ',
        msgid: byes === 0
          ? 'bracket with %(slots)s places, no byes'
          : byes === 1
            ? 'bracket with %(slots)s places, 1 bye'
            : 'bracket with %(slots)s places, %(byes)s byes',
        params: {slots: slots, byes: byes}
      });
      if (values.playoff_elimination_mode === 'DOUBLE_ELIMINATION' &&
          total < 4) {
        segments.push({
          sep: ' · ',
          msgid: 'double elimination runs as single elimination (fewer than 4)',
          params: {}
        });
      }
      return segments;
    }

    var k = plan.qualifiers;
    if (k === null || k < 2) {
      return null;
    }
    if (top !== null) {
      segments.push({
        sep: '',
        msgid: team ? 'Up to %(n)s teams' : 'Up to %(n)s players',
        params: {n: top}
      });
    }
    segments.push({
      sep: top !== null ? ' · ' : '',
      msgid: 'the best %(q)s',
      params: {q: k}
    });
    var lobbyMax = wholeNumber(values.group_size_max);
    if (lobbyMax !== null && lobbyMax >= 2) {
      var lobbies = Math.ceil(k / lobbyMax);
      var lobby = spread(k, lobbies);
      segments.push({
        sep: ' → ',
        msgid: lobby.low === lobby.high
          ? '%(l)s lobbies of %(s)s'
          : '%(l)s lobbies of %(s)s to %(t)s',
        params: {l: lobbies, s: lobby.low, t: lobby.high}
      });
      var advance = wholeNumber(values.advancement_count);
      if (advance !== null && advance >= 1) {
        segments.push({
          sep: ' → ',
          msgid: 'each %(a)s advance',
          params: {a: advance}
        });
      }
    }
    return segments;
  }

  // Subtitle of step `i` in the stepper: parts of {text} or {msgid, params}.
  function stepSummary(i, values) {
    if (i === 0) {
      return isBlank(values.name) ? [] : [{text: String(values.name).trim()}];
    }
    if (i === 1) {
      return summaryLabel(values.contestant_type)
        .concat(summaryLabel(values.game_format))
        .concat(
          values.game_format === 'HIGHSCORE'
            ? []
            : summaryLabel(values.elimination_mode)
        );
    }
    if (i === 2) {
      if (values.contestant_type === 'SOLO') {
        return rangeSummary(
          values.min_players, values.max_players, '%(min)s to %(max)s players'
        );
      }
      if (values.contestant_type === 'TEAM') {
        return rangeSummary(
          values.min_teams, values.max_teams, '%(min)s to %(max)s teams'
        ).concat(rangeSummary(
          values.min_players_in_team, values.max_players_in_team,
          '%(min)s to %(max)s per team'
        ));
      }
      return [];
    }
    if (i !== RULES_STEP) {
      return [];
    }
    if (values.game_format === 'ONE_V_ONE') {
      return playoffKind(values) === 'rr' ? playoffStepSummary(values) : [];
    }
    if (values.game_format === 'HIGHSCORE') {
      return [{msgid: 'Score sorting'}].concat(
        values.playoff_enabled ? playoffStepSummary(values) : []
      );
    }
    if (values.game_format === 'FREE_FOR_ALL') {
      return [{msgid: 'Points, groups'}];
    }
    return [{msgid: 'Depends on the format'}];
  }

  // Parts of a stepper item's subtitle. The list prints the error count in
  // front of the summary and nothing when the step has no summary; the
  // compact list prints only the error count.
  function stepSubtitle(status, errorCount, summary, compact) {
    var errors = status === 'err' && errorCount > 0
      ? [{
        msgid: errorCount === 1 ? '%(n)s error' : '%(n)s errors',
        params: {n: errorCount}
      }]
      : [];
    if (compact) {
      return errors;
    }
    if (status === 'todo' || summary.length === 0) {
      return [];
    }
    return errors.concat(summary);
  }

  // What a blank new form holds where that is not empty.
  var BLANK_DEFAULTS = {
    category: 'MAIN', coin_cost: '0', use_bracket_reset: true,
    waitlist_enabled: true, waitlist_auto_promote: true
  };
  var SCOPE_FIELDS = {
    oneVOne: [
      'best_of', 'best_of_semifinal', 'best_of_final', 'best_of_third_place',
      'consolation_round', 'map_veto', 'map_pool', 'tmt2_enabled'
    ],
    tmt2: [
      'tmt2_series_score', 'tmt2_first_step_minutes', 'tmt2_step_seconds',
      'tmt2_ready_alert_minutes'
    ],
    tmt2Off: ['side_choice'],
    bracketReset: ['use_bracket_reset'],
    highscore: [
      'score_ordering', 'result_kind', 'attempts', 'aggregation',
      'submission_deadline', 'tie_rule', 'screenshot_required',
      'orga_verification'
    ],
    ffa: FFA_FIELDS.concat(['point_table']),
    ffaDe: ['points_carry_to_losers'],
    playoffEligible: ['playoff_enabled'],
    playoffRr: ['playoff_group_count', 'playoff_qualifiers_per_group'],
    playoffHs: ['playoff_qualifier_count'],
    playoffOn: ['playoff_elimination_mode', 'playoff_release_mode'],
    solo: SOLO_COUNTS,
    team: TEAM_COUNTS.concat(['max_substitutes', 'team_search'])
  };
  // Fields the form shows for one tournament mode only.
  var ONLY_MODE_FIELDS = {
    best_of_third_place: 'SINGLE_ELIMINATION',
    consolation_round: 'SINGLE_ELIMINATION'
  };

  function fieldApplies(field, values) {
    var scopes = applicableScopes(values);
    var hidden = Object.keys(SCOPE_FIELDS).some(function (scope) {
      return !scopes[scope] && SCOPE_FIELDS[scope].indexOf(field) !== -1;
    });
    return !hidden && (
      !hasOwn(ONLY_MODE_FIELDS, field) ||
      values.elimination_mode === ONLY_MODE_FIELDS[field]
    );
  }

  // The fields the form marks as required, for the chosen format.
  function requiredFields(i, values) {
    if (i === 0) {
      return ['name', 'category'];
    }
    if (i === 1) {
      return ['contestant_type', 'game_format', 'elimination_mode'];
    }
    if (i !== RULES_STEP) {
      return [];
    }
    return [
      'score_ordering', 'point_table', 'group_size_max',
      'playoff_group_count', 'playoff_qualifiers_per_group',
      'playoff_qualifier_count', 'playoff_elimination_mode',
      'playoff_release_mode'
    ].filter(function (field) {
      return fieldApplies(field, values);
    });
  }

  function isEntered(value) {
    return value !== false && !isBlank(value);
  }

  function differsFromBlank(field, value) {
    if (field === 'use_bracket_reset') {
      return value === false;
    }
    return isEntered(value) && !(
      hasOwn(BLANK_DEFAULTS, field) &&
      comparable(value) === comparable(BLANK_DEFAULTS[field])
    );
  }

  // A step with required fields is filled when all of them are set; any
  // other step when one entry differs from a blank new form.
  function stepFilled(i, values) {
    values = values || {};
    var required = requiredFields(i, values);
    if (required.length) {
      return required.every(function (field) {
        return isEntered(values[field]);
      });
    }
    return stepFields(i).some(function (field) {
      return fieldApplies(field, values) &&
        differsFromBlank(field, values[field]);
    });
  }

  // `state`: {step, visited: {index: true}, stored, values}; `errors`:
  // field map. `stored` marks a form that opened with saved values.
  function stepStatus(i, state, errors) {
    var visited = state.visited || {};
    errors = errors || {};
    if (i === state.step) {
      return 'cur';
    }
    var hasError = stepFields(i).some(function (field) {
      return hasOwn(errors, field);
    });
    if (hasError) {
      return visited[i] ? 'err' : 'todo';
    }
    var done = i !== LAST_STEP && (visited[i] || state.stored) &&
      stepFilled(i, state.values);
    return done ? 'done' : 'todo';
  }

  function copy(values) {
    var result = {};
    Object.keys(values).forEach(function (key) { result[key] = values[key]; });
    return result;
  }

  function isSet(value) {
    return value !== undefined && value !== null && value !== '';
  }

  var PLAYOFF_KEYS = ['playoff_enabled'].concat(
    PLAYOFF_COUNTS, ['playoff_elimination_mode', 'playoff_release_mode']
  );

  function playoffFilled(values) {
    return !!values.playoff_enabled || PLAYOFF_COUNTS.some(function (key) {
      return isSet(values[key]);
    });
  }

  // A change of format or mode that moves the tournament out of its
  // playoff kind resets the playoff settings, visibly and with undo.
  function reconcilePlayoffs(prev, values, restore, notices) {
    var before = playoffKind(prev);
    if (
      before === null || before === playoffKind(values) ||
      !playoffFilled(prev)
    ) {
      return;
    }
    PLAYOFF_KEYS.forEach(function (key) {
      values[key] = key === 'playoff_enabled'
        ? false
        : PLAYOFF_COUNTS.indexOf(key) !== -1 ? '' : null;
      restore[key] = prev[key];
    });
    notices.push({
      msgid: 'Playoff settings reset. They do not fit the new format.',
      params: {},
      undo: restore
    });
  }

  function dependentChange(prev, field, value, ctx) {
    var values = copy(prev);
    var notices = [];
    var combinations = (ctx && ctx.validCombinations) || null;

    if (field === 'game_format') {
      var prevFormat = prev.game_format || null;
      var prevMode = prev.elimination_mode || null;
      if (prevFormat === value) {
        return {values: values, notices: notices};
      }
      var restore = {game_format: prevFormat, elimination_mode: prevMode};
      values.game_format = value;

      if (value === 'HIGHSCORE') {
        values.elimination_mode = 'NONE';
      } else if (
        prevMode && combinations &&
        (combinations[value] || []).indexOf(prevMode) === -1
      ) {
        values.elimination_mode = null;
        if (prevMode !== 'NONE') {
          notices.push({
            msgid: 'Elimination mode reset. "%(mode)s" is not available ' +
              'for %(format)s. Please choose again.',
            params: {
              mode: MODE_LABELS[prevMode] || prevMode,
              format: FORMAT_LABELS[value] || value
            },
            undo: restore
          });
        }
      }
      if (
        prevFormat === 'FREE_FOR_ALL' &&
        (pointTableList(prev).length > 0 ||
          FFA_FIELDS.some(function (key) { return isSet(prev[key]); }))
      ) {
        notices.push({
          msgid: 'Free-for-All settings no longer apply. Points, group ' +
            'sizes and advancement are not saved for %(format)s.',
          params: {format: FORMAT_LABELS[value] || value},
          undo: restore
        });
      }
      if (prevFormat === 'HIGHSCORE' && prev.score_ordering) {
        notices.push({
          msgid: 'Score ordering no longer applies. It is only saved for ' +
            'Highscore.',
          params: {},
          undo: restore
        });
      }
      reconcilePlayoffs(prev, values, restore, notices);
      return {values: values, notices: notices.slice(0, 2)};
    }

    if (field === 'elimination_mode') {
      var earlierMode = prev.elimination_mode || null;
      if (earlierMode === value) {
        return {values: values, notices: notices};
      }
      values.elimination_mode = value;
      reconcilePlayoffs(
        prev, values, {elimination_mode: earlierMode}, notices
      );
      return {values: values, notices: notices};
    }

    if (field === 'contestant_type') {
      var prevType = prev.contestant_type || null;
      if (prevType === value) {
        return {values: values, notices: notices};
      }
      values.contestant_type = value;
      values.reqMap = null;
      var other = prevType === 'SOLO'
        ? SOLO_COUNTS
        : prevType === 'TEAM' ? TEAM_COUNTS : [];
      var filled = other.filter(function (key) { return isSet(prev[key]); });
      if (filled.length) {
        notices.push({
          msgid: 'You switched to %(type)s. %(fields)s only apply to ' +
            '%(other)s and are not saved.',
          params: {
            type: TYPE_LABELS[value] || value,
            other: TYPE_LABELS[prevType] || prevType,
            fields: filled.map(function (key) {
              return {label: FIELD_LABELS[key], value: prev[key]};
            })
          },
          undo: {contestant_type: prevType, reqMap: prev.reqMap || null}
        });
      }
      return {values: values, notices: notices.slice(0, 2)};
    }

    values[field] = value;
    return {values: values, notices: notices};
  }

  // Which pre-check banner the review shows; a standing refusal shows none.
  function reviewBanner(check, refused) {
    if (refused || !check) {
      return null;
    }
    return ['pending', 'offline', 'ok'].indexOf(check.status) !== -1
      ? check.status
      : null;
  }

  // The parts of a start time as the input reports it or the server echoes
  // it (`2026-10-17T14:00`, `2026-10-17 14:00:00`); null when incomplete.
  function startParts(raw) {
    var match = /^(\d{4})-(\d{2})-(\d{2})[T ](\d{2}):(\d{2})/.exec(
      String(raw === undefined || raw === null ? '' : raw).trim()
    );
    return match
      ? {
        year: match[1], month: match[2], day: match[3],
        time: match[4] + ':' + match[5]
      }
      : null;
  }

  function initialReqMap(values, request) {
    if (request && values.contestant_type === request.derivedContestantType) {
      return 'applied';
    }
    return null;
  }

  function applyRequestValues(values, request) {
    var result = copy(values);
    result.reqMap = 'applied';
    if (!request) {
      return result;
    }
    if (values.contestant_type === 'TEAM') {
      if (isSet(request.teamSize)) {
        result.min_players_in_team = String(request.teamSize);
        result.max_players_in_team = String(request.teamSize);
      }
      if (isSet(request.participantLimit)) {
        result.max_teams = String(request.participantLimit);
      }
    } else if (values.contestant_type === 'SOLO') {
      if (isSet(request.participantLimit)) {
        result.max_players = String(request.participantLimit);
      }
    }
    return result;
  }

  function declineRequestValues(values, request) {
    var result = copy(values);
    result.reqMap = 'declined';
    if (!request) {
      return result;
    }
    var derived = {};
    if (request.derivedContestantType === 'TEAM') {
      derived.min_players_in_team = request.teamSize;
      derived.max_players_in_team = request.teamSize;
      derived.max_teams = request.participantLimit;
    } else if (request.derivedContestantType === 'SOLO') {
      derived.max_players = request.participantLimit;
    }
    Object.keys(derived).forEach(function (key) {
      if (
        isSet(derived[key]) &&
        String(values[key]).trim() === String(derived[key])
      ) {
        result[key] = '';
      }
    });
    return result;
  }

  // The edit wizard saves from every step; the creation wizard only from
  // the review.
  function canSubmitFromStep(mode, step) {
    return mode === 'edit' || step === LAST_STEP;
  }

  // A control of a locked field stays disabled, whatever the scope and
  // availability rules want.
  function isControlDisabled(field, lockedFields, wantDisabled) {
    return !!wantDisabled ||
      (Array.isArray(lockedFields) && lockedFields.indexOf(field) !== -1);
  }

  function hasOwn(object, key) {
    return Object.prototype.hasOwnProperty.call(object, key);
  }

  // "007" and "7" are the same whole number; other text compares as is.
  function comparable(raw) {
    var text = isBlank(raw) ? '' : String(raw).trim();
    if (!/^[+-]?\d+$/.test(text)) {
      return text;
    }
    var digits = text.replace(/^[+-]/, '').replace(/^0+(?=\d)/, '');
    return text.charAt(0) === '-' && digits !== '0' ? '-' + digits : digits;
  }

  function samePointTable(left, right) {
    var a = pointTableList({point_table: left});
    var b = pointTableList({point_table: right});
    return a.length === b.length && a.every(function (item, i) {
      return /^[+-]?\d+$/.test(item) && /^[+-]?\d+$/.test(b[i]) &&
        comparable(item) === comparable(b[i]);
    });
  }

  // The start time is compared to the minute, as the server does.
  function sameStartTime(left, right) {
    var a = startParts(left);
    var b = startParts(right);
    if (a && b) {
      return a.year === b.year && a.month === b.month && a.day === b.day &&
        a.time === b.time;
    }
    return comparable(left) === comparable(right);
  }

  function sameAsStored(field, value, stored) {
    if (field === 'point_table') {
      return samePointTable(value, stored);
    }
    if (field === 'start_time') {
      return sameStartTime(value, stored);
    }
    return comparable(value) === comparable(stored);
  }

  function minAboveMax(values, minField, maxField) {
    var minValue = wholeNumber(values[minField]);
    var maxValue = wholeNumber(values[maxField]);
    return minValue !== null && maxValue !== null && minValue > maxValue
      ? message(MSG_MIN_ABOVE_MAX, {
        other: FIELD_LABELS[minField] || minField,
        n: minValue
      })
      : null;
  }

  // The twin of `discard_errors_on_unchanged_fields`: an edit that leaves a
  // stored value alone is not blocked by a rule added after the tournament
  // was created. A min/max pair error stays while the min field changed.
  // The server also keeps the stored value of a locked field, so its errors
  // are dropped. `ctx`: {storedValues, editExemptFields, minMaxPairs,
  // lockedFields}. Returns a new map.
  function dropEditExemptErrors(errors, values, ctx) {
    values = values || {};
    ctx = ctx || {};
    var stored = ctx.storedValues || {};
    var kept = {};
    Object.keys(errors || {}).forEach(function (field) {
      kept[field] = errors[field];
    });
    (ctx.lockedFields || []).forEach(function (field) {
      delete kept[field];
    });

    var unchanged = {};
    (ctx.editExemptFields || []).forEach(function (field) {
      unchanged[field] = hasOwn(stored, field) &&
        sameAsStored(field, values[field], stored[field]);
    });

    var minOf = {};
    (ctx.minMaxPairs || []).forEach(function (pair) {
      minOf[pair[1]] = pair[0];
    });
    Object.keys(unchanged).forEach(function (field) {
      if (!unchanged[field] || !hasOwn(kept, field)) {
        return;
      }
      // A changed mode makes an unchanged maximum too small again.
      if (
        kept[field].msgid === MSG_DE_SIZE &&
        ['game_format', 'elimination_mode'].some(function (name) {
          return hasOwn(stored, name) &&
            !sameAsStored(name, values[name], stored[name]);
        })
      ) {
        return;
      }
      var minField = minOf[field];
      var cross = minField !== undefined && !unchanged[minField]
        ? minAboveMax(values, minField, field)
        : null;
      if (cross) {
        kept[field] = cross;
      } else {
        delete kept[field];
      }
    });
    return kept;
  }

  // Minutes between UTC and the zone at an instant.
  function offsetMinutes(instant, timeZone) {
    var parts = {};
    new Intl.DateTimeFormat('en-US', {
      timeZone: timeZone, hourCycle: 'h23', year: 'numeric',
      month: '2-digit', day: '2-digit', hour: '2-digit', minute: '2-digit'
    }).formatToParts(new Date(instant)).forEach(function (part) {
      parts[part.type] = part.value;
    });
    var local = Date.UTC(
      +parts.year, +parts.month - 1, +parts.day,
      +parts.hour, +parts.minute
    );
    return Math.round((local - instant) / 60000);
  }

  function zoneAbbreviation(instant, timeZone, locale) {
    var found = '';
    [locale, 'en-GB'].some(function (tag) {
      new Intl.DateTimeFormat(tag || undefined, {
        timeZone: timeZone, timeZoneName: 'short'
      }).formatToParts(new Date(instant)).forEach(function (part) {
        if (part.type === 'timeZoneName' && !/^(GMT|UTC)/.test(part.value)) {
          found = part.value;
        }
      });
      return found !== '';
    });
    return found;
  }

  // "MEZ, UTC+1": what applies in the zone at the local date and time.
  function zoneDetail(raw, timeZone, locale) {
    var parts = startParts(raw);
    if (!parts || !timeZone) {
      return '';
    }
    var time = parts.time.split(':');
    var wall = Date.UTC(
      +parts.year, +parts.month - 1, +parts.day, +time[0], +time[1]
    );
    try {
      var guess = offsetMinutes(wall, timeZone);
      var instant = wall - guess * 60000;
      var minutes = offsetMinutes(instant, timeZone);
      var abs = Math.abs(minutes);
      var offset = 'UTC' + (minutes < 0 ? '-' : '+') + Math.floor(abs / 60) +
        (abs % 60 ? ':' + ('0' + abs % 60).slice(-2) : '');
      var name = zoneAbbreviation(instant, timeZone, locale);
      return name ? name + ', ' + offset : offset;
    } catch (e) {
      return '';
    }
  }

  function sameEntries(left, right) {
    var keys = Object.keys(left).concat(Object.keys(right));
    return keys.every(function (key) {
      return left[key] === right[key];
    });
  }

  // Whether the local date of an input value is none of the party days.
  // `days`: first and last day as `yyyy-mm-dd`.
  function isOutsideDays(raw, days) {
    var parts = startParts(raw);
    if (!parts || !days) {
      return false;
    }
    var date = parts.year + '-' + parts.month + '-' + parts.day;
    return date < days[0] || date > days[1];
  }

  // The earlier values of the fields that a change has touched.
  function changedValues(before, after) {
    var result = {};
    Object.keys(before).forEach(function (key) {
      if (before[key] !== after[key]) {
        result[key] = before[key];
      }
    });
    return result;
  }

  var SUMMARY_TEXTS = {
    checkin_closes_at: 'Check-in ends before it starts.',
    coin_cost: 'Enter coin cost from 0 to 10,000.',
    min_players_in_team: 'Check the team size and the minimum line-up.',
    max_players_in_team: 'Check the team size and the minimum line-up.',
    group_size_min: 'Check the lobby size and the advancement.',
    group_size_max: 'Check the lobby size and the advancement.',
    advancement_count: 'Check the lobby size and the advancement.',
    playoff_qualifier_count: 'Check the number of qualifiers.',
    playoff_group_count: 'Groups and qualification do not fit the limit.',
    playoff_qualifiers_per_group:
      'Groups and qualification do not fit the limit.',
    match_minutes: 'Match time and parallel matches must be positive.',
    parallel_matches: 'Match time and parallel matches must be positive.',
    map_pool: 'The map pool does not fit the series.'
  };

  // The short text of the design for an error; null keeps the field's own.
  function summaryText(field, error, templateMode) {
    if (field === 'name' && error.msgid === 'Please enter a name.') {
      return templateMode
        ? 'The template name is missing.'
        : 'The tournament name is missing.';
    }
    if (
      (field === 'max_players' || field === 'max_teams') &&
      error.msgid === MSG_MIN_ABOVE_MAX
    ) {
      return 'The participation limit is too low.';
    }
    if (field === 'checkin_closes_at' && error.msgid !== MSG_END_BEFORE_START) {
      return null;
    }
    if (
      field === 'map_pool' && error.msgid !== MSG_TMT2_POOL_SMALL &&
      error.msgid !== MSG_TMT2_POOL_LARGE
    ) {
      return null;
    }
    return hasOwn(SUMMARY_TEXTS, field) ? SUMMARY_TEXTS[field] : null;
  }

  // The errors the side summary lists. A missing entry counts only on a
  // step that was opened or holds saved values; a wrong one always.
  function summaryErrors(errors, values, ctx) {
    var list = [];
    var opened = ctx.opened || {};
    Object.keys(errors).forEach(function (field) {
      var step = stepOf(field);
      if (
        step === -1 ||
        (!ctx.stored && !opened[step] && !isEntered(values[field]))
      ) {
        return;
      }
      list.push({
        field: field,
        step: step,
        msgid: summaryText(field, errors[field], ctx.templateMode)
      });
    });
    return list.sort(function (a, b) {
      return a.step - b.step ||
        STEP_FIELDS[a.step].indexOf(a.field) -
        STEP_FIELDS[b.step].indexOf(b.field);
    });
  }

  // The format as the design writes it: "5v5 · Single elimination".
  function formatParts(values) {
    var format = values.game_format;
    var mode = values.elimination_mode;
    var size = values.contestant_type === 'TEAM'
      ? wholeNumber(values.max_players_in_team) : null;
    var team = size ? size + 'v' + size : null;
    if (format === 'ONE_V_ONE') {
      if (!hasOwn(MODE_LABELS, mode) || mode === 'NONE') {
        return [];
      }
      var lead = team ||
        (values.contestant_type === 'TEAM' ? null : '1v1');
      return (lead ? [{text: lead}] : [])
        .concat([{msgid: MODE_LABELS[mode]}]);
    }
    if (format === 'FREE_FOR_ALL') {
      return [{text: team || 'FFA'}, {msgid: 'Free-for-All'}];
    }
    if (format === 'HIGHSCORE') {
      var who = team ? {text: team} : {msgid: 'Solo'};
      return (team || values.contestant_type === 'SOLO' ? [who] : [])
        .concat([{msgid: 'Highscore'}]);
    }
    return [];
  }

  function seedingActionMsgid(method, locked) {
    return method === 'MANUAL' && !locked
      ? 'Edit seeding list'
      : 'View seeding list';
  }

  return {
    STEP_FIELDS: STEP_FIELDS,
    BLANK_DEFAULTS: BLANK_DEFAULTS,
    fieldApplies: fieldApplies,
    stepFilled: stepFilled,
    zoneDetail: zoneDetail,
    isOutsideDays: isOutsideDays,
    sameEntries: sameEntries,
    changedValues: changedValues,
    summaryErrors: summaryErrors,
    formatParts: formatParts,
    seedingActionMsgid: seedingActionMsgid,
    DETAIL_NUMBERS: DETAIL_NUMBERS,
    format: format,
    validate: validate,
    ffaCutMissing: ffaCutMissing,
    applicableScopes: applicableScopes,
    modeArea: modeArea,
    playoffKind: playoffKind,
    nextStep: nextStep,
    prevStep: prevStep,
    stepFields: stepFields,
    stepOf: stepOf,
    stepStatus: stepStatus,
    playoffWhat: playoffWhat,
    playoffPreview: playoffPreview,
    summaryLabel: summaryLabel,
    stepSummary: stepSummary,
    stepSubtitle: stepSubtitle,
    dependentChange: dependentChange,
    reviewBanner: reviewBanner,
    canSubmitFromStep: canSubmitFromStep,
    isControlDisabled: isControlDisabled,
    dropEditExemptErrors: dropEditExemptErrors,
    startParts: startParts,
    initialReqMap: initialReqMap,
    applyRequestValues: applyRequestValues,
    declineRequestValues: declineRequestValues
  };
});
