/*
 * DOM-free run simulation of a tournament: rounds, matches and duration.
 *
 * An estimate only. Groups and the losers bracket are approximated.
 *
 * `plan(settings, count)` reads these keys, as strings or typed values:
 * game_format, elimination_mode, use_bracket_reset, best_of,
 * best_of_semifinal, best_of_final, best_of_third_place, consolation_round,
 * match_minutes, changeover_minutes, parallel_matches,
 * playoff_break_minutes, attempts, start_time, planned_end (both
 * `YYYY-MM-DDTHH:MM`), group_size_max, advancement_count, playoff_enabled,
 * playoff_group_count, playoff_qualifiers_per_group,
 * playoff_qualifier_count, playoff_elimination_mode.
 *
 * Labels are English msgids plus params. The caller translates them.
 *
 * Node: `module.exports`. Browser: the global `LtTournamentSchedule`.
 */
(function (root, factory) {
  if (typeof module === 'object' && module.exports) {
    module.exports = factory();
  } else {
    root.LtTournamentSchedule = factory();
  }
})(typeof self !== 'undefined' ? self : this, function () {
  'use strict';

  var MIN_COUNT = 2;
  var MAX_COUNT = 1024;
  var DEFAULT_COUNT = 16;
  var DEFAULTS = {
    matchMinutes: 35,
    changeoverMinutes: 5,
    parallelMatches: 4,
    playoffBreakMinutes: 10,
    attempts: 3,
    groups: 4,
    qualifiersPerGroup: 2,
    lobbySize: 4,
    advancement: 2
  };

  var ESTIMATE_MSGID =
    'Estimate with %(parallel)s parallel matches and %(changeover)s minutes ' +
    'changeover. Best-of series at full length. Groups and the losers ' +
    'bracket are approximate.';
  var OVERRUN_MSGID = 'Up to %(minutes)s minutes past the planned end.';

  function whole(value, fallback, min, max) {
    var text = String(value === undefined || value === null ? '' : value).trim();
    if (!/^\d+$/.test(text)) {
      return fallback;
    }
    var number = Number(text);
    return number < min ? fallback : Math.min(number, max);
  }

  function flag(value) {
    return value === true || ['true', 'y', 'on', '1'].indexOf(value) >= 0;
  }

  // Minutes since the epoch, read as UTC so that no time zone or DST applies.
  function minuteStamp(value) {
    var parts = /^(\d{4})-(\d{2})-(\d{2})T(\d{2}):(\d{2})/.exec(value || '');
    if (!parts) {
      return null;
    }
    return Date.UTC(
      +parts[1], parts[2] - 1, +parts[3], +parts[4], +parts[5]
    ) / 60000;
  }

  function entrants(count) {
    var number = Math.floor(Number(count));
    if (!number && number !== 0) {
      number = DEFAULT_COUNT;
    }
    return Math.max(MIN_COUNT, Math.min(MAX_COUNT, number));
  }

  // The engine builds no double elimination below four contestants.
  function tooFew(settings, n) {
    return settings.game_format === 'ONE_V_ONE' &&
      settings.elimination_mode === 'DOUBLE_ELIMINATION' && n < 4;
  }

  function plan(settings, count) {
    var n = entrants(count);
    if (tooFew(settings, n)) {
      return {
        tooFew: true, rounds: [], matches: 0, extraMatch: false,
        minPerEntrant: 0, maxPerEntrant: 0, avgPerEntrant: null, byes: 0,
        slots: 0, minutes: 0, extraMinutes: 0, overrunMinutes: 0,
        parallelMatches: whole(
          settings.parallel_matches, DEFAULTS.parallelMatches, 1, MAX_COUNT
        ),
        changeoverMinutes: whole(
          settings.changeover_minutes, DEFAULTS.changeoverMinutes, 0, 240
        )
      };
    }
    var parallel = whole(
      settings.parallel_matches, DEFAULTS.parallelMatches, 1, MAX_COUNT
    );
    var matchMinutes = whole(
      settings.match_minutes, DEFAULTS.matchMinutes, 1, 1440
    );
    var changeover = whole(
      settings.changeover_minutes, DEFAULTS.changeoverMinutes, 0, 240
    );
    var bestOf = whole(settings.best_of, 1, 1, 99);
    var bestOfSemifinal = whole(settings.best_of_semifinal, bestOf, 1, 99);
    var bestOfFinal = whole(settings.best_of_final, bestOf, 1, 99);
    var bestOfThird = whole(settings.best_of_third_place, bestOf, 1, 99);
    var format = settings.game_format;
    var mode = settings.elimination_mode;

    var rounds = [];
    var slots = 0;
    var matches = 0;
    var byes = 0;
    var extraMatch = false;
    var minPerEntrant = 1;
    var maxPerEntrant = 0;
    var avgPerEntrant = null;
    var playoffs = false;

    function add(label, games, series, params) {
      if (games < 1) {
        return;
      }
      rounds.push({label: label, params: params || {}, count: games});
      slots += Math.ceil(games / parallel) * series;
      matches += games;
    }

    // `primary` is false for the playoff bracket: it guarantees no second
    // match and has no consolation round.
    function bracket(size, isDouble, primary) {
      var depth = Math.ceil(Math.log2(size));
      byes = Math.pow(2, depth) - size;
      maxPerEntrant += depth;
      for (var i = depth; i >= 1; i--) {
        var games = i === depth ? size - Math.pow(2, i - 1) : Math.pow(2, i - 1);
        var series = i === 1 ? bestOfFinal : i === 2 ? bestOfSemifinal : bestOf;
        if (i === 1) {
          add(isDouble ? 'Winners bracket final' : 'Final', games, series);
        } else if (i === 2) {
          add('Semifinals', games, series);
        } else if (i === 3) {
          add('Quarterfinals', games, series);
        } else {
          add('Round %(round)s', games, series, {round: depth - i + 1});
        }
      }
      if (isDouble) {
        if (primary) {
          minPerEntrant = 2;
        }
        add('Losers bracket', size - 2, bestOf);
        add('Grand final', 1, bestOfFinal);
        maxPerEntrant += depth;
        extraMatch = flag(settings.use_bracket_reset);
        return;
      }
      // The engine creates the third-place match in single elimination only.
      if (size === 3) {
        // The loser of the final plays the loser of the first game.
        add('Match for places 2 and 3', 1, bestOfThird);
        maxPerEntrant += 1;
        // Three matches of two sides each, shared by three entrants.
        if (primary) {
          avgPerEntrant = 2;
        }
      }
      if (size >= 4) {
        add('Third place match', 1, bestOfThird);
        if (primary && flag(settings.consolation_round)) {
          add('Consolation round', Math.floor(size / 2) - 1, bestOf);
        }
      }
    }

    function lobbies(size, isDouble) {
      var lobbySize = whole(settings.group_size_max, DEFAULTS.lobbySize, 2, 255);
      var advancing = whole(
        settings.advancement_count, DEFAULTS.advancement, 1, 255
      );
      var left = size;
      var round = 0;
      var before = matches;
      var depth = 0;
      for (;;) {
        var games = Math.ceil(left / lobbySize);
        round++;
        depth++;
        add('Round %(round)s', games, 1, {round: round});
        // Stops as well when the settings never shrink the field.
        if (games <= 1 || games * advancing >= left) {
          break;
        }
        left = games * advancing;
      }
      if (isDouble) {
        add('Losers bracket', Math.max(1, matches - before - 1), 1);
        depth *= 2;
      }
      maxPerEntrant += depth;
    }

    function groupStage() {
      var groups = playoffs
        ? whole(settings.playoff_group_count, DEFAULTS.groups, 1, 255)
        : 1;
      groups = Math.min(groups, Math.floor(n / 2));
      var small = Math.floor(n / groups);
      var big = n % groups;
      var games =
        big * (small + 1) * small / 2 + (groups - big) * small * (small - 1) / 2;
      minPerEntrant = small - 1;
      maxPerEntrant = small - 1 + (big ? 1 : 0);
      // An odd group needs one extra time block, as somebody always pauses.
      var blocks = maxPerEntrant + (maxPerEntrant % 2 === 0 ? 1 : 0);
      rounds.push({
        label: groups === 1 ? 'One group' : '%(count)s groups',
        params: groups === 1 ? {} : {count: groups},
        count: games
      });
      matches += games;
      slots += Math.max(blocks, Math.ceil(games / parallel)) * bestOf;
      if (playoffs) {
        var per = whole(
          settings.playoff_qualifiers_per_group,
          DEFAULTS.qualifiersPerGroup, 1, MAX_COUNT
        );
        var size = Math.max(2, Math.min(n, groups * per));
        // Below 4 qualifiers the engine runs single elimination.
        bracket(
          size,
          settings.playoff_elimination_mode === 'DOUBLE_ELIMINATION' &&
            size >= 4,
          false
        );
      }
    }

    if (format === 'HIGHSCORE') {
      playoffs = flag(settings.playoff_enabled);
      var attempts = whole(settings.attempts, DEFAULTS.attempts, 1, 99);
      add('Attempts', n * attempts, 1);
      maxPerEntrant = attempts;
      if (playoffs) {
        var qualifiers = whole(
          settings.playoff_qualifier_count, n, 2, MAX_COUNT
        );
        lobbies(
          Math.min(n, qualifiers),
          settings.playoff_elimination_mode === 'DOUBLE_ELIMINATION'
        );
      }
    } else if (format === 'FREE_FOR_ALL') {
      lobbies(n, mode === 'DOUBLE_ELIMINATION');
    } else if (mode === 'ROUND_ROBIN') {
      playoffs = flag(settings.playoff_enabled);
      groupStage();
    } else {
      bracket(n, mode === 'DOUBLE_ELIMINATION', true);
    }

    var block = matchMinutes + changeover;
    var pause = playoffs
      ? whole(
        settings.playoff_break_minutes, DEFAULTS.playoffBreakMinutes, 0, 1440
      )
      : 0;
    var minutes = slots * block - changeover + pause;
    var extraMinutes = extraMatch ? bestOfFinal * block : 0;

    var start = minuteStamp(settings.start_time);
    var end = minuteStamp(settings.planned_end);
    var overrun = 0;
    if (start !== null && end !== null && end > start) {
      overrun = Math.max(0, start + minutes + extraMinutes - end);
    }

    return {
      rounds: rounds,
      matches: matches,
      extraMatch: extraMatch,
      minPerEntrant: minPerEntrant,
      maxPerEntrant: maxPerEntrant,
      avgPerEntrant: avgPerEntrant,
      byes: byes,
      slots: slots,
      minutes: minutes,
      extraMinutes: extraMinutes,
      overrunMinutes: overrun,
      parallelMatches: parallel,
      changeoverMinutes: changeover
    };
  }

  return {
    plan: plan,
    ESTIMATE_MSGID: ESTIMATE_MSGID,
    OVERRUN_MSGID: OVERRUN_MSGID
  };
});
