/*
 * Controller of the tournament creation wizard.
 *
 * This is convenience only. The server is the actual gate: the create form,
 * `validate_tournament_settings` and the final POST re-validate everything,
 * including authorisation, party ownership, image and request state. Nothing
 * here may be the only place a rule is enforced, and the form must keep
 * working when this file does not run.
 *
 * Progressive enhancement of `form[data-lt-wizard]`:
 *   - turns the fieldsets into steps with a step bar and Back/Continue
 *   - adds the mode selects, presets and the live summary with the run
 *     simulation (`LtTournamentSchedule`)
 *   - shows live errors, dependent-change notices and the review
 *   - asks the server for a pre-check when the review step opens
 *   - keeps the entries in sessionStorage until the form is submitted
 *     (not in edit mode: stored values must not meet a stale draft)
 *   - in edit mode (`config.mode === 'edit'`) every step is reachable, Enter
 *     saves from any of them and errors on unchanged or locked fields do not
 *     block it
 *
 * Rules come from `LtCreateWizardRules` (no rule logic lives here).
 * Text comes only from the JSON config island (`strings`, keyed by the
 * English msgid) via `t(msgid, params)`. All DOM patching goes through
 * `textContent` and attribute setters; user- or server-derived strings never
 * reach a markup-parsing setter.
 *
 * The image module (`lan_tournament_create_wizard_image.js`) talks to this
 * file through events on `document`:
 *   - in:  `lt-wizard:image-state`, detail
 *          {status: 'none'|'uploading'|'done'|'error', imageId: string|null,
 *           filename: string|null, url: string|null, width: number|null,
 *           height: number|null, pct: number|null}
 *   - out: `lt-wizard:image-restore`, same detail, fired once after a
 *          session restore so the module can redraw the staged image
 */
(function () {
  'use strict';

  var Rules = window.LtCreateWizardRules;
  var Schedule = window.LtTournamentSchedule;

  var STEP_COUNT = 7;
  var REVIEW_STEP = 6;
  var PLAYOFF_STEP = 3;
  var PRECHECK_TIMEOUT_MS = 5000;
  var TOAST_MS = 3000;
  var PREVIEW_MAX_ROWS = 32;
  var SESSION_EXCLUDE = [
    'submission_token', 'image_id', 'draft_id', 'draft_version', 'draft_kind',
    'settings_fingerprint',
    'step'
  ];
  var UNMANAGED = ['image', 'from_request_id'].concat(SESSION_EXCLUDE);
  var LABEL_PARAMS = ['other', 'mode', 'format', 'type'];
  var POINTS_TOO_HIGH = 'Points may be at most %(max)s.';
  var POINTS_TOO_LOW = 'Points may be at least %(min)s.';
  var PLAYOFF_QUALIFIERS_CAPTION =
    'At least 2 and at least the min. lobby size (%(min)s). ' +
    'The first phase ends with "Close qualification".';
  // The summary line of these errors shows the first sentence only.
  // The longer label first: "Min. players" is part of its per-team form.
  var FIELD_WORDS = [
    ['Min. players per team', 'Minimum line-up to start'],
    ['Max. players per team', 'Active players per team'],
    ['Min. players', 'Minimum players'],
    ['Max. players', 'Maximum players'],
    ['Min. teams', 'Minimum teams'],
    ['Max. teams', 'Maximum teams']
  ];
  var LEAD_SENTENCE_ONLY = [
    'With at most %(n)s teams no group of at least %(min)s teams can form. ' +
      'Lower the minimum to %(n)s or raise "Max. teams" in step 3.',
    'With at most %(n)s players no group of at least %(min)s can form. ' +
      'Lower the minimum or raise "Max. players" in step 3.'
  ];
  var BOLD_ON = '\u0001';
  var BOLD_OFF = '\u0002';
  var NOTICE_STEPS = 1;
  var SOURCE_PARAMS = ['draft', 'template', 'copy_from'];
  var SIMULATION_DEFAULT = 16;
  var SIMULATION_UNLIMITED = 256;
  var TEAM_PRESETS = [1, 2, 3, 4, 5, 6];
  var MODE_CHOICES = [
    {key: 'se', format: 'ONE_V_ONE', mode: 'SINGLE_ELIMINATION',
      label: 'Single elimination',
      text: 'One defeat ends the tournament.'},
    {key: 'de', format: 'ONE_V_ONE', mode: 'DOUBLE_ELIMINATION',
      label: 'Double elimination',
      text: 'After the first defeat play continues in the losers bracket.'},
    {key: 'rr', format: 'ONE_V_ONE', mode: 'ROUND_ROBIN',
      label: 'Everyone plays everyone',
      text: 'Everyone plays everyone once. With playoffs you can form groups.'},
    {key: 'ffa', format: 'FREE_FOR_ALL', mode: null, label: 'Free-for-All',
      text: 'Several participants play at the same time. The placement ' +
        'decides the points.'},
    {key: 'hs', format: 'HIGHSCORE', mode: 'NONE', label: 'Highscore',
      text: 'Single results decide the leaderboard.'}
  ];
  // Short tile labels for the round labels of the run simulation.
  var SHORT_ROUND_LABELS = {
    'Round %(round)s': 'R%(round)s',
    'Quarterfinals': 'QF',
    'Semifinals': 'Semis',
    'Winners bracket final': 'WB final',
    '%(count)s groups': '%(count)s gr.',
    'Losers bracket': 'Lower',
    'Grand final': 'GF',
    'Third place match': 'P3',
    'Match for places 2 and 3': 'P2/3',
    'Consolation round': 'Cons.'
  };
  // Card choices that become a select once the script runs.
  var CHOICE_SELECTS = [
    'score_ordering', 'playoff_elimination_mode', 'playoff_release_mode'
  ];
  var STEP_TITLES = [
    'Foundations', 'Game format', 'Participation', 'Rules', 'Schedule',
    'Organisation', 'Overview'
  ];
  var PLAYOFF_STEP_FIELDS = [
    'playoff_enabled', 'playoff_group_count', 'playoff_qualifiers_per_group',
    'playoff_qualifier_count', 'playoff_elimination_mode',
    'playoff_release_mode'
  ];
  var SCOPE_KEYS = {
    'solo': 'solo',
    'team': 'team',
    'team-players': 'team',
    'one-v-one': 'oneVOne',
    'tmt2': 'tmt2',
    'tmt2-off': 'tmt2Off',
    'bracket-reset': 'bracketReset',
    'highscore': 'highscore',
    'ffa': 'ffa',
    'ffa-preview': 'ffaFormat',
    'ffa-de': 'ffaDe',
    'playoff-none': 'playoffNone',
    'playoff-intro-rr': 'playoffKindRr',
    'playoff-intro-hs': 'playoffKindHs',
    'playoff-toggle': 'playoffEligible',
    'playoff-rr': 'playoffRr',
    'playoff-rr-mode': 'playoffRr',
    'playoff-hs': 'playoffHs',
    'playoff-hs-ffa': 'playoffHs',
    'playoff-on': 'playoffOn'
  };
  var PLAYOFF_RR_COUNTS = ['playoff_group_count', 'playoff_qualifiers_per_group'];
  var PLAYOFF_HS_COUNTS = ['playoff_qualifier_count'];
  // Free-for-All pieces that move onto the Playoffs step for Highscore.
  var SOLO_COUNTS = ['min_players', 'max_players'];
  var TEAM_COUNTS = [
    'min_teams', 'max_teams', 'min_players_in_team', 'max_players_in_team'
  ];
  var FFA_FIELDS = [
    'point_table', 'group_size_min', 'group_size_max', 'advancement_count'
  ];
  var COUNT_LIMIT_KEYS = {
    name: 'nameMax', game: 'gameMax', description: 'textMax',
    ruleset: 'textMax'
  };

  function el(tag, className, text) {
    var node = document.createElement(tag);
    if (className) {
      node.className = className;
    }
    if (text !== undefined && text !== null) {
      node.textContent = text;
    }
    return node;
  }

  function qs(root, selector) {
    return root.querySelector(selector);
  }

  function qsa(root, selector) {
    return Array.prototype.slice.call(root.querySelectorAll(selector));
  }

  function copy(source) {
    var result = {};
    Object.keys(source || {}).forEach(function (key) {
      result[key] = source[key];
    });
    return result;
  }

  function chars(text) {
    return Array.from(String(text || '')).length;
  }

  function isBlank(value) {
    return value === undefined || value === null || String(value).trim() === '';
  }

  // A stored flag as the server renders it: 'y', 'True', true.
  function isOn(value) {
    return value === true ||
      /^(y|yes|true|on|1)$/i.test(
        value === undefined || value === null ? '' : String(value).trim()
      );
  }

  function positiveOrZero(raw) {
    return /^\s*\d+\s*$/.test(String(raw)) ? parseInt(raw, 10) : null;
  }

  // What the waitlist does: 'off', 'automatic' or 'orga'. Without a limit the
  // tournament never fills up, so there is nothing to wait for.
  function waitlistMode(values) {
    var limit = positiveOrZero(values.contestant_type === 'TEAM'
      ? values.max_teams : values.max_players);
    if (!isOn(values.waitlist_enabled) || !limit) {
      return 'off';
    }
    return isOn(values.waitlist_auto_promote) ? 'automatic' : 'orga';
  }

  // The numbers of "at most 5 + 2 = 7", or null if one is missing or invalid.
  function rosterSum(values, countMax, substituteRange) {
    var active = positiveOrZero(values.max_players_in_team);
    var substitutes = positiveOrZero(values.max_substitutes);
    if (
      active === null || active < 1 || active > countMax ||
      substitutes === null || substitutes < substituteRange[0] ||
      substitutes > substituteRange[1]
    ) {
      return null;
    }
    return {
      active: active, substitutes: substitutes, total: active + substitutes
    };
  }

  function setShown(node, shown) {
    node.hidden = !shown;
    node.style.display = shown ? '' : 'none';
  }

  function readConfig() {
    var island = document.getElementById('lt-create-wizard-config');
    if (!island) {
      return null;
    }
    try {
      return JSON.parse(island.textContent);
    } catch (e) {
      return null;
    }
  }

  function init() {
    var form = qs(document, 'form[data-lt-wizard]');
    var config = readConfig();
    if (!form || !config || !Rules) {
      return;
    }
    var layout = form.closest('.lt-wiz-layout') || form.parentNode;
    var page = layout.parentNode;
    var matchMode = qs(form, '[data-wiz-1v1-mode]');
    var matchFactHead = matchMode && matchMode.parentNode;
    var iconsUrl = layout.getAttribute('data-wiz-icons') || '';
    var strings = config.strings || {};
    var limits = config.limits || {};
    var editMode = config.mode === 'edit';
    var templateMode = config.mode === 'template';

    var stepEls = qsa(form, '[data-wiz-step]');
    if (stepEls.length !== STEP_COUNT) {
      return;
    }
    var noticesEl = qs(document, '[data-wiz-notices]');
    var announceEl = qs(document, '[data-wiz-announce]');
    var navEl = qs(form, '[data-wiz-nav]');
    var submitBtn = qs(form, '[data-wiz-submit]');
    var reviewEl = qs(form, '[data-wiz-review]');
    var previewEl = qs(form, '[data-wiz-preview]');
    var reqMapEl = qs(form, '[data-wiz-reqmap]');
    var fileInput = qs(form, 'input[type="file"]');
    var serverRefusalEl = qs(form, '[data-wiz-refusal]');
    var draftBtn = qs(form, '[data-wiz-draft]');
    var stepInput = qs(form, '[data-wiz-step-input]');
    var summaryEl = qs(document, '[data-wiz-summary]');
    var lockedFields = config.lockedFields;
    var lockBanner = qs(page, '[data-wiz-lock-banner]');

    var state = {
      step: 0,
      visited: {},
      // Steps the user has opened: their missing entries are listed.
      seen: {},
      // The form opened with saved values (edit, draft, template, copy).
      stored: false,
      // The entries as the server sent them.
      baseline: {},
      unsaved: false,
      formatUndo: null,
      shown: {},
      touched: {},
      notices: [],
      reqMap: null,
      unlinked: false,
      server: {},
      check: null,
      checkSeq: 0,
      checkAbort: null,
      image: {status: 'none'},
      submitting: false,
      headerSubmit: false,
      limits: {},
      sim: null,
      reviewTab: 'config',
      narrowPreview: false,
      values: {},
      result: {errors: {}, warnings: {}}
    };
    var pending = {focus: null};

    /* ---------- text ---------- */

    function t(msgid, params) {
      var text = Object.prototype.hasOwnProperty.call(strings, msgid)
        ? strings[msgid]
        : msgid;
      return Rules.format(text, params);
    }

    function coinText(n) {
      return t(n === 1 ? '%(n)s Coin' : '%(n)s Coins', {n: n});
    }

    function stepTitle(i) {
      return t(STEP_TITLES[i]);
    }

    function attentionMessage(count) {
      return t(
        count === 1
          ? '%(n)s entry needs attention'
          : '%(n)s entries need attention',
        {n: count}
      );
    }

    function tMessage(msg) {
      var params = {};
      var given = msg.params || {};
      Object.keys(given).forEach(function (key) {
        var value = given[key];
        if (LABEL_PARAMS.indexOf(key) !== -1) {
          value = t(value);
        } else if (
          (key === 'max' && msg.msgid === POINTS_TOO_HIGH) ||
          (key === 'min' && msg.msgid === POINTS_TOO_LOW)
        ) {
          value = formatNumber(value);
        } else if (key === 'fields' && Array.isArray(value)) {
          value = value.map(function (item) {
            return t(item.label) + ' (' + item.value + ')';
          }).join(', ');
        }
        params[key] = value;
      });
      return t(msg.msgid, params);
    }

    function announce(text) {
      if (announceEl) {
        announceEl.textContent = text;
      }
    }

    // A short visible note; the live region reads it out.
    var toastEl = null;
    var toastTimer = null;
    function toast(text) {
      if (!toastEl) {
        toastEl = el('div', 'lt-wiz-toast');
        toastEl.setAttribute('aria-hidden', 'true');
        page.appendChild(toastEl);
      }
      toastEl.textContent = text;
      setShown(toastEl, true);
      clearTimeout(toastTimer);
      toastTimer = setTimeout(function () {
        setShown(toastEl, false);
      }, TOAST_MS);
    }

    /* ---------- form values ---------- */

    function named(name) {
      return qsa(form, '[name="' + name + '"]').filter(function (node) {
        return node.type !== 'file';
      });
    }

    function readValues() {
      var values = {};
      qsa(form, 'input[name], select[name], textarea[name]').forEach(
        function (node) {
          var name = node.name;
          if (node.type === 'file' || node.type === 'submit') {
            return;
          }
          if (node.type === 'radio') {
            if (!Object.prototype.hasOwnProperty.call(values, name)) {
              values[name] = null;
            }
            if (node.checked) {
              values[name] = node.value;
            }
          } else if (node.type === 'checkbox') {
            values[name] = node.checked;
          } else {
            values[name] = node.value;
          }
        }
      );
      return values;
    }

    function writeValue(name, value) {
      named(name).forEach(function (node) {
        if (node.type === 'radio') {
          node.checked = value !== null && value !== undefined &&
            node.value === value;
        } else if (node.type === 'checkbox') {
          node.checked = !!value;
        } else {
          node.value = value === null || value === undefined ? '' : value;
        }
      });
    }

    function validationValues(values) {
      var scopes = Rules.applicableScopes(values);
      var result = copy(values);
      function blank(names) {
        names.forEach(function (name) { result[name] = ''; });
      }
      if (!scopes.solo) {
        blank(SOLO_COUNTS);
      }
      if (!scopes.team) {
        blank(TEAM_COUNTS);
      }
      if (!scopes.ffa) {
        blank(FFA_FIELDS);
      }
      if (!scopes.playoffRr) {
        blank(PLAYOFF_RR_COUNTS);
      }
      if (!scopes.playoffHs) {
        blank(PLAYOFF_HS_COUNTS);
      }
      if (!scopes.highscore) {
        result.score_ordering = null;
      }
      result.reqMap = state.reqMap;
      return result;
    }

    function rulesContext() {
      return {
        limits: limits,
        capacity: config.capacity,
        validCombinations: config.validCombinations,
        fromRequest: !!config.request && !state.unlinked,
        requireStructure: config.requireStructure !== false
      };
    }

    // In edit mode the errors the server forgives (unchanged stored values,
    // locked fields) must not block Save either.
    function validateValues(values) {
      var checked = validationValues(values);
      var result = Rules.validate(checked, rulesContext());
      if (editMode) {
        result.errors = Rules.dropEditExemptErrors(result.errors, checked, {
          storedValues: config.storedValues,
          editExemptFields: config.editExemptFields,
          minMaxPairs: config.minMaxPairs,
          lockedFields: config.lockedFields
        });
      }
      return result;
    }

    function stepOf(field) {
      return Rules.stepOf(field, state.values);
    }

    function isManaged(field) {
      return UNMANAGED.indexOf(field) === -1;
    }

    /* Every error that blocks Continue: client rules plus server errors. */
    function allErrors() {
      var errors = {};
      Object.keys(state.result.errors).forEach(function (field) {
        errors[field] = state.result.errors[field];
      });
      Object.keys(state.server).forEach(function (field) {
        if (isManaged(field) && state.server[field].length) {
          errors[field] = errors[field] || {
            msgid: state.server[field][0], params: {}, server: true
          };
        }
      });
      return errors;
    }

    function stepErrors(i) {
      var errors = allErrors();
      return Rules.stepFields(i, state.values).filter(function (field) {
        return Object.prototype.hasOwnProperty.call(errors, field) &&
          isManaged(field);
      });
    }

    function allErrorFields() {
      var found = [];
      for (var i = 0; i < REVIEW_STEP; i++) {
        found = found.concat(stepErrors(i));
      }
      return found;
    }

    /* ---------- scopes ---------- */

    // The Free-for-All fields of a highscore playoff phase and the playoff
    // mode cards are pieces that move between slots with the format, so
    // that each field exists once and the form keeps its unique names.
    function placePieces(values) {
      var scopes = Rules.applicableScopes(values);
      var highscore = Rules.playoffKind(values) === 'hs';
      qsa(form, '[data-wiz-piece]').forEach(function (piece) {
        var name = piece.getAttribute('data-wiz-piece');
        var moved = name === 'playoff-mode' ? highscore : scopes.ffaPlayoff;
        var slot = qs(
          form, '[data-wiz-slot="' + name + (moved ? '-moved' : '') + '"]'
        );
        if (slot && piece.parentNode !== slot) {
          slot.appendChild(piece);
        }
      });
    }

    function applyScopes(values) {
      var scopes = Rules.applicableScopes(values);
      qsa(form, '[data-wiz-scope]').forEach(function (scopeEl) {
        var key = SCOPE_KEYS[scopeEl.getAttribute('data-wiz-scope')];
        var active = !!scopes[key];
        setShown(scopeEl, active);
        qsa(scopeEl, 'input, select, textarea, button').forEach(
          function (control) {
            if (active) {
              if (control.hasAttribute('data-wiz-scope-off')) {
                control.disabled = Rules.isControlDisabled(
                  control.name, config.lockedFields, false
                );
                control.removeAttribute('data-wiz-scope-off');
              }
            } else if (!control.disabled) {
              control.disabled = true;
              control.setAttribute('data-wiz-scope-off', '');
            }
          }
        );
      });
    }

    /* ---------- steps, step bar, navigation ---------- */

    var choiceSelects = [];
    var stepperEl = null;
    var stepButtons = [];
    var backBtn = null;
    var nextBtn = null;
    var cancelLink = null;

    function button(className, text) {
      var node = el('button', className, text);
      node.type = 'button';
      return node;
    }

    function icon(name) {
      var ns = 'http://www.w3.org/2000/svg';
      var svg = document.createElementNS(ns, 'svg');
      svg.setAttribute('class', 'icon');
      svg.setAttribute('aria-hidden', 'true');
      svg.setAttribute('focusable', 'false');
      var use = document.createElementNS(ns, 'use');
      use.setAttribute('href', iconsUrl + '#' + name);
      svg.appendChild(use);
      return svg;
    }

    function setLabel(node, name, text) {
      node.textContent = text;
      node.insertBefore(icon(name), node.firstChild);
    }

    function buildStepper() {
      var nav = el('nav', 'lt-wiz-steps');
      nav.setAttribute(
        'aria-label',
        editMode ? t('Edit tournament') : t('Create tournament')
      );
      var list = el('ol');
      for (var i = 0; i < STEP_COUNT; i++) {
        var item = el('li');
        var control = button('lt-wiz-steps__btn');
        control.setAttribute('data-wiz-goto', String(i));
        var number = el('span', 'lt-wiz-steps__n', String(i + 1));
        number.setAttribute('aria-hidden', 'true');
        control.appendChild(number);
        control.appendChild(el('span', 'lt-wiz-steps__t', stepTitle(i)));
        control.appendChild(el('span', 'lt-wiz-sr'));
        item.appendChild(control);
        list.appendChild(item);
        stepButtons.push(control);
      }
      nav.appendChild(list);
      layout.parentNode.insertBefore(nav, layout);
      stepperEl = nav;
    }

    function partsText(parts) {
      return parts.map(function (part) {
        return Object.prototype.hasOwnProperty.call(part, 'text')
          ? part.text
          : t(part.msgid, part.params);
      }).join(' · ');
    }

    function statusLabel(status) {
      return {
        cur: t('current step'), done: t('done'), err: t('has errors'),
        skip: t('not needed'), todo: t('still open')
      }[status];
    }

    function updateStepper(values) {
      var errors = allErrors();
      var snapshot = {
        step: state.step, visited: state.visited, stored: state.stored,
        values: values
      };
      stepButtons.forEach(function (control, i) {
        var status = Rules.stepStatus(i, snapshot, errors);
        control.className = 'lt-wiz-steps__btn is-' + status;
        control.lastChild.textContent = ' (' + statusLabel(status) + ')';
        if (status === 'cur') {
          control.setAttribute('aria-current', 'step');
        } else {
          control.removeAttribute('aria-current');
        }
      });
    }

    // Keeps the current step visible where the bar scrolls sideways.
    function revealStep() {
      var list = stepperEl && stepperEl.firstChild;
      var item = list && stepButtons[state.step].parentNode;
      if (item) {
        list.scrollLeft = item.offsetLeft - list.offsetLeft -
          (list.clientWidth - item.offsetWidth) / 2;
      }
    }

    function buildNav() {
      backBtn = button('button');
      backBtn.setAttribute('data-wiz-back', '');
      nextBtn = button('button color-primary');
      nextBtn.setAttribute('data-wiz-next', '');
      cancelLink = qs(navEl, '[data-wiz-cancel]');
      navEl.insertBefore(nextBtn, navEl.firstChild);
      if (cancelLink) {
        navEl.insertBefore(cancelLink, navEl.firstChild);
      }
      navEl.insertBefore(backBtn, navEl.firstChild);
    }

    function submitIcon() {
      return editMode || templateMode ? 'floppy' : 'plus';
    }

    function submitLabel() {
      if (editMode) {
        return state.submitting ? t('Saving …') : t('Save changes');
      }
      if (templateMode) {
        return state.submitting ? t('Saving …') : t('Save template');
      }
      return state.submitting ? t('Creating …') : t('Create tournament');
    }

    function updateNav(values) {
      var last = state.step === REVIEW_STEP;
      setShown(backBtn, state.step !== 0);
      setLabel(backBtn, 'chevron-left', t('Back'));
      if (cancelLink) {
        setShown(cancelLink, state.step === 0);
        setLabel(cancelLink, 'chevron-left', t('Cancel'));
      }
      setShown(nextBtn, !last);
      setLabel(nextBtn, 'chevron-right', t('Continue'));
      setShown(submitBtn, last);
      var blocked = !!state.submitting || state.image.status === 'uploading';
      var proxies = qsa(page, '[data-wiz-submit-proxy]');
      proxies.concat(qsa(page, '[data-wiz-draft-proxy]'), [submitBtn]).forEach(
        function (control) {
          if (blocked) {
            control.setAttribute('aria-disabled', 'true');
          } else {
            control.removeAttribute('aria-disabled');
          }
        }
      );
      setLabel(submitBtn, 'floppy', submitLabel());
      proxies.forEach(function (control) {
        setLabel(control, submitIcon(), submitLabel());
      });
    }

    function showStep() {
      stepEls.forEach(function (stepEl, i) {
        var current = i === state.step;
        setShown(stepEl, current);
        stepEl.classList.toggle('is-current', current);
      });
      var heading = headingOf(state.step);
      if (lockBanner && heading) {
        var head = heading.parentNode.tagName === 'LEGEND'
          ? heading.parentNode : heading;
        if (head.nextSibling !== lockBanner) {
          head.parentNode.insertBefore(lockBanner, head.nextSibling);
        }
      }
      // The buttons close the box of the current step.
      if (navEl.parentNode !== stepEls[state.step]) {
        stepEls[state.step].appendChild(navEl);
      }
    }

    function headingOf(i) {
      return qs(stepEls[i], '[data-wiz-step-heading]');
    }

    function focusHeading() {
      var heading = headingOf(state.step);
      if (heading) {
        heading.focus();
      }
    }

    function goTo(i) {
      state.step = i;
      state.notices = state.notices.filter(function (notice) {
        if (notice.steps > 0) {
          notice.steps -= 1;
          return true;
        }
        return false;
      });
      renderNotices();
      hideErrsum();
      if (i !== REVIEW_STEP) {
        cancelPrecheck();
      }
      render();
      revealStep();
      focusHeading();
      announce(
        t('Step %(n)s of %(total)s', {n: i + 1, total: STEP_COUNT}) + ': ' +
        stepTitle(i)
      );
      if (i === REVIEW_STEP) {
        startPrecheck();
      }
    }

    function goNext() {
      var errs = stepErrors(state.step);
      if (errs.length) {
        state.shown[state.step] = true;
        render();
        showErrsum(errs);
        announce(attentionMessage(errs.length));
        return;
      }
      state.visited[state.step] = true;
      goTo(Rules.nextStep(state.step, state.values));
    }

    function goBack() {
      state.visited[state.step] = true;
      goTo(Rules.prevStep(state.step, state.values));
    }

    function goToStep(i, force) {
      if (i === state.step && !force) {
        return;
      }
      state.visited[state.step] = true;
      goTo(i);
      if (i < REVIEW_STEP && (force || state.visited[i])) {
        var first = stepErrors(i)[0];
        if (first) {
          state.shown[i] = true;
          render();
          focusField(first);
        }
      }
    }

    /* ---------- render ---------- */

    function render() {
      var values = readValues();
      state.values = copy(values);
      state.values.reqMap = state.reqMap;
      placePieces(values);
      applyScopes(values);
      state.result = validateValues(values);
      state.seen[state.step] = true;
      showStep();
      renderFieldMessages();
      refreshErrsum();
      renderAux(values);
      updateStepper(state.values);
      updateNav(state.values);
      paintSummary(state.values);
      if (stepInput) {
        stepInput.value = String(state.step + 1);
      }
      saveSession();
    }

    /* ---------- labels ---------- */

    function ownText(node) {
      var text = '';
      Array.prototype.forEach.call(node.childNodes, function (child) {
        if (child.nodeType === 3) {
          text += child.nodeValue;
        }
      });
      return text.replace(/\s+/g, ' ').trim();
    }

    function labelOf(name) {
      if (name === 'req_map') {
        return t('From the request');
      }
      var wrap = qs(form, '[data-wiz-field="' + name + '"]');
      if (wrap && wrap.hasAttribute('data-wiz-label')) {
        return wrap.getAttribute('data-wiz-label');
      }
      var node = wrap &&
        qs(wrap, 'label.form-label, legend.form-label, div.form-label');
      if (!node && wrap) {
        node = qs(wrap, '.form-check-label span');
      }
      var text = node ? ownText(node) : '';
      return text || name;
    }

    function choiceLabel(field, value) {
      if (isBlank(value)) {
        return '';
      }
      var input = qs(
        form,
        '[data-wiz-choice="' + field + '"] input[value="' + value + '"]'
      );
      var title = input && input.parentNode &&
        qs(input.parentNode, '.lt-wiz-card__title');
      return title ? ownText(title) : String(value);
    }

    /* ---------- field messages ---------- */

    function fieldMessage(field) {
      if (state.server[field] && state.server[field].length) {
        return {kind: 'error', texts: state.server[field]};
      }
      var error = state.result.errors[field];
      if (
        error &&
        (state.touched[field] || state.shown[stepOf(field)])
      ) {
        return {kind: 'error', texts: [tMessage(error)]};
      }
      var warning = state.result.warnings[field];
      if (warning) {
        return {kind: 'warning', texts: [tMessage(warning)]};
      }
      return null;
    }

    // Text with the "Step 3" reference turned into a link to that step.
    function appendLinked(node, text) {
      var label = t('Step %(n)s', {n: 3});
      var at = text.toLowerCase().lastIndexOf(label.toLowerCase());
      if (at === -1) {
        node.appendChild(document.createTextNode(text));
        return;
      }
      node.appendChild(document.createTextNode(text.slice(0, at)));
      var link = el('a', null, text.slice(at, at + label.length));
      link.setAttribute('href', '#');
      link.setAttribute('data-wiz-goto', '2');
      link.setAttribute('data-wiz-force', '');
      node.appendChild(link);
      node.appendChild(document.createTextNode(text.slice(at + label.length)));
    }

    function paintMessages(container, msg) {
      container.textContent = '';
      if (!msg) {
        return;
      }
      if (msg.kind === 'error') {
        var list = el('ol', 'form-errors');
        msg.texts.forEach(function (text) {
          var item = el('li');
          item.appendChild(el('strong', null, t('Error') + ':'));
          item.appendChild(document.createTextNode(' '));
          var body = el('span');
          appendLinked(body, text);
          item.appendChild(body);
          list.appendChild(item);
        });
        container.appendChild(list);
      } else {
        var warning = el('div', 'lt-wiz-fwarn');
        var body = el('span');
        body.appendChild(el('span', 'lt-wiz-sr', t('Note:') + ' '));
        body.appendChild(document.createTextNode(msg.texts[0]));
        warning.appendChild(body);
        container.appendChild(warning);
      }
    }

    function setInvalid(field, invalid) {
      var wrap = qs(form, '[data-wiz-field="' + field + '"]');
      if (wrap) {
        wrap.classList.toggle('invalid', invalid);
      }
      var controls = wrap && wrap.hasAttribute('data-wiz-choice')
        ? [wrap].concat(qsa(wrap, 'select[data-wiz-proxy]'))
        : named(field).filter(function (node) {
          return node.type !== 'radio' && node.type !== 'hidden';
        });
      var errEl = wrap && qs(wrap, '[data-wiz-err-for]');
      var errId = errEl ? errEl.id : '';
      controls.forEach(function (node) {
        if (!node.hasAttribute('data-wiz-dby')) {
          node.setAttribute(
            'data-wiz-dby', node.getAttribute('aria-describedby') || ''
          );
        }
        var base = node.getAttribute('data-wiz-dby');
        var described = invalid && errId ? (base + ' ' + errId).trim() : base;
        if (invalid) {
          node.setAttribute('aria-invalid', 'true');
        } else {
          node.removeAttribute('aria-invalid');
        }
        if (described) {
          node.setAttribute('aria-describedby', described);
        } else {
          node.removeAttribute('aria-describedby');
        }
      });
    }

    function renderFieldMessages() {
      Rules.STEP_FIELDS.forEach(function (fields) {
        fields.forEach(function (field) {
          if (!isManaged(field)) {
            return;
          }
          var msg = fieldMessage(field);
          var key = msg ? msg.kind + '|' + msg.texts.join('\u0001') : '';
          qsa(form, '[data-wiz-err-for="' + field + '"]').forEach(
            function (container) {
              if (container.getAttribute('data-wiz-rendered') !== key) {
                container.setAttribute('data-wiz-rendered', key);
                paintMessages(container, msg);
              }
            }
          );
          setInvalid(field, !!msg && msg.kind === 'error');
        });
      });
    }

    /* ---------- error summary and focus ---------- */

    var errsumEl = qs(document, '[data-wiz-errsum]');
    var errsumAnchor = noticesEl;
    var errsumLive = false;
    var errsumKey = '';
    var errsumTexts = {};

    function hideErrsum() {
      errsumLive = false;
      if (errsumEl && errsumEl.parentNode) {
        errsumEl.parentNode.removeChild(errsumEl);
      }
    }

    function fieldId(field) {
      var wrap = qs(form, '[data-wiz-field="' + field + '"]');
      if (wrap && wrap.hasAttribute('data-wiz-choice')) {
        return wrap.id || field;
      }
      var control = named(field).filter(function (node) {
        return node.type !== 'hidden' && node.type !== 'radio';
      })[0];
      return control && control.id ? control.id : field;
    }

    function focusField(field) {
      var target = null;
      var chosen = choiceSelects.filter(function (item) {
        return item.field === field;
      })[0];
      var proxy = field === 'contestant_type' ? contestantSelect
        : field === 'game_format' || field === 'elimination_mode'
          ? modeSelect : chosen && chosen.select;
      if (proxy) {
        target = proxy;
      } else if (field === 'req_map') {
        target = reqMapEl;
      } else {
        target = document.getElementById(fieldId(field));
      }
      if (target && target.focus) {
        target.focus();
      }
    }

    // Server texts name the form labels; the summary uses the field words.
    function fieldWords(text) {
      FIELD_WORDS.forEach(function (pair) {
        text = text.split(t(pair[0])).join(t(pair[1]));
      });
      return text;
    }

    function errsumText(field) {
      var msg = fieldMessage(field);
      var error = allErrors()[field];
      var text = msg && msg.kind === 'error'
        ? msg.texts[0]
        : error ? tMessage(error) : '';
      if (error && LEAD_SENTENCE_ONLY.indexOf(error.msgid) !== -1) {
        var end = text.indexOf('. ');
        if (end !== -1) {
          text = text.slice(0, end + 1);
        }
      }
      return fieldWords(text);
    }

    // The summary follows the step's errors: rebuilt when the set of fields
    // changes, otherwise only the texts are updated, which a screen reader
    // does not read out again.
    function paintErrsum(fields) {
      var key = fields.join('|');
      if (key === errsumKey && errsumEl.firstChild) {
        fields.forEach(function (field) {
          var node = errsumTexts[field];
          var text = errsumText(field);
          var next = text ? ': ' + text : '';
          if (node && node.nodeValue !== next) {
            node.nodeValue = next;
          }
        });
        return;
      }
      errsumKey = key;
      errsumTexts = {};
      errsumEl.textContent = '';
      errsumEl.appendChild(el(
        'strong', null,
        attentionMessage(fields.length)
      ));
      var list = el('ul');
      fields.forEach(function (field) {
        var item = el('li');
        var link = el('a', null, labelOf(field));
        link.setAttribute('href', '#' + fieldId(field));
        link.setAttribute('data-wiz-focus', field);
        item.appendChild(link);
        var text = errsumText(field);
        var node = document.createTextNode(text ? ': ' + text : '');
        item.appendChild(node);
        errsumTexts[field] = node;
        list.appendChild(item);
      });
      errsumEl.appendChild(list);
    }

    function showErrsum(fields) {
      if (!errsumEl) {
        errsumEl = el('div', 'notification color-danger block');
        errsumEl.setAttribute('role', 'alert');
        errsumEl.setAttribute('aria-relevant', 'additions');
        errsumEl.tabIndex = -1;
        errsumEl.setAttribute('data-wiz-errsum', '');
      }
      if (!errsumEl.parentNode) {
        errsumAnchor.parentNode.insertBefore(
          errsumEl, errsumAnchor.nextSibling
        );
      }
      errsumKey = '';
      errsumLive = true;
      paintErrsum(fields);
      errsumEl.focus();
    }

    // Called on every draw: a fixed field drops out of the summary at once.
    function refreshErrsum() {
      if (!errsumLive || !errsumEl || !errsumEl.parentNode) {
        return;
      }
      var fields = stepErrors(state.step);
      if (fields.length) {
        paintErrsum(fields);
      } else {
        hideErrsum();
      }
    }

    /* ---------- notices and dependent changes ---------- */

    function renderNotices() {
      noticesEl.textContent = '';
      state.notices.forEach(function (notice, index) {
        var box = el('div', 'notification color-warning block lt-wiz-notice');
        box.setAttribute('role', 'status');
        var text = tMessage(notice);
        var end = text.indexOf('. ');
        var body = el('div');
        if (end === -1) {
          body.appendChild(document.createTextNode(text));
        } else {
          body.appendChild(el('strong', null, text.slice(0, end + 1)));
          body.appendChild(document.createTextNode(text.slice(end + 1)));
        }
        box.appendChild(body);
        if (notice.undo) {
          var undo = el('button', 'button is-compact', t('Undo'));
          undo.type = 'button';
          undo.setAttribute('data-wiz-undo', String(index));
          box.appendChild(undo);
        }
        noticesEl.appendChild(box);
      });
    }

    // Applies `[field, value]` pairs as one change with one undo.
    // `revertible` keeps the earlier values for the link of step 2.
    function applyDependent(changes, revertible) {
      var before = copy(state.values);
      var current = before;
      var notices = [];
      changes.forEach(function (change) {
        var result = Rules.dependentChange(
          current, change[0], change[1],
          {validCombinations: config.validCombinations}
        );
        Object.keys(result.values).forEach(function (key) {
          if (key === 'reqMap') {
            state.reqMap = result.values.reqMap || null;
          } else if (result.values[key] !== current[key]) {
            writeValue(key, result.values[key]);
          }
        });
        current = copy(result.values);
        state.touched[change[0]] = true;
        notices = notices.concat(result.notices);
      });
      if (changes.length > 1) {
        // A mode that comes with the format needs no "choose again".
        notices = notices.filter(function (notice) {
          return notice.msgid.indexOf('Elimination mode reset.') !== 0;
        });
        notices.forEach(function (notice) {
          if (notice.undo) {
            notice.undo.game_format = before.game_format || null;
            notice.undo.elimination_mode = before.elimination_mode || null;
          }
        });
      }
      state.notices = notices.slice(0, 2);
      state.notices.forEach(function (notice) {
        notice.steps = NOTICE_STEPS;
      });
      renderNotices();
      render();
      if (revertible) {
        var changed = Rules.changedValues(before, state.values);
        if (Object.keys(changed).length) {
          state.formatUndo = changed;
          paintFormatUndo();
        }
      }
      if (state.notices.length) {
        announce(tMessage(state.notices[0]));
      }
    }

    function buildFormatUndo() {
      var heading = headingOf(1);
      if (!heading) {
        return;
      }
      var head = heading.parentNode.tagName === 'LEGEND'
        ? heading.parentNode : heading;
      formatUndoBtn = button('lt-wiz-linkbtn lt-wiz-revert');
      formatUndoBtn.setAttribute('data-wiz-revert', '');
      setLabel(formatUndoBtn, 'undo', t('Undo format change'));
      head.parentNode.insertBefore(formatUndoBtn, head.nextSibling);
    }

    function paintFormatUndo() {
      if (formatUndoBtn) {
        setShown(formatUndoBtn, !!state.formatUndo);
      }
    }

    function revertFormatChange() {
      var values = state.formatUndo || {};
      state.formatUndo = null;
      Object.keys(values).forEach(function (key) {
        if (key === 'reqMap') {
          state.reqMap = values.reqMap || null;
        } else {
          writeValue(key, values[key]);
        }
      });
      state.notices = [];
      renderNotices();
      render();
      focusHeading();
      announce(t('Change undone.'));
    }

    function undoNotice(index) {
      var notice = state.notices[index];
      if (!notice || !notice.undo) {
        return;
      }
      Object.keys(notice.undo).forEach(function (key) {
        if (key === 'reqMap') {
          state.reqMap = notice.undo.reqMap || null;
        } else {
          writeValue(key, notice.undo[key]);
        }
      });
      state.notices = [];
      renderNotices();
      render();
      announce(t('Change undone.'));
    }

    /* ---------- request mapping box ---------- */

    // Text whose parts between BOLD_ON and BOLD_OFF are set in bold.
    function setRichText(node, text) {
      node.textContent = '';
      var bold = false;
      text.split(/([\u0001\u0002])/).forEach(function (part) {
        if (part === BOLD_ON) {
          bold = true;
        } else if (part === BOLD_OFF) {
          bold = false;
        } else if (part !== '') {
          node.appendChild(
            bold ? el('strong', null, part) : document.createTextNode(part)
          );
        }
      });
    }

    function boldValue(value) {
      return BOLD_ON + value + BOLD_OFF;
    }

    function requestMappingLine(values) {
      var request = config.request;
      var params = {
        team_size: request.teamSize, limit: request.participantLimit
      };
      return values.contestant_type === 'TEAM'
        ? t(
          'Team size %(team_size)s → min. and max. players per team = ' +
          '%(team_size)s · participant limit %(limit)s → max. teams = ' +
          '%(limit)s',
          params
        )
        : t('Participant limit %(limit)s → max. players = %(limit)s', params);
    }

    function paintReqMap(values) {
      if (!reqMapEl) {
        return;
      }
      var showBox = !!config.request && !state.unlinked;
      setShown(reqMapEl, showBox);
      if (!showBox) {
        return;
      }
      var staticEl = qs(reqMapEl, '[data-wiz-reqmap-static]');
      if (staticEl) {
        setShown(staticEl, false);
      }
      var box = qs(reqMapEl, '[data-wiz-reqmap-live]');
      if (!box) {
        box = el('div');
        box.setAttribute('data-wiz-reqmap-live', '');
        reqMapEl.insertBefore(box, reqMapEl.firstChild);
      }
      var key = [state.reqMap, values.contestant_type].join('|');
      if (box.getAttribute('data-wiz-rendered') === key) {
        return;
      }
      box.setAttribute('data-wiz-rendered', key);
      box.textContent = '';
      var request = config.request;
      var team = values.contestant_type === 'TEAM';
      box.appendChild(el(
        'div', 'data-label', t('From the request, not yet mapped')
      ));
      var value = el('div', 'data-value');
      setRichText(value, t(
        'Team size %(team_size)s · participant limit %(limit)s',
        {
          team_size: boldValue(request.teamSize),
          limit: boldValue(request.participantLimit)
        }
      ));
      box.appendChild(value);
      box.appendChild(el(
        'div', 'form-caption',
        t('These values depend on Solo or Teams, so they are not applied ' +
          'automatically.') + ' ' +
        t('Suggestion for %(type)s: %(mapping)s.', {
          type: team ? t('Teams') : t('Solo'),
          mapping: requestMappingLine(values)
        })
      ));
      if (team && request.teamSize === 1) {
        var warning = el('div', 'lt-wiz-fwarn');
        warning.appendChild(el('span', null, t(
          'The request asks for team size 1, so rather Solo. Check your ' +
          'choice in step 2.'
        )));
        box.appendChild(warning);
      }
      function change(text) {
        var line = el('div', 'data-value', text + ' ');
        var button = el('button', 'lt-wiz-linkbtn', t('Change decision'));
        button.type = 'button';
        button.setAttribute('data-wiz-req-change', '');
        line.appendChild(button);
        box.appendChild(line);
      }
      if (state.reqMap === 'applied') {
        change(t('✓ Applied. You can still adjust the fields below.'));
      } else if (state.reqMap === 'declined') {
        change(t('Not applied. You set the limits yourself.'));
      } else {
        var buttons = el('div', 'button-row');
        [
          ['data-wiz-req-apply', t('Apply'), true],
          ['data-wiz-req-decline', t("Don't apply"), false]
        ].forEach(function (action) {
          var button = el(
            'button', 'button is-compact' + (action[2] ? ' color-primary' : ''),
            action[1]
          );
          button.type = 'button';
          button.setAttribute(action[0], '');
          buttons.appendChild(button);
        });
        box.appendChild(buttons);
      }
    }

    function setRequestDecision(values) {
      Object.keys(values).forEach(function (key) {
        if (key === 'reqMap') {
          state.reqMap = values.reqMap;
        } else if (
          SOLO_COUNTS.concat(TEAM_COUNTS).indexOf(key) !== -1
        ) {
          writeValue(key, values[key]);
        }
      });
      render();
    }

    /* ---------- counters, capacity, group unit, preview ---------- */

    function intOf(raw) {
      return /^\s*\d+\s*$/.test(String(raw)) ? parseInt(raw, 10) : null;
    }

    var numberFormat = null;

    function formatNumber(value) {
      if (numberFormat === null) {
        try {
          numberFormat = new Intl.NumberFormat(config.locale || undefined);
        } catch (e) {
          numberFormat = {format: String};
        }
      }
      return numberFormat.format(value);
    }

    function paintCounters(values) {
      qsa(form, '[data-wiz-count-for]').forEach(function (node) {
        var field = node.getAttribute('data-wiz-count-for');
        var max = limits[COUNT_LIMIT_KEYS[field]];
        var length = chars(values[field]);
        node.textContent = formatNumber(length) + ' / ' + formatNumber(max);
        node.classList.toggle('over', length > max);
      });
    }

    function capacityText(scope, values, seats) {
      var used = capacityLine(values).seats;
      var text = used
        ? t('%(n)s / %(seats)s seats', {n: used, seats: seats})
        : t('No fixed limit');
      return scope === 'solo'
        ? text : t('%(capacity)s · incl. substitutes', {capacity: text});
    }

    // The template carries the sentence; without the script the line is hidden.
    function paintRosterSum(values) {
      var node = qs(form, '[data-wiz-roster-sum]');
      if (!node) {
        return;
      }
      var sum = rosterSum(
        values, limits.countMax, Rules.DETAIL_NUMBERS.max_substitutes
      );
      // `{name}` slots: the served page must hold no `%(name)s`.
      node.textContent = sum
        ? node.getAttribute('data-wiz-roster-sum').replace(
          /\{(\w+)\}/g, function (slot, key) { return sum[key]; }
        )
        : '';
      setShown(node, !!sum);
    }

    function paintCapacity(values) {
      var seats = config.capacity;
      if (seats === null || seats === undefined) {
        return;
      }
      qsa(form, '[data-wiz-capacity]').forEach(function (node) {
        var holder = node.closest('[data-wiz-scope]');
        var scope = holder ? holder.getAttribute('data-wiz-scope') : 'solo';
        var contestant = scope === 'solo' ? 'SOLO' : 'TEAM';
        if (values.contestant_type !== contestant) {
          return;
        }
        var text = capacityText(scope, values, seats);
        var over = capacityLine(values).seats > seats;
        node.classList.add('notification');
        node.classList.toggle('color-warning', over);
        node.classList.toggle('color-info', !over);
        if (node.getAttribute('data-wiz-text') !== text) {
          node.setAttribute('data-wiz-text', text);
          setRichText(node, text);
        }
      });
    }

    // The server renders the warning with the registered number.
    function paintOverMaximum(values) {
      qsa(form, '[data-wiz-overmax]').forEach(function (node) {
        var raw = String(values[node.getAttribute('data-wiz-overmax')] || '')
          .trim();
        setShown(node, /^\d+$/.test(raw) &&
          Number(raw) < Number(node.getAttribute('data-wiz-registered')));
      });
    }

    function paintGroupUnit(values) {
      var legend = qs(form, '.lt-wiz-groups > legend');
      var caption = document.getElementById('group_size_max-cap');
      var playoffCaption = document.getElementById('playoff_group_count-cap');
      [legend, caption, playoffCaption].forEach(function (node) {
        if (node && node.getAttribute('data-wiz-default') === null) {
          node.setAttribute('data-wiz-default', node.textContent);
        }
      });
      var unit = values.contestant_type === 'TEAM' ? t('teams')
        : values.contestant_type === 'SOLO' ? t('players') : null;
      if (legend) {
        legend.textContent = unit
          ? t('Groups · size in %(unit)s', {unit: unit})
          : legend.getAttribute('data-wiz-default');
      }
      if (caption) {
        caption.textContent = unit
          ? t('At most this many %(unit)s play at once.', {unit: unit})
          : caption.getAttribute('data-wiz-default');
      }
      if (playoffCaption) {
        playoffCaption.textContent = unit
          ? t('At least 1; each group needs at least 2 %(unit)s.', {unit: unit})
          : playoffCaption.getAttribute('data-wiz-default');
      }
    }

    // A, B, ... Z, AA, AB, ...
    function letters(index) {
      var name = '';
      var n = index + 1;
      while (n > 0) {
        var rest = (n - 1) % 26;
        name = String.fromCharCode(65 + rest) + name;
        n = Math.floor((n - 1) / 26);
      }
      return name;
    }

    function paintPreview(values) {
      if (!previewEl) {
        return;
      }
      var hint = qs(previewEl, '.empty-hint');
      var live = qs(previewEl, '[data-wiz-preview-live]');
      var groupMax = intOf(values.group_size_max);
      var active = values.game_format === 'FREE_FOR_ALL' && groupMax !== null &&
        groupMax >= 2 && !state.result.errors.group_size_max;
      var key = active
        ? [groupMax, values.advancement_count, values.point_table,
          values.contestant_type, values.elimination_mode].join('|')
        : '';
      if (live && live.getAttribute('data-wiz-rendered') === key) {
        return;
      }
      if (live) {
        previewEl.removeChild(live);
      }
      if (hint) {
        setShown(hint, !active);
      }
      if (!active) {
        return;
      }
      live = el('div');
      live.setAttribute('data-wiz-preview-live', '');
      live.setAttribute('data-wiz-rendered', key);
      var team = values.contestant_type === 'TEAM';
      var unit = team ? t('teams') : t('players');
      var advance = intOf(values.advancement_count);
      if (advance === null || state.result.errors.advancement_count) {
        advance = 0;
      }
      var points = String(values.point_table || '').split(',')
        .map(function (item) { return item.trim(); })
        .filter(function (item) { return item !== ''; });
      var double = values.elimination_mode === 'DOUBLE_ELIMINATION';

      var table = el('table', 'index');
      var caption = advance === 0
        ? t('Sample lobby with %(n)s %(unit)s', {n: groupMax, unit: unit})
        : advance === 1
          ? t('Sample lobby with %(n)s %(unit)s, 1 advances',
            {n: groupMax, unit: unit})
          : t('Sample lobby with %(n)s %(unit)s, %(k)s advance',
            {n: groupMax, unit: unit, k: advance});
      table.appendChild(el('caption', null, caption));
      var head = el('tr');
      [
        [t('Place'), null],
        [team ? t('Team') : t('Player'), null],
        [t('Points'), 'number'],
        [t('Result'), null]
      ].forEach(function (column) {
        head.appendChild(el('th', column[1], column[0]));
      });
      table.appendChild(el('thead')).appendChild(head);
      var body = el('tbody');
      var rows = Math.min(groupMax, PREVIEW_MAX_ROWS);
      for (var i = 0; i < rows; i++) {
        var row = el('tr', i < advance ? 'adv' : null);
        row.appendChild(el('td', null, (i + 1) + '.'));
        row.appendChild(el('td', null, team
          ? t('Team %(letter)s', {letter: letters(i)})
          : t('Player %(n)s', {n: i + 1})));
        var place = i < points.length ? points[i] : '0';
        row.appendChild(el(
          'td', 'number', /^-?\d+$/.test(place) ? place : '?'
        ));
        var result = el('td');
        if (i < advance) {
          result.appendChild(el('span', 'tag color-info', '▲ ' + t('advances')));
        } else {
          result.appendChild(el(
            'span', 'dimmed',
            double ? t('eliminated or losers bracket') : t('eliminated')
          ));
        }
        row.appendChild(result);
        body.appendChild(row);
      }
      table.appendChild(body);
      live.appendChild(table);
      previewEl.appendChild(live);
    }

    function sameText(a, b) {
      return String(a === null || a === undefined ? '' : a)
        .replace(/\r\n/g, '\n') === String(b).replace(/\r\n/g, '\n');
    }

    // A field keeps its "from request" tag only while it is unchanged.
    function paintSourceTags(values) {
      var source = config.sourceValues;
      if (!source) {
        return;
      }
      qsa(form, '[data-wiz-src-tag]').forEach(function (tag) {
        var field = tag.getAttribute('data-wiz-src-field');
        var original = source[field];
        setShown(tag, !!original && sameText(values[field], original));
      });
    }

    // Choice cards: selection marker, mode area, reasons and examples.
    function paintChoices(values) {
      qsa(form, '[data-wiz-selected-sr]').forEach(function (node) {
        var input = qs(node.closest('label'), 'input');
        node.hidden = !(input && input.checked);
      });

      var modeEl = qs(form, '[data-wiz-choice="elimination_mode"]');
      if (modeEl) {
        var area = Rules.modeArea(values.game_format, config.validCombinations);
        var cards = area.view === 'cards';
        var grid = qs(modeEl, '.lt-wiz-cards__grid');
        [
          [qs(modeEl, '[data-wiz-hint]'), area.view === 'hint'],
          [qs(modeEl, '[data-wiz-fixed]'), area.view === 'fixed'],
          [grid, cards],
          [qs(modeEl, '[data-wiz-intro]'), cards],
          [qs(modeEl, 'legend .req-mark'), area.view !== 'fixed']
        ].forEach(function (part) {
          if (part[0]) {
            setShown(part[0], part[1]);
          }
        });
        area.modes.forEach(function (choice) {
          var input = qs(grid, 'input[value="' + choice.mode + '"]');
          if (!input) {
            return;
          }
          input.disabled = Rules.isControlDisabled(
            input.name, config.lockedFields, !choice.available
          );
          var card = input.closest('label');
          qsa(card, '[data-wiz-why]').forEach(function (why) {
            setShown(why, cards && !choice.available);
          });
          qsa(card, '[data-wiz-ex]').forEach(function (example) {
            setShown(
              example,
              cards && choice.available &&
                example.getAttribute('data-wiz-ex') === values.game_format
            );
          });
        });
      }

      qsa(form, '[data-wiz-only-mode]').forEach(function (node) {
        setShown(node, node.getAttribute('data-wiz-only-mode') ===
          values.elimination_mode);
      });
      if (matchFactHead) {
        matchFactHead.textContent = formatText(values);
        qs(form, '[data-wiz-1v1-tail]').textContent = t(
          values.elimination_mode === 'ROUND_ROBIN'
            ? 'The table results from wins and losses.'
            : 'The bracket is generated before the start.'
        );
      }
    }

    function firstText(node) {
      for (var i = 0; i < node.childNodes.length; i++) {
        if (node.childNodes[i].nodeType === 3) {
          return node.childNodes[i];
        }
      }
      return null;
    }

    function setLabelText(node, text) {
      var holder = node && firstText(node);
      if (holder && holder.nodeValue.trim() !== text) {
        holder.nodeValue = text;
      }
    }

    function previewSentence(segments) {
      return segments.map(function (segment) {
        return segment.sep + t(segment.msgid, segment.params);
      }).join('');
    }

    // The sentence of the live preview, or the reason it cannot be given.
    function playoffPreviewText(values) {
      var errors = state.result.errors;
      var blocking = PLAYOFF_RR_COUNTS.concat(
        PLAYOFF_HS_COUNTS, ['playoff_elimination_mode']
      ).filter(function (field) {
        return hasOwn(errors, field) &&
          (state.touched[field] || state.shown[PLAYOFF_STEP]);
      });
      if (blocking.length) {
        return {bad: true, text: '▲ ' + tMessage(errors[blocking[0]])};
      }
      var segments = Rules.playoffPreview(validationValues(values));
      if (!segments || Object.keys(errors).some(function (field) {
        return PLAYOFF_RR_COUNTS.concat(PLAYOFF_HS_COUNTS).indexOf(field) !== -1;
      })) {
        return null;
      }
      return {bad: false, text: previewSentence(segments) + '.'};
    }

    function skippedText(values) {
      var parts = [];
      if (values.game_format) {
        parts = parts.concat(Rules.summaryLabel(values.game_format));
        if (values.game_format !== 'HIGHSCORE') {
          parts = parts.concat(Rules.summaryLabel(values.elimination_mode));
        }
      }
      return parts.length
        ? t(
          'Playoffs exist only for 1v1 with "Everyone plays everyone" and ' +
          'for Highscore. This tournament (%(what)s) has one phase and ' +
          'behaves as before.',
          {what: formatText(values)}
        )
        : null;
    }

    function paintPlayoffs(values) {
      var scopes = Rules.applicableScopes(values);
      var kind = Rules.playoffKind(values);

      // The mode select of step 2 always sets the game format.
      var noMode = !values.game_format;
      var hint = qs(form, '[data-wiz-no-mode]');
      if (hint) {
        setShown(hint, noMode);
        setShown(qs(form, '[data-wiz-playoff-note]'), !noMode);
      }

      var skip = qs(form, '[data-wiz-playoff-skip]');
      if (skip) {
        var text = skippedText(values);
        if (text === null) {
          text = skip.getAttribute('data-wiz-default');
        }
        if (skip.textContent !== text) {
          skip.textContent = text;
        }
      }

      setLabelText(
        qs(form, '[data-wiz-choice="playoff_elimination_mode"] legend'),
        t(kind === 'hs' ? 'Pools' : 'Playoff mode')
      );
      qsa(form, '[data-wiz-choice="playoff_elimination_mode"] [data-wiz-ex]')
        .forEach(function (example) {
          setShown(
            example,
            example.getAttribute('data-wiz-ex') === values.game_format
          );
        });

      var caption = qs(
        form, '[data-wiz-field="playoff_qualifier_count"] .form-caption'
      );
      if (caption) {
        var lobbyMin = String(values.group_size_min || '').trim();
        var captionText = t(PLAYOFF_QUALIFIERS_CAPTION, {
          min: /^[0-9]+$/.test(lobbyMin) && Number(lobbyMin) >= 2
            ? lobbyMin
            : '2'
        });
        if (caption.textContent !== captionText) {
          caption.textContent = captionText;
        }
      }

      var box = qs(form, '[data-wiz-playoff-preview-text]');
      if (box) {
        var preview = scopes.playoffOn ? playoffPreviewText(values) : null;
        setShown(box, !!preview);
        if (preview) {
          box.classList.toggle('color-danger', preview.bad);
          box.classList.toggle('color-info', !preview.bad);
          if (box.textContent !== preview.text) {
            box.textContent = preview.text;
          }
        }
      }
    }

    // Stored playoffs disappear on save once the format has no playoff phase.
    function paintPlayoffRemoval(values) {
      var note = qs(document, '[data-wiz-playoff-removal]');
      if (!note) {
        return;
      }
      var stored = (config.storedValues || {}).playoff_enabled;
      setShown(
        note,
        editMode && isOn(stored) && Rules.applicableScopes(values).playoffNone
      );
    }

    function paintCheckinMode(values) {
      var option = qs(form, 'select[name="checkin_mode"] option[value="CAPTAIN"]');
      if (option) {
        option.disabled = Rules.isControlDisabled(
          'checkin_mode', config.lockedFields,
          values.contestant_type === 'SOLO'
        );
        option.hidden = option.disabled;
      }
    }

    function renderAux(values) {
      paintChoices(values);
      paintCheckinMode(values);
      paintSourceTags(values);
      paintCounters(values);
      paintCapacity(values);
      paintRosterSum(values);
      paintOverMaximum(values);
      paintGroupUnit(values);
      paintPreview(values);
      paintPlayoffs(values);
      paintPlayoffRemoval(values);
      paintReqMap(values);
      paintModeSelects(values);
      paintChoiceSelects(values);
      paintTeamPresets(values);
      paintLimitSwitches(values);
      paintFormatUndo();
      paintSeedingAction(values);
    }

    function paintSeedingAction(values) {
      var msgid = Rules.seedingActionMsgid(
        values.seeding_method, editMode && locked('game_format')
      );
      qsa(form, '[data-wiz-seed-open], [data-wiz-seed-link]').forEach(
        function (control) {
          setLabel(control, 'users', t(msgid));
        }
      );
    }

    /* ---------- controls the script adds ---------- */

    var contestantSelect = null;
    var modeSelect = null;
    var modeTextEl = null;
    var ffaModeEl = null;
    var ffaModeSelect = null;
    var presetButtons = [];
    var limitSwitches = [];
    var quickButton = null;
    var formatUndoBtn = null;

    function option(value, text) {
      var node = el('option', null, text);
      node.value = value;
      return node;
    }

    function locked(field) {
      return Rules.isControlDisabled(field, lockedFields, false);
    }

    function focusIn(root, selector) {
      var node = qs(root, selector);
      if (node) {
        node.focus();
      }
    }

    function choiceSet(field) {
      return qs(form, '[data-wiz-choice="' + field + '"]');
    }

    function proxySelect(wrap, name, options) {
      var select = el('select', 'form-control');
      var legend = qs(wrap, 'legend');
      legend.id = 'wiz-' + name + '-legend';
      select.id = 'wiz-' + name + '-select';
      select.setAttribute('data-wiz-proxy', name);
      select.setAttribute('aria-labelledby', legend.id);
      options.forEach(function (item) { select.appendChild(item); });
      wrap.insertBefore(select, legend.nextSibling);
      return select;
    }

    function buildModeSelects() {
      var typeSet = choiceSet('contestant_type');
      var formatSet = choiceSet('game_format');
      var modeSet = choiceSet('elimination_mode');
      if (!typeSet || !formatSet || !modeSet) {
        return;
      }
      var row = el('div', 'lt-wiz-row lt-wiz-selects');
      typeSet.parentNode.insertBefore(row, typeSet);
      row.appendChild(typeSet);
      row.appendChild(modeSet);
      contestantSelect = proxySelect(typeSet, 'contestant', [
        option('', t('Please choose')), option('SOLO', t('Solo')),
        option('TEAM', t('Teams'))
      ]);
      modeSelect = proxySelect(modeSet, 'mode', [
        option('', t('Please choose'))
      ].concat(MODE_CHOICES.map(function (choice) {
        return option(choice.key, t(choice.label));
      })));
      var formatErrors = qs(formatSet, '[data-wiz-err-for="game_format"]');
      if (formatErrors) {
        modeSet.appendChild(formatErrors);
      }
      modeTextEl = el('div', 'lt-wiz-modetext');
      modeTextEl.appendChild(el('h3'));
      modeTextEl.appendChild(el('p', 'notification color-info'));
      row.parentNode.insertBefore(modeTextEl, row.nextSibling);
    }

    function buildFfaMode() {
      var heading = headingOf(3);
      if (!heading) {
        return;
      }
      ffaModeEl = el('div', 'form-control-block');
      var label = el('label', 'form-label', t('FFA mode'));
      ffaModeSelect = el('select', 'form-control');
      ffaModeSelect.id = 'wiz-ffa-mode-select';
      ffaModeSelect.setAttribute('data-wiz-proxy', 'ffa-mode');
      label.setAttribute('for', ffaModeSelect.id);
      ffaModeSelect.appendChild(option('', t('Please choose')));
      ['SINGLE_ELIMINATION', 'DOUBLE_ELIMINATION'].forEach(function (mode) {
        ffaModeSelect.appendChild(
          option(mode, t(Rules.summaryLabel(mode)[0].msgid))
        );
      });
      ffaModeEl.appendChild(label);
      ffaModeEl.appendChild(ffaModeSelect);
      var slot = qs(form, '[data-wiz-slot="ffa-mode"]');
      if (slot) {
        slot.appendChild(ffaModeEl);
      }
    }

    function buildTeamPresets() {
      var scope = qs(form, '[data-wiz-scope="team-players"]');
      if (!scope) {
        return;
      }
      var group = el('div', 'lt-wiz-presets');
      group.setAttribute('role', 'group');
      group.setAttribute('aria-label', t('Team size'));
      TEAM_PRESETS.forEach(function (size) {
        var control = button('button', size + 'v' + size);
        control.setAttribute('data-wiz-team-size', String(size));
        group.appendChild(control);
        presetButtons.push(control);
      });
      scope.insertBefore(group, qs(scope, 'legend').nextSibling);
    }

    function buildLimitSwitches() {
      ['max_players', 'max_teams'].forEach(function (field) {
        var wrap = qs(form, '[data-wiz-field="' + field + '"]');
        if (!wrap) {
          return;
        }
        var label = el('label', 'form-check-label lt-wiz-limit');
        var box = el('input');
        box.type = 'checkbox';
        box.setAttribute('data-wiz-limit', field);
        label.appendChild(box);
        label.appendChild(el('span', null, t('Limit participation')));
        wrap.parentNode.insertBefore(label, wrap);
        limitSwitches.push({field: field, box: box, wrap: wrap, stash: ''});
      });
    }

    function buildQuickButton() {
      var box = el('div', 'lt-wiz-quick');
      quickButton = button('button', t('Quick tournament'));
      quickButton.setAttribute('data-wiz-quick', '');
      setLabel(quickButton, 'clock', t('Quick tournament'));
      box.appendChild(quickButton);
      box.appendChild(el('div', 'form-caption', t(
        '8 places · Single elimination · 10 minutes per match'
      )));
      stepEls[1].appendChild(box);
    }

    function buildChoiceSelects() {
      CHOICE_SELECTS.forEach(function (field) {
        var set = choiceSet(field);
        if (!set) {
          return;
        }
        var options = [option('', t('Please choose'))];
        qsa(set, 'input[type="radio"]').forEach(function (radio) {
          options.push(option(radio.value, choiceLabel(field, radio.value)));
        });
        var select = proxySelect(set, field, options);
        set.classList.add('lt-wiz-as-select');
        var note = el('div', 'form-caption');
        set.insertBefore(note, select.nextSibling);
        choiceSelects.push({field: field, set: set, select: select, note: note});
      });
    }

    // The description of the chosen card stays visible below the select.
    function choiceNote(set) {
      var radio = qsa(set, 'input[type="radio"]').filter(function (node) {
        return node.checked;
      })[0];
      if (!radio) {
        return '';
      }
      var card = radio.parentNode;
      var text = qs(card, '.lt-wiz-card__desc') ||
        qs(card, '[data-wiz-ex]:not([hidden])');
      return text ? text.textContent.trim() : '';
    }

    function paintChoiceSelects(values) {
      choiceSelects.forEach(function (item) {
        item.select.value = values[item.field] || '';
        item.select.disabled = Rules.isControlDisabled(
          item.field, lockedFields, false
        );
        item.note.textContent = choiceNote(item.set);
      });
    }

    function buildControls() {
      buildModeSelects();
      buildChoiceSelects();
      buildFfaMode();
      buildTeamPresets();
      buildLimitSwitches();
      buildQuickButton();
      buildFormatUndo();
    }

    function modeChoice(values) {
      return MODE_CHOICES.filter(function (choice) {
        return choice.format === values.game_format &&
          (choice.format !== 'ONE_V_ONE' ||
            choice.mode === values.elimination_mode);
      })[0] || null;
    }

    function isOffered(format, mode) {
      var combinations = config.validCombinations;
      if (!combinations) {
        return true;
      }
      var modes = combinations[format] || [];
      return mode ? modes.indexOf(mode) !== -1 : modes.length > 0;
    }

    function chooseByProxy(select) {
      var name = select.getAttribute('data-wiz-proxy');
      var value = select.value;
      if (CHOICE_SELECTS.indexOf(name) !== -1) {
        markEdited(name);
        writeValue(name, value);
        state.touched[name] = true;
        render();
        return;
      }
      if (value === '') {
        render();
        return;
      }
      if (name === 'contestant') {
        markEdited('contestant_type');
        writeValue('contestant_type', value);
        applyDependent([['contestant_type', value]], true);
      } else if (name === 'ffa-mode') {
        markEdited('elimination_mode');
        writeValue('elimination_mode', value);
        applyDependent([['elimination_mode', value]]);
      } else {
        var choice = MODE_CHOICES.filter(function (item) {
          return item.key === value;
        })[0];
        var mode = choice.mode || (
          state.values.elimination_mode === 'DOUBLE_ELIMINATION'
            ? 'DOUBLE_ELIMINATION' : 'SINGLE_ELIMINATION'
        );
        markEdited('game_format');
        markEdited('elimination_mode');
        writeValue('game_format', choice.format);
        writeValue('elimination_mode', mode);
        applyDependent([
          ['game_format', choice.format], ['elimination_mode', mode]
        ], true);
      }
    }

    function paintModeSelects(values) {
      var choice = modeChoice(values);
      if (contestantSelect) {
        contestantSelect.value = values.contestant_type || '';
        contestantSelect.disabled = Rules.isControlDisabled(
          'contestant_type', lockedFields, false
        );
      }
      if (modeSelect) {
        modeSelect.value = choice ? choice.key : '';
        modeSelect.disabled = Rules.isControlDisabled(
          'game_format', lockedFields, locked('elimination_mode')
        );
        MODE_CHOICES.forEach(function (item) {
          var node = qs(modeSelect, 'option[value="' + item.key + '"]');
          node.disabled = Rules.isControlDisabled(
            'game_format', lockedFields, !isOffered(item.format, item.mode)
          ) && item !== choice;
        });
      }
      if (modeTextEl) {
        setShown(modeTextEl, !!choice);
        if (choice) {
          var title = choice.format !== 'ONE_V_ONE' ? t(choice.label)
            : values.contestant_type === 'TEAM'
              ? t('Team against team') : t('1 against 1');
          modeTextEl.firstChild.textContent = title;
          modeTextEl.lastChild.textContent = t(choice.text);
        }
      }
      if (ffaModeEl) {
        setShown(ffaModeEl, values.game_format === 'FREE_FOR_ALL');
        ffaModeSelect.value = values.elimination_mode || '';
        ffaModeSelect.disabled = Rules.isControlDisabled(
          'elimination_mode', lockedFields, false
        );
      }
    }

    function paintTeamPresets(values) {
      var team = Rules.applicableScopes(values).team;
      presetButtons.forEach(function (control) {
        var size = control.getAttribute('data-wiz-team-size');
        control.disabled = Rules.isControlDisabled(
          'max_players_in_team', lockedFields,
          !team || locked('min_players_in_team')
        );
        control.setAttribute('aria-pressed', String(
          String(values.max_players_in_team).trim() === size
        ));
      });
    }

    function setTeamSize(size) {
      ['min_players_in_team', 'max_players_in_team'].forEach(function (field) {
        if (!locked(field)) {
          markEdited(field);
          writeValue(field, size);
        }
      });
      render();
    }

    // A view switch only: off means an empty maximum, which is what counts.
    function paintLimitSwitches(values) {
      var errors = allErrors();
      limitSwitches.forEach(function (item) {
        var on = !isBlank(values[item.field]) || !!state.limits[item.field] ||
          hasOwn(errors, item.field);
        item.box.checked = on;
        item.box.disabled = Rules.isControlDisabled(
          item.field, lockedFields,
          !Rules.applicableScopes(values)[
            item.field === 'max_teams' ? 'team' : 'solo'
          ]
        );
        setShown(item.wrap, on);
      });
    }

    function switchLimit(box) {
      var field = box.getAttribute('data-wiz-limit');
      var item = limitSwitches.filter(function (entry) {
        return entry.field === field;
      })[0];
      if (!item || locked(field)) {
        render();
        return;
      }
      markEdited(field);
      state.limits[field] = box.checked;
      if (box.checked) {
        writeValue(field, item.stash);
      } else {
        item.stash = named(field)[0].value;
        writeValue(field, '');
      }
      render();
    }

    function setQuickTournament() {
      if (Rules.isControlDisabled(
        'elimination_mode', lockedFields, locked('game_format')
      )) {
        announce(t('Format locked'));
        toast(t('Format locked'));
        return;
      }
      var team = readValues().contestant_type === 'TEAM';
      var preset = {
        match_minutes: '10', best_of: '1', best_of_semifinal: '1',
        best_of_final: '1', playoff_enabled: false
      };
      preset[team ? 'max_teams' : 'max_players'] = '8';
      Object.keys(preset).forEach(function (field) {
        if (!locked(field)) {
          markEdited(field);
          writeValue(field, preset[field]);
        }
      });
      state.sim = null;
      markEdited('game_format');
      markEdited('elimination_mode');
      writeValue('game_format', 'ONE_V_ONE');
      writeValue('elimination_mode', 'SINGLE_ELIMINATION');
      applyDependent([
        ['game_format', 'ONE_V_ONE'],
        ['elimination_mode', 'SINGLE_ELIMINATION']
      ]);
      announce(t('Quick tournament set.'));
      toast(t('Quick tournament set.'));
    }

    /* ---------- live summary and run simulation ---------- */

    var summary = null;

    function line(label, value) {
      var node = el('div', 'lt-wiz-line');
      node.appendChild(el('span', null, label));
      node.appendChild(el('b', null, value));
      return node;
    }

    function buildSummary() {
      if (!summaryEl) {
        return;
      }
      summary = {
        head: el('div', 'lt-wiz-summary__head'),
        run: el('div'),
        simLabel: el('span', null, t('Simulation')),
        simValue: el('b'),
        slider: el('input'),
        result: el('div'),
        notes: el('div')
      };
      summary.slider.type = 'range';
      summary.slider.id = 'wiz-simulation';
      summary.slider.min = '2';
      summary.slider.setAttribute('aria-label', t('Simulate participation'));
      var simLine = el('div', 'lt-wiz-line');
      simLine.appendChild(summary.simLabel);
      simLine.appendChild(summary.simValue);
      summary.run.appendChild(el('h3', null, t('Run of play')));
      summary.run.appendChild(simLine);
      summary.run.appendChild(summary.slider);
      summary.run.appendChild(summary.result);
      summaryEl.appendChild(summary.head);
      summaryEl.appendChild(summary.run);
      summaryEl.appendChild(summary.notes);
      summary.slider.addEventListener('input', function () {
        state.sim = Number(summary.slider.value);
        paintSummary(state.values);
      });
      setShown(summaryEl, true);
      qsa(page, '[data-wiz-aside-nojs]').forEach(function (node) {
        setShown(node, false);
      });
    }

    function statusText() {
      if (editMode) {
        return config.tournamentStatusLabel || '';
      }
      return templateMode ? t('Template') : t('Draft');
    }

    function statusClass() {
      var status = !editMode ? (templateMode ? 'template' : 'draft')
        : String(summaryEl && summaryEl.getAttribute('data-wiz-status') || '')
          .toLowerCase();
      return status ? ' is-' + status : '';
    }

    function hasLimit(values) {
      return !!intOf(
        values.contestant_type === 'TEAM'
          ? values.max_teams : values.max_players
      );
    }

    function entrantUnit(values) {
      return values.contestant_type === 'TEAM' ? t('Teams') : t('Players');
    }

    function formatText(values) {
      var parts = Rules.formatParts(values);
      return parts.length ? partsText(parts) : t('Not set');
    }

    // "Sa., 14:00": the weekday and time are enough within a party.
    function shortStart(raw) {
      var parts = Rules.startParts(raw);
      if (!parts) {
        return t('Open');
      }
      var date = new Date(Date.UTC(
        +parts.year, +parts.month - 1, +parts.day
      ));
      var day = parts.day + '.' + parts.month + '.';
      var full = '';
      try {
        day = new Intl.DateTimeFormat(config.locale || undefined, {
          timeZone: 'UTC', weekday: 'short'
        }).format(date);
        if (Rules.isOutsideDays(raw, config.partyDays)) {
          full = ' ' + new Intl.DateTimeFormat(config.locale || undefined, {
            timeZone: 'UTC', day: '2-digit', month: '2-digit',
            year: 'numeric'
          }).format(date);
        }
      } catch (e) {
        // Keep day and month.
      }
      return day + full + ' ' + parts.time;
    }

    function clock(raw, minutes) {
      var parts = Rules.startParts(raw);
      if (!parts) {
        return null;
      }
      var time = parts.time.split(':');
      var total = (+time[0] * 60 + +time[1] + minutes) % 1440;
      return ('0' + Math.floor(total / 60)).slice(-2) + ':' +
        ('0' + total % 60).slice(-2);
    }

    function capacityLine(values) {
      var team = values.contestant_type === 'TEAM';
      var max = intOf(team ? values.max_teams : values.max_players);
      var size = team
        ? (intOf(values.max_players_in_team) || 0) +
          (intOf(values.max_substitutes) || 0)
        : 1;
      return {seats: max && size ? max * size : null};
    }

    function paintHead(values) {
      var head = summary.head;
      head.textContent = '';
      head.appendChild(el('div', 'lt-wiz-summary__kicker', templateMode
        ? t('Template') : t('Tournament overview')));
      head.appendChild(el('h2', null, String(values.name || '').trim() ||
        (templateMode ? t('New template') : t('New tournament'))));
      head.appendChild(
        el('span', 'lt-wiz-status' + statusClass(), statusText())
      );
      head.appendChild(line(t('Format'), formatText(values)));
      head.appendChild(line(t('Seeding'),
        choiceLabel('seeding_method', values.seeding_method) || t('Not set')));
      if (config.coinsEnabled) {
        var cost = intOf(values.coin_cost);
        head.appendChild(line(t('Per person'), cost
          ? coinText(cost) : t('Free of charge')));
      }
      var max = String(values.contestant_type === 'TEAM'
        ? values.max_teams || '' : values.max_players || '').trim();
      head.appendChild(line(entrantUnit(values), max || t('No fixed limit')));
      var seats = capacityLine(values).seats;
      if (config.capacity !== null && config.capacity !== undefined) {
        head.appendChild(line(t('Capacity'), seats
          ? t('%(n)s / %(seats)s seats', {n: seats, seats: config.capacity})
          : t('No fixed limit')));
      }
      if (!templateMode) {
        head.appendChild(line(t('Starts'), shortStart(values.start_time)));
      }
    }

    function paintRun(values) {
      var result = summary.result;
      result.textContent = '';
      var ready = Schedule && values.game_format &&
        (values.game_format === 'HIGHSCORE' || values.elimination_mode);
      var max = intOf(values.contestant_type === 'TEAM'
        ? values.max_teams : values.max_players);
      var least = values.game_format === 'ONE_V_ONE' &&
        values.elimination_mode === 'DOUBLE_ELIMINATION' ? 4 : 2;
      var tooSmall = !!ready && max !== null && max < least;
      setShown(summary.slider.previousSibling, !!ready && !tooSmall);
      setShown(summary.slider, !!ready && !tooSmall);
      if (!ready || tooSmall) {
        result.appendChild(el('p', 'form-caption', tooSmall
          ? t('Double elimination needs at least four contestants.')
          : t('Choose a tournament mode to see the run of play.')));
        return;
      }
      var top = max ? Math.min(max, 1024) : SIMULATION_UNLIMITED;
      var count = Math.max(least, Math.min(
        state.sim === null ? (max || SIMULATION_DEFAULT) : state.sim, top
      ));
      summary.slider.min = String(least);
      summary.slider.max = String(top);
      summary.slider.value = String(count);
      var entrants = count + ' ' + entrantUnit(values);
      summary.simValue.textContent = entrants;
      summary.slider.setAttribute('aria-valuetext', entrants);

      var plan = Schedule.plan(validationValues(values), count);
      var rounds = el('ul', 'lt-wiz-rounds');
      plan.rounds.forEach(function (round) {
        var tile = el('li');
        var full = t(round.label, round.params);
        var short = hasOwn(SHORT_ROUND_LABELS, round.label)
          ? t(SHORT_ROUND_LABELS[round.label], round.params) : full;
        tile.appendChild(el('b', null, String(round.count)));
        var label = tile.appendChild(el('span', null, short));
        if (short !== full) {
          tile.title = full;
          label.setAttribute('aria-hidden', 'true');
          tile.appendChild(el('span', 'lt-wiz-sr', full));
        }
        rounds.appendChild(tile);
      });
      result.appendChild(rounds);
      result.appendChild(line(
        values.game_format === 'HIGHSCORE'
          ? t('Attempts incl. playoffs') : t('Encounters'),
        plan.matches + (plan.extraMatch ? '–' + (plan.matches + 1) : '')
      ));
      var averaged = summaryEl.getAttribute('data-wiz-average');
      result.appendChild(line(
        t('Matches per entrant'),
        plan.avgPerEntrant && averaged
          ? averaged.replace('{min}', plan.minPerEntrant)
            .replace('{max}', plan.maxPerEntrant)
            .replace('{avg}', plan.avgPerEntrant)
          : t('%(min)s to approx. %(max)s',
            {min: plan.minPerEntrant, max: plan.maxPerEntrant})
      ));
      result.appendChild(line(t('Byes'), String(plan.byes)));
      result.appendChild(line(t('Time slots'), String(plan.slots)));
      result.appendChild(line(t('Duration approx.'), t(
        '%(hours)s h %(minutes)s min',
        {hours: Math.floor(plan.minutes / 60), minutes: plan.minutes % 60}
      )));
      if (!templateMode) {
        var end = clock(values.start_time, plan.minutes);
        var latest = clock(
          values.start_time, plan.minutes + plan.extraMinutes
        );
        result.appendChild(line(t('End approx.'), end === null
          ? t('Start open')
          : plan.extraMinutes
            ? t('%(from)s – %(to)s', {from: end, to: latest})
            : end));
      }
      if (plan.overrunMinutes > 0) {
        result.appendChild(el('p', 'notification color-warning', t(
          Schedule.OVERRUN_MSGID, {minutes: plan.overrunMinutes}
        )));
      }
      result.appendChild(el('p', 'form-caption', t(Schedule.ESTIMATE_MSGID, {
        parallel: plan.parallelMatches, changeover: plan.changeoverMinutes
      })));
    }

    function paintSummary(values) {
      if (!summary) {
        return;
      }
      paintHead(values);
      paintRun(values);
      summary.notes.textContent = '';
      var seats = capacityLine(values).seats;
      if (seats && config.capacity !== null && seats > config.capacity) {
        summary.notes.appendChild(el('p', 'notification color-warning',
          t('More players than party seats.')));
      }
      var orgas = named('orga_screen_names')[0];
      if (orgas && isBlank(orgas.value)) {
        summary.notes.appendChild(el('p', 'notification color-warning',
          t('No tournament orga assigned.')));
      }
      paintOpenErrors(values);
    }

    function paintOpenErrors(values) {
      var listed = {};
      Rules.summaryErrors(allErrors(), values, {
        opened: state.seen, stored: state.stored, templateMode: templateMode
      }).forEach(function (entry) {
        var text = entry.msgid
          ? t(entry.msgid)
          : labelOf(entry.field) + ': ' + errsumText(entry.field);
        if (!listed[text]) {
          listed[text] = true;
          summary.notes.appendChild(
            el('p', 'notification color-warning', text)
          );
        }
      });
    }

    /* ---------- review tabs and participant view ---------- */

    // The value of a field as the review shows it; `null` hides the row.
    function fieldValue(field) {
      var control = named(field)[0];
      if (!control || control.type === 'hidden' || control.type === 'radio') {
        return null;
      }
      var scope = control.closest(
        '[data-wiz-scope][hidden], [data-wiz-only-mode][hidden]'
      );
      if (scope) {
        return null;
      }
      var invalid = hasOwn(allErrors(), field);
      if (control.type === 'checkbox') {
        return control.checked ? t('Yes') : null;
      }
      var raw = String(control.value).trim();
      if (raw === '') {
        return invalid ? '' : null;
      }
      if (control.tagName === 'SELECT') {
        return control.selectedOptions[0].textContent;
      }
      return control.type === 'datetime-local'
        ? startNodes(raw) : clipNodes(raw);
    }

    function seedPreview() {
      var values = state.values;
      var method = values.seeding_method;
      var team = values.contestant_type === 'TEAM';
      var total = Math.min(
        parseInt(summary && summary.slider.value, 10) || SIMULATION_DEFAULT,
        SIMULATION_UNLIMITED
      );
      var entries = [];
      for (var i = 0; i < total; i++) {
        entries.push({
          name: t(team ? 'Team %(number)s' : 'Player %(number)s',
            {number: i + 1}),
          points: 1000 + (i * 137) % 700
        });
      }
      var dialog = el('dialog', 'lt-wiz-seeds');
      var title = el('h2', null, t('Seeding list · %(method)s', {
        method: choiceLabel('seeding_method', method) || t('Not set')
      }));
      title.id = 'wiz-seeds-title';
      dialog.setAttribute('aria-labelledby', title.id);
      var head = dialog.appendChild(el('div', 'lt-wiz-seeds__head'));
      head.appendChild(title);
      var closeX = head.appendChild(button('button is-compact'));
      closeX.appendChild(icon('close'));
      closeX.appendChild(el('span', 'lt-wiz-sr', t('Close')));
      dialog.appendChild(el('p', 'notification color-info', t(
        'Example with up to 256 placeholders. The final seeding list is ' +
        'created after registration.'
      )));
      if (method === 'RATING') {
        dialog.appendChild(el('p', 'dimmed', t(
          'Example ratings. Adjust the points and sort again.'
        )));
      }
      var list = dialog.appendChild(el('ol', 'lt-wiz-seeds__list'));

      function shuffle() {
        for (var n = entries.length - 1; n > 0; n--) {
          var j = Math.floor(Math.random() * (n + 1));
          var held = entries[n];
          entries[n] = entries[j];
          entries[j] = held;
        }
      }

      function sortByPoints() {
        entries.sort(function (a, b) { return b.points - a.points; });
      }

      function mover(index, step, name, glyph) {
        var control = button('button is-compact');
        control.appendChild(icon(glyph));
        control.appendChild(el('span', 'lt-wiz-sr', t(
          step < 0 ? 'Move %(name)s up' : 'Move %(name)s down', {name: name}
        )));
        control.addEventListener('click', function () {
          var moved = entries.splice(index, 1)[0];
          entries.splice(index + step, 0, moved);
          paint();
          list.children[index + step].focus();
        });
        return control;
      }

      function paint() {
        list.textContent = '';
        entries.forEach(function (entry, index) {
          var row = list.appendChild(el('li'));
          row.tabIndex = -1;
          row.appendChild(el('small', null, '#' + (index + 1)));
          row.appendChild(el('b', null, entry.name));
          if (method === 'RATING') {
            var input = row.appendChild(el('input', 'form-control'));
            input.type = 'number';
            input.min = '0';
            input.max = '99999';
            input.value = String(entry.points);
            input.setAttribute('aria-label',
              t('Points for %(name)s', {name: entry.name}));
            input.addEventListener('input', function () {
              entry.points = Math.min(99999, Math.max(0, +input.value));
            });
          } else if (method === 'MANUAL') {
            if (index) {
              row.appendChild(mover(index, -1, entry.name, 'arrow-up'));
            }
            if (index < entries.length - 1) {
              row.appendChild(mover(index, 1, entry.name, 'arrow-down'));
            }
          }
        });
      }

      var actions = dialog.appendChild(el('div', 'lt-wiz-seeds__actions'));
      var again = null;
      if (method === 'RANDOM') {
        shuffle();
        again = [t('Reshuffle'), shuffle];
      } else if (method === 'RATING') {
        sortByPoints();
        again = [t('Sort again'), sortByPoints];
      }
      if (again) {
        var redo = actions.appendChild(button('button', again[0]));
        redo.addEventListener('click', function () {
          again[1]();
          paint();
        });
      }
      var close = actions.appendChild(button('button color-primary',
        t('Close')));
      [close, closeX].forEach(function (control) {
        control.addEventListener('click', function () { dialog.close(); });
      });
      dialog.addEventListener('close', function () {
        page.removeChild(dialog);
      });
      paint();
      page.appendChild(dialog);
      dialog.showModal();
    }

    function reviewTabs() {
      var tabs = el('div', 'lt-wiz-tabs');
      [['config', t('Configuration'), 'file'],
        ['public', t('Participant view'), 'eye']]
        .forEach(function (entry) {
          var tab = button('lt-wiz-tabs__btn');
          setLabel(tab, entry[2], entry[1]);
          tab.setAttribute('data-wiz-tab', entry[0]);
          tab.setAttribute(
            'aria-pressed', String(state.reviewTab === entry[0])
          );
          tabs.appendChild(tab);
        });
      return tabs;
    }

    function participantView(values) {
      var box = el('div');
      var toggle = button('lt-wiz-linkbtn', t('Mobile / Desktop'));
      toggle.setAttribute('data-wiz-width', '');
      toggle.setAttribute('aria-pressed', String(state.narrowPreview));
      box.appendChild(toggle);
      var card = el(
        'div', 'lt-wiz-public' + (state.narrowPreview ? ' is-narrow' : '')
      );
      var hero = el('div', 'lt-wiz-public__hero');
      var url = state.image.status === 'done' ? safeUrl(state.image.url)
        : null;
      if (url) {
        var image = el('img');
        image.setAttribute('alt', '');
        image.setAttribute('src', url);
        hero.appendChild(image);
      } else {
        hero.appendChild(icon('cup'));
      }
      var title = el('div', 'lt-wiz-public__title');
      title.appendChild(
        el('span', 'lt-wiz-status' + statusClass(), statusText())
      );
      title.appendChild(el('strong', null, String(values.name || '').trim() ||
        t('New tournament')));
      title.appendChild(el('span', null, formatText(values)));
      hero.appendChild(title);
      card.appendChild(hero);

      var body = el('div', 'lt-wiz-public__body');
      body.appendChild(line(t('Begins'), values.start_time
        ? shortStart(values.start_time) : t('To be announced')));
      var max = String(values.contestant_type === 'TEAM'
        ? values.max_teams || '' : values.max_players || '').trim();
      var taken = summaryEl &&
        summaryEl.getAttribute('data-wiz-registrations');
      body.appendChild(line(
        entrantUnit(values), (taken || '0').split(' / ')[0] + (max ? ' / ' + max : '')
      ));
      if (config.coinsEnabled) {
        var price = intOf(values.coin_cost);
        body.appendChild(line(t('Per person'), price
          ? coinText(price) : t('Free of charge')));
      }
      var window = ['checkin_opens_at', 'checkin_closes_at'].map(
        function (name) {
          return Rules.isOutsideDays(values[name], config.partyDays)
            ? shortStart(values[name]) : clock(values[name], 0) || '';
        });
      body.appendChild(line(t('Check-in'),
        values.checkin_mode === 'OFF' ? t('Off')
          : window[0] || window[1] ? window.join(' – ') : t('Not set')));
      var description = String(values.description || '').trim();
      if (description) {
        body.appendChild(el('p', 'lt-wiz-public__text', description));
      }
      var ruleset = String(values.ruleset || '').trim();
      if (ruleset) {
        var details = el('details');
        details.appendChild(el('summary', null, t('Ruleset')));
        details.appendChild(el('p', 'lt-wiz-public__text', ruleset));
        body.appendChild(details);
      }
      body.appendChild(line(t('Tournament management'),
        String(values.orga_screen_names || '').trim() || t('Open')));
      body.appendChild(line(t('Contact'),
        String(values.discord || values.contact || '').trim() || '–'));
      var join = button('button color-primary', t('Registration closed'));
      join.disabled = Rules.isControlDisabled(
        'registration', lockedFields, true
      );
      body.appendChild(join);
      card.appendChild(body);
      box.appendChild(card);
      return box;
    }

    function openDraftStep() {
      var step = parseInt(form.getAttribute('data-wiz-draft-step'), 10);
      if (!(step >= 1 && step <= STEP_COUNT)) {
        return;
      }
      state.step = step - 1;
      for (var i = 0; i < state.step; i++) {
        state.visited[i] = true;
      }
    }

    /* ---------- events: fields, navigation ---------- */

    function markEdited(field) {
      delete state.server[field];
    }

    form.addEventListener('input', function (event) {
      var name = event.target.name;
      if (!name || event.target.type === 'radio') {
        return;
      }
      markEdited(name);
      render();
    });

    form.addEventListener('change', function (event) {
      var target = event.target;
      var name = target.name;
      if (target.hasAttribute('data-wiz-proxy')) {
        chooseByProxy(target);
        return;
      }
      if (target.hasAttribute('data-wiz-limit')) {
        switchLimit(target);
        return;
      }
      if (!name || target.type === 'file') {
        return;
      }
      markEdited(name);
      if (target.type === 'radio') {
        if (
          name === 'contestant_type' || name === 'game_format' ||
          name === 'elimination_mode'
        ) {
          applyDependent([[name, target.value]], true);
          return;
        }
        state.touched[name] = true;
      }
      if (target.type === 'radio' || target.type === 'checkbox') {
        render();
      } else {
        renderAfterPointer();
      }
    });

    form.addEventListener('focusout', function (event) {
      var name = event.target.name;
      if (!name || event.target.type === 'radio') {
        return;
      }
      if (!state.touched[name]) {
        state.touched[name] = true;
        renderAfterPointer();
      }
    });

    // A blur caused by a press elsewhere must not reflow the page before
    // the release, or press and release hit different elements and no click
    // fires. Paint after the click instead.
    // A touch tap moves focus on its compatibility mousedown, after
    // pointerup, so the mouse events count as a press too. A press that is
    // never released on the page must not hold renders back: keyboard input,
    // a context menu, a lost window focus and a move with no button held
    // all end it.
    var pointer = {down: false, pending: false};
    function flushPointerRender() {
      pointer.down = false;
      if (pointer.pending) {
        pointer.pending = false;
        render();
      }
    }
    ['pointerdown', 'mousedown'].forEach(function (type) {
      document.addEventListener(type, function () {
        pointer.down = true;
      }, true);
    });
    ['pointerup', 'mouseup'].forEach(function (type) {
      document.addEventListener(type, function () {
        setTimeout(flushPointerRender, 0);
      }, true);
    });
    document.addEventListener('pointercancel', flushPointerRender, true);
    // A release the page never saw shows up as a move with no button held.
    document.addEventListener('pointermove', function (event) {
      if (pointer.down && event.buttons === 0) {
        flushPointerRender();
      }
    }, true);
    document.addEventListener('keydown', flushPointerRender, true);
    document.addEventListener('contextmenu', flushPointerRender, true);
    window.addEventListener('blur', flushPointerRender);
    function renderAfterPointer() {
      if (pointer.down) {
        pointer.pending = true;
      } else {
        render();
      }
    }

    page.addEventListener('click', function (event) {
      var target = event.target.closest ? event.target : event.target.parentNode;
      var hit = target.closest(
        '[data-wiz-next], [data-wiz-back], [data-wiz-goto], ' +
        '[data-wiz-focus], [data-wiz-undo], [data-wiz-req-apply], ' +
        '[data-wiz-req-decline], [data-wiz-req-change], ' +
        '[data-wiz-unlink], [data-wiz-tab], [data-wiz-team-size], ' +
        '[data-wiz-quick], [data-wiz-width], [data-wiz-submit-proxy], ' +
        '[data-wiz-draft-proxy], [data-wiz-seed-open], ' +
        '[data-wiz-revert], [data-wiz-cancel], .lt-wiz-actions__cancel, ' +
        '[data-wiz-points]'
      );
      if (!hit || !page.contains(hit)) {
        return;
      }
      if (
        hit.matches('[data-wiz-cancel], .lt-wiz-actions__cancel')
      ) {
        if (hasUnsavedEntries() && !window.confirm(t(
          'Leave editing? Unsaved changes will be lost.'
        ))) {
          event.preventDefault();
        }
      } else if (hit.hasAttribute('data-wiz-revert')) {
        revertFormatChange();
      } else if (hit.hasAttribute('data-wiz-next')) {
        goNext();
      } else if (hit.hasAttribute('data-wiz-back')) {
        goBack();
      } else if (hit.hasAttribute('data-wiz-goto')) {
        event.preventDefault();
        goToStep(
          parseInt(hit.getAttribute('data-wiz-goto'), 10),
          hit.hasAttribute('data-wiz-force')
        );
      } else if (hit.hasAttribute('data-wiz-focus')) {
        event.preventDefault();
        focusField(hit.getAttribute('data-wiz-focus'));
      } else if (hit.hasAttribute('data-wiz-undo')) {
        undoNotice(parseInt(hit.getAttribute('data-wiz-undo'), 10));
      } else if (hit.hasAttribute('data-wiz-req-apply')) {
        setRequestDecision(
          Rules.applyRequestValues(readValues(), config.request)
        );
        announce(t('Applied'));
      } else if (hit.hasAttribute('data-wiz-req-decline')) {
        setRequestDecision(
          Rules.declineRequestValues(readValues(), config.request)
        );
      } else if (hit.hasAttribute('data-wiz-req-change')) {
        state.reqMap = null;
        render();
      } else if (hit.hasAttribute('data-wiz-unlink')) {
        unlinkRequest();
      } else if (hit.hasAttribute('data-wiz-tab')) {
        state.reviewTab = hit.getAttribute('data-wiz-tab');
        renderReview();
        focusIn(reviewEl, '[data-wiz-tab="' + state.reviewTab + '"]');
      } else if (hit.hasAttribute('data-wiz-width')) {
        state.narrowPreview = !state.narrowPreview;
        renderReview();
        focusIn(reviewEl, '[data-wiz-width]');
      } else if (hit.hasAttribute('data-wiz-points')) {
        markEdited('point_table');
        writeValue('point_table', hit.getAttribute('data-wiz-points'));
        state.touched.point_table = true;
        render();
      } else if (hit.hasAttribute('data-wiz-team-size')) {
        setTeamSize(hit.getAttribute('data-wiz-team-size'));
      } else if (hit.hasAttribute('data-wiz-quick')) {
        setQuickTournament();
      } else if (hit.hasAttribute('data-wiz-submit-proxy')) {
        state.headerSubmit = true;
        form.requestSubmit(submitBtn);
        state.headerSubmit = false;
      } else if (hit.hasAttribute('data-wiz-seed-open')) {
        seedPreview();
      } else if (hit.hasAttribute('data-wiz-draft-proxy')) {
        if (draftBtn) {
          form.requestSubmit(draftBtn);
        }
      }
    });

    /* ---------- review ---------- */

    function hasOwn(object, key) {
      return Object.prototype.hasOwnProperty.call(object, key);
    }

    // A translated pattern whose parameters may be strings or nodes.
    function formatNodes(msgid, params) {
      var out = document.createDocumentFragment();
      t(msgid).split(/(%\(\w+\)s)/).forEach(function (part) {
        var match = /^%\((\w+)\)s$/.exec(part);
        if (match && hasOwn(params, match[1])) {
          var value = params[match[1]];
          out.appendChild(
            value && value.nodeType
              ? value
              : document.createTextNode(String(value))
          );
        } else if (part !== '') {
          out.appendChild(document.createTextNode(part));
        }
      });
      return out;
    }

    function clipNodes(text) {
      if (text === '') {
        return '';
      }
      var list = Array.from(text);
      if (list.length <= 140) {
        return text;
      }
      var out = document.createDocumentFragment();
      out.appendChild(document.createTextNode(list.slice(0, 140).join('') +
        ' …'));
      out.appendChild(document.createTextNode(' '));
      out.appendChild(el('span', 'dimmed', '(' + t(
        '%(n)s characters', {n: formatNumber(list.length)}
      ) + ')'));
      return out;
    }

    function limitNode(raw, none) {
      return isBlank(raw)
        ? el('span', 'dimmed', none)
        : document.createTextNode(String(raw).trim());
    }

    function startNodes(raw) {
      var parts = Rules.startParts(raw);
      if (!parts) {
        return String(raw || '').trim();
      }
      var date = parts.day + '.' + parts.month + '.' + parts.year;
      try {
        date = new Intl.DateTimeFormat(config.locale || undefined, {
          timeZone: 'UTC', day: '2-digit', month: '2-digit',
          year: 'numeric'
        }).format(new Date(Date.UTC(
          +parts.year, +parts.month - 1, +parts.day
        )));
      } catch (e) {
        // Keep the plain day.month.year form.
      }
      var out = formatNodes('%(date)s, %(time)s', {
        date: date, time: parts.time
      });
      if (config.timezoneName) {
        var detail = Rules.zoneDetail(raw, config.timezoneName, config.locale);
        var zone = config.timezoneName + (detail ? ', ' + detail : '');
        out.appendChild(document.createTextNode(' '));
        out.appendChild(el('span', 'dimmed', '(' + zone + ')'));
      }
      return out;
    }

    function safeUrl(value) {
      if (
        typeof value !== 'string' || value.charAt(0) !== '/'
        || /[\u0000-\u001f\u007f]/.test(value)
      ) {
        return null;
      }
      var url;
      try {
        url = new URL(value, location.href);
      } catch (e) {
        return null;
      }
      return url.origin === location.origin && url.pathname.charAt(0) === '/'
        ? value
        : null;
    }

    function imageCell(alt) {
      var image = state.image;
      if (image.status === 'done') {
        var cell = el('div', 'lt-wiz-review__image');
        var thumbUrl = safeUrl(image.url);
        if (thumbUrl) {
          var thumb = el('img');
          thumb.setAttribute('alt', '');
          thumb.setAttribute('src', thumbUrl);
          cell.appendChild(thumb);
        }
        var text = el('div');
        text.appendChild(document.createTextNode(image.filename || ''));
        var meta = [];
        if (image.width && image.height) {
          meta.push(image.width + ' × ' + image.height);
        }
        meta.push(alt
          ? t('Description: "%(alt)s"', {alt: alt})
          : t('decorative, no description'));
        text.appendChild(el('div', 'dimmed lt-wiz-review__meta',
          meta.join(' · ')));
        cell.appendChild(text);
        return cell;
      }
      if (image.status === 'uploading') {
        return el('span', 'lt-wiz-fwarn', t(
          'Uploading … %(pct)s · You can continue meanwhile.',
          {pct: (image.pct || 0) + '%'}
        ));
      }
      var url = String(state.values.image_url || '').trim();
      return url === '' ? null : t('URL: %(url)s', {url: url});
    }

    function requestNumber(raw) {
      return ('0000' + raw).slice(-4);
    }

    // The refusal in force: from the last pre-check, else from the server.
    function currentRefusal() {
      if (state.unlinked) {
        return null;
      }
      return (state.check && state.check.refusal) || config.refusal || null;
    }

    function requestOrigin() {
      if (state.unlinked) {
        return null;
      }
      var refusal = currentRefusal();
      if (refusal) {
        return {
          id: refusal.number, user: refusal.proposerName, linked: false,
          request: config.request || refusal.request
        };
      }
      return config.request
        ? {
          id: requestNumber(config.request.number),
          user: config.request.proposerName, linked: true,
          request: config.request
        }
        : null;
    }

    function reviewRows(values) {
      var scopes = Rules.applicableScopes(values);
      var sections = [];
      var errors = allErrors();

      function row(field, label, value) {
        var invalid = !!field && hasOwn(errors, field);
        return {field: field, label: label || labelOf(field), value: value,
          invalid: invalid, error: invalid ? errsumText(field) : ''};
      }

      // Every filled field of a step that the rows above do not show.
      function detailRows(step, rows, handled) {
        var listed = {};
        rows.forEach(function (item) {
          if (item.field) {
            listed[item.field] = true;
          }
        });
        (handled || []).forEach(function (field) { listed[field] = true; });
        Rules.STEP_FIELDS[step].forEach(function (field) {
          if (listed[field] || !isManaged(field)) {
            return;
          }
          var value = fieldValue(field);
          if (value !== null) {
            rows.push(row(field, null, value));
          }
        });
        return rows;
      }

      function rangeRow(label, minField, maxField, noMinimum) {
        var bad = [minField, maxField].filter(function (field) {
          return hasOwn(errors, field);
        });
        return {
          label: label,
          value: formatNodes('%(min)s – %(max)s', {
            min: limitNode(values[minField], noMinimum),
            max: limitNode(values[maxField], t('no limit'))
          }),
          invalid: bad.length > 0,
          error: bad.length ? errsumText(bad[0]) : ''
        };
      }

      function ffaRows() {
        var places = String(values.point_table || '').split(',')
          .map(function (item) { return item.trim(); })
          .filter(function (item) { return item !== ''; });
        var points = null;
        if (places.length) {
          points = el('span', 'ptl');
          places.forEach(function (item, i) {
            var place = el('span');
            place.appendChild(el('b', null, (i + 1) + '.'));
            place.appendChild(document.createTextNode(' ' + item));
            points.appendChild(place);
          });
        }
        var unit = values.contestant_type === 'TEAM'
          ? t('teams') : t('players');
        var minSize = String(values.group_size_min || '').trim();
        var size = formatNodes('%(min)s to %(max)s %(unit)s', {
          min: minSize === '' ? '2' : minSize,
          max: String(values.group_size_max || '').trim() || '?',
          unit: unit
        });
        if (minSize === '') {
          size.appendChild(document.createTextNode(' '));
          size.appendChild(el('span', 'dimmed', '(' +
            t('Minimum not set, technically 2') + ')'));
        }
        var sizeBad = ['group_size_min', 'group_size_max'].filter(
          function (field) { return hasOwn(errors, field); }
        );
        var scoring = [
          row('point_table', t('Points by placement'), points),
          {
            label: t('Lobby size'),
            value: size,
            invalid: sizeBad.length > 0,
            error: sizeBad.length ? errsumText(sizeBad[0]) : ''
          },
          row(
            'advancement_count',
            t('Advancing per lobby'),
            String(values.advancement_count || '').trim()
          )
        ];
        if (scopes.ffaDe) {
          scoring.push(row(
            'points_carry_to_losers', t('Points in the losers bracket'),
            values.points_carry_to_losers
              ? t('Yes, carried over')
              : t('No, the losers bracket counts separately')
          ));
        }
        return scoring;
      }

      function text(field) {
        return String(values[field] || '').trim();
      }

      function waitlistText() {
        var mode = waitlistMode(values);
        if (mode === 'orga') {
          return qs(form, '[data-wiz-waitlist-orga]')
            .getAttribute('data-wiz-waitlist-orga');
        }
        return mode === 'automatic' ? t('automatic') : t('Off');
      }

      function ruleNodes() {
        var box = el('details');
        box.appendChild(el('summary', null, t('Show')));
        box.appendChild(el('p', 'lt-wiz-public__text', text('ruleset')));
        return box;
      }

      // Nothing orders the field by rating: the card states a rule only.
      function seedingValue() {
        var label = choiceLabel('seeding_method', values.seeding_method);
        var note = reviewEl.getAttribute('data-wiz-rating-note');
        if (values.seeding_method !== 'RATING' || !note) {
          return label;
        }
        var box = el('span', null, label);
        box.appendChild(el('span', 'form-caption', note));
        return box;
      }

      var alt = String(values.image_alt_text || '').trim();
      var basics = [
        row('game', null, text('game')),
        row('category', null, named('category')[0].selectedOptions.length
          ? named('category')[0].selectedOptions[0].textContent : ''),
        row(null, t('Tournament image'), imageCell(alt))
      ];
      if (text('ruleset')) {
        basics.push(row('ruleset', null, ruleNodes()));
      }
      sections.push({step: 0, title: t(STEP_TITLES[0]), rows: basics});

      sections.push({step: 1, title: t(STEP_TITLES[1]), rows: detailRows(1, [
        row('game_format', t('Format'), formatText(values)),
        row('seeding_method', null, seedingValue())
      ], ['contestant_type', 'elimination_mode'])});

      var origin = requestOrigin();
      var people = [];
      if (scopes.solo) {
        people.push(rangeRow(
          t('Players'), 'min_players', 'max_players', t('no minimum')));
      } else if (scopes.team) {
        people.push(rangeRow(
          t('Teams'), 'min_teams', 'max_teams', t('no minimum')));
        people.push(rangeRow(
          t('Players per team'), 'min_players_in_team',
          'max_players_in_team', t('no minimum')));
      }
      if (config.coinsEnabled) {
        var coinCost = intOf(values.coin_cost);
        people.push(row(
          'coin_cost', t('Per person'),
          coinCost ? coinText(coinCost) : t('Free of charge')
        ));
      }
      if (origin && values.contestant_type) {
        var decision = config.request
          ? state.reqMap
          : Rules.initialReqMap(values, origin.request);
        people.push(row(
          'req_map', t('Values from the request'),
          decision === 'applied' ? t('applied')
            : decision === 'declined' ? t('not applied') : ''
        ));
      }
      if (people.length) {
        if (scopes.solo || scopes.team) {
          people.push(row(null, t('Waitlist'), waitlistText()));
        }
        sections.push({
          step: 2,
          title: t(STEP_TITLES[2]),
          rows: detailRows(2, people, SOLO_COUNTS.concat(
            TEAM_COUNTS,
            ['coin_cost', 'waitlist_enabled', 'waitlist_auto_promote']
          ))
        });
      }

      var scoringRows = null;
      var rounds = ['best_of', 'best_of_semifinal', 'best_of_final'];
      if (scopes.oneVOne) {
        scoringRows = [row('best_of', t('Best of'), rounds.map(function (name) {
          return text(name) || '–';
        }).join(' / '))];
      } else if (scopes.highscore) {
        scoringRows = [row(
          'score_ordering', null,
          choiceLabel('score_ordering', values.score_ordering)
        )];
      } else if (scopes.ffaFormat) {
        scoringRows = ffaRows();
      }
      if (scoringRows) {
        sections.push({
          step: 3,
          title: t(STEP_TITLES[3]),
          rows: detailRows(3, scoringRows, FFA_FIELDS.concat(
            ['points_carry_to_losers'], PLAYOFF_STEP_FIELDS,
            scopes.oneVOne ? rounds : []
          ))
        });
      }

      if (scopes.playoffEligible) {
        var playoffRows = [];
        if (!values.playoff_enabled) {
          playoffRows.push({
            label: t('Summary'),
            value: t('No playoffs. One phase, as before.'),
            invalid: false,
            error: ''
          });
        } else {
          var bad = PLAYOFF_STEP_FIELDS.filter(
            function (field) { return hasOwn(errors, field); }
          );
          var what = Rules.playoffWhat(validationValues(values));
          var complete = what.length && values.playoff_elimination_mode &&
            values.playoff_release_mode;
          playoffRows.push({
            label: t('Summary'),
            value: complete
              ? t(
                'Playoffs: %(what)s → %(mode)s, release %(release)s.',
                {
                  what: partsText(what),
                  mode: choiceLabel(
                    'playoff_elimination_mode', values.playoff_elimination_mode
                  ),
                  release: t(
                    values.playoff_release_mode === 'AUTOMATIC'
                      ? 'automatic'
                      : 'manual'
                  )
                }
              )
              : '',
            invalid: bad.length > 0,
            error: bad.length ? errsumText(bad[0]) : ''
          });
          var preview = bad.length ? null : playoffPreviewText(values);
          playoffRows.push({
            label: t('Preview'),
            value: preview ? preview.text : '',
            invalid: false,
            error: ''
          });
          if (scopes.ffaPlayoff) {
            playoffRows = playoffRows.concat(ffaRows());
          }
        }
        sections.push({
          step: PLAYOFF_STEP, title: t('Playoffs'), rows: playoffRows
        });
      }

      var scheduleRows = [];
      if (named('start_time').length) {
        scheduleRows.push(
          row('start_time', null, startNodes(values.start_time))
        );
      }
      var windowFields = ['checkin_opens_at', 'checkin_closes_at'];
      if (named('checkin_opens_at').length) {
        var times = windowFields.map(function (name) {
          return text(name) ? shortStart(values[name]) : '';
        });
        var wrong = windowFields.filter(function (name) {
          return hasOwn(errors, name);
        });
        scheduleRows.push({
          label: t('Check-in'),
          value: times[0] || times[1] ? times.join(' – ') : '–',
          invalid: wrong.length > 0,
          error: wrong.length ? errsumText(wrong[0]) : ''
        });
      }
      scheduleRows = detailRows(4, scheduleRows, windowFields);
      if (scheduleRows.length) {
        sections.push({
          step: 4, title: t(STEP_TITLES[4]), rows: scheduleRows
        });
      }
      var orgaRows = [];
      if (named('orga_screen_names').length) {
        orgaRows.push(row(
          'orga_screen_names', t('Orga'),
          text('orga_screen_names') || t('Open')
        ));
      }
      orgaRows.push(row('contact', t('Contact'), text('contact') || '–'));
      sections.push({
        step: 5,
        title: t(STEP_TITLES[5]),
        rows: detailRows(5, orgaRows, ['orga_screen_names', 'contact'])
      });

      if (origin) {
        var originParams = {id: origin.id, user: origin.user || t('Unknown')};
        sections.push({step: null, title: t('Origin'), rows: [{
          label: t('Origin request'),
          value: origin.linked
            ? t('#%(id)s by %(user)s · will be linked after creation',
              originParams)
            : t('#%(id)s by %(user)s · will not be linked', originParams)
        }]});
      }
      return sections;
    }

    function reviewSection(section) {
      var box = el('section', 'lt-wiz-review__sec');
      if (section.step === null) {
        box.appendChild(el('h3', null, section.title));
      } else {
        var head = el('div', 'lt-wiz-review__head');
        head.appendChild(el('h3', null, section.title));
        var edit = el('button', 'lt-wiz-linkbtn');
        setLabel(edit, 'pencil', t('Change'));
        edit.appendChild(el('span', 'lt-wiz-sr', ' ' + section.title));
        edit.type = 'button';
        edit.setAttribute('data-wiz-goto', String(section.step));
        head.appendChild(edit);
        box.appendChild(head);
      }
      var list = el('dl', 'lt-wiz-review__dl');
      section.rows.forEach(function (item) {
        list.appendChild(el('dt', null, item.label));
        var cell = el('dd', item.invalid ? 'is-invalid' : null);
        if (item.value && item.value.nodeType) {
          cell.appendChild(item.value);
        } else if (item.value) {
          cell.textContent = item.value;
        } else {
          cell.appendChild(el('span', 'dimmed', t('Not set')));
        }
        if (item.invalid && item.error) {
          var problem = el('div', 'lt-wiz-review__err');
          problem.appendChild(el('span', null, '⚠'));
          problem.lastChild.setAttribute('aria-hidden', 'true');
          problem.appendChild(el('span', null, item.error));
          cell.appendChild(problem);
        }
        list.appendChild(cell);
      });
      box.appendChild(list);
      return box;
    }

    function plainCheckErrors() {
      var found = [];
      var errors = (state.check && state.check.errors) || {};
      var refused = !!currentRefusal();
      Object.keys(errors).forEach(function (field) {
        if (
          (field === 'from_request_id' && refused) ||
          (field !== '' && field !== 'from_request_id' && isManaged(field))
        ) {
          return;
        }
        errors[field].forEach(function (text) { found.push(text); });
      });
      return found;
    }

    function statusBox(className, role) {
      var box = el('div', 'notification block' + (className ? ' ' + className : ''));
      box.setAttribute('role', role);
      return box;
    }

    // The refusal box; the server draws the same one when it re-renders.
    function refusalBox(refusal) {
      var box = el('div', 'notification color-danger block');
      box.setAttribute('role', 'alert');
      box.setAttribute('tabindex', '-1');
      box.setAttribute('data-wiz-err-for', 'review');
      box.setAttribute('data-wiz-refusal', '');
      box.appendChild(el('strong', null, refusal.lead));
      box.appendChild(document.createTextNode(
        ' ' + (refusal.detail ? refusal.detail + ' ' : '') + refusal.closing
      ));
      var actions = el('div', 'button-row');
      var unlink = el('button', 'button is-compact', t(
        'Create without link to the request'
      ));
      unlink.type = 'button';
      unlink.setAttribute('data-wiz-unlink', '');
      actions.appendChild(unlink);
      var view = el('a', 'button is-compact', t('View request'));
      view.setAttribute('href', safeUrl(refusal.viewUrl) || '#');
      view.setAttribute('target', '_blank');
      view.setAttribute('rel', 'noopener noreferrer');
      actions.appendChild(view);
      box.appendChild(actions);
      return box;
    }

    function renderReview() {
      reviewEl.textContent = '';
      var check = state.check;
      var refusal = currentRefusal();
      if (refusal && !serverRefusalEl) {
        reviewEl.appendChild(refusalBox(refusal));
      }

      var fields = allErrorFields();
      var plain = plainCheckErrors();
      if (fields.length || plain.length) {
        var errBox = el('div', 'notification color-danger block');
        errBox.setAttribute('role', 'alert');
        errBox.appendChild(el(
          'strong', null, attentionMessage(fields.length + plain.length)
        ));
        var list = el('ul');
        fields.forEach(function (field) {
          var item = el('li');
          var link = el(
            'a', null, stepTitle(stepOf(field)) + ' › ' + labelOf(field)
          );
          link.setAttribute('href', '#');
          link.setAttribute('data-wiz-goto', String(stepOf(field)));
          link.setAttribute('data-wiz-force', '');
          item.appendChild(link);
          list.appendChild(item);
        });
        plain.forEach(function (text) {
          list.appendChild(el('li', null, text));
        });
        errBox.appendChild(list);
        reviewEl.appendChild(errBox);
      } else {
        var banner = Rules.reviewBanner(check, !!refusal);
        if (banner === 'pending') {
          var wait = statusBox('', 'status');
          var spin = el('span', 'lt-wiz-spin');
          spin.setAttribute('aria-hidden', 'true');
          wait.appendChild(spin);
          wait.appendChild(document.createTextNode(t(
            'The server is checking your entries …'
          )));
          reviewEl.appendChild(wait);
        } else if (banner === 'offline') {
          var off = statusBox('color-warning', 'status');
          off.appendChild(el('strong', null, t('Pre-check unavailable right now.')));
          var hint;
          if (templateMode) {
            hint = t('The template can then be used for new tournaments.');
          } else if (editMode) {
            hint = t(
              'You can still save: the server checks everything again. ' +
              'Your entries are kept.'
            );
          } else {
            hint = t(
              'You can still create: the server checks everything again. ' +
              'Your entries are kept.'
            );
          }
          off.appendChild(document.createTextNode(' ' + hint));
          reviewEl.appendChild(off);
        }
      }

      reviewEl.appendChild(reviewTabs());
      if (state.reviewTab === 'public') {
        reviewEl.appendChild(participantView(state.values));
      } else {
        reviewRows(state.values).forEach(function (section) {
          reviewEl.appendChild(reviewSection(section));
        });
      }
      if (editMode || templateMode) {
        reviewEl.appendChild(el('div', 'notification color-info', editMode
          ? t('Changes are saved only when you press Save changes.')
          : t('The template can then be used for new tournaments.')));
      }
    }

    /* ---------- server pre-check ---------- */

    function cancelPrecheck() {
      state.checkSeq += 1;
      if (state.checkAbort) {
        state.checkAbort.abort();
        state.checkAbort = null;
      }
    }

    function applyCheck(data) {
      var errors = {};
      var given = (data && data.errors) || {};
      Object.keys(given).forEach(function (field) {
        var list = Array.isArray(given[field]) ? given[field] : [given[field]];
        errors[field] = list.map(String);
      });
      state.server = {};
      Object.keys(errors).forEach(function (field) {
        if (field !== '') {
          state.server[field] = errors[field];
        }
      });
      state.check = {
        status: data && data.ok ? 'ok' : 'errors',
        errors: errors,
        checkedAt: data && data.checked_at,
        refusal: (data && data.refusal) || null
      };
      render();
      renderReview();
    }

    function startPrecheck() {
      cancelPrecheck();
      if (config.refusal && !state.unlinked) {
        state.check = null;
        renderReview();
        return;
      }
      if (allErrorFields().length) {
        state.check = null;
        renderReview();
        return;
      }
      var seq = state.checkSeq;
      var url = config.urls && config.urls.validate;
      if (!url || typeof fetch !== 'function') {
        state.check = {status: 'offline'};
        renderReview();
        return;
      }
      state.check = {status: 'pending'};
      renderReview();
      var controller = typeof AbortController === 'function'
        ? new AbortController()
        : null;
      state.checkAbort = controller;
      var timer = setTimeout(function () {
        if (controller) {
          controller.abort();
        }
      }, PRECHECK_TIMEOUT_MS);
      var body = new FormData(form);
      body.delete(fileInput && fileInput.name ? fileInput.name : 'image');
      var options = {
        method: 'POST',
        body: body,
        credentials: 'same-origin',
        headers: {Accept: 'application/json'}
      };
      if (controller) {
        options.signal = controller.signal;
      }
      fetch(url, options).then(function (response) {
        if (!response.ok) {
          throw new Error('pre-check status ' + response.status);
        }
        return response.json();
      }).then(function (data) {
        clearTimeout(timer);
        if (seq === state.checkSeq) {
          state.checkAbort = null;
          applyCheck(data);
        }
      }).catch(function () {
        clearTimeout(timer);
        if (seq === state.checkSeq) {
          state.checkAbort = null;
          state.check = {status: 'offline'};
          renderReview();
        }
      });
    }

    function unlinkRequest() {
      state.unlinked = true;
      writeValue('from_request_id', '');
      delete state.server.from_request_id;
      state.reqMap = null;
      if (serverRefusalEl && serverRefusalEl.parentNode) {
        serverRefusalEl.parentNode.removeChild(serverRefusalEl);
      }
      serverRefusalEl = null;
      render();
      startPrecheck();
      announce(t('Link to the request removed.'));
      focusHeading();
    }

    /* ---------- image state, submit ---------- */

    document.addEventListener('lt-wizard:image-state', function (event) {
      var detail = event.detail || {};
      state.image = {
        status: detail.status || 'none',
        imageId: detail.imageId || null,
        filename: detail.filename || null,
        url: detail.url || null,
        width: detail.width || null,
        height: detail.height || null,
        pct: detail.pct || null
      };
      // The module owns the file: it never travels with the create POST.
      if (fileInput) {
        fileInput.removeAttribute('name');
      }
      updateNav(state.values);
      if (state.step === REVIEW_STEP) {
        renderReview();
      }
      saveSession();
    });

    form.addEventListener('submit', function (event) {
      var draft = !!draftBtn && event.submitter === draftBtn;
      if (state.submitting || state.image.status === 'uploading') {
        event.preventDefault();
        return;
      }
      if (!draft) {
        // The header button creates from any step, Enter only continues.
        if (
          !state.headerSubmit &&
          !Rules.canSubmitFromStep(config.mode, state.step)
        ) {
          event.preventDefault();
          goNext();
          return;
        }
        var errs = allErrorFields();
        if (errs.length) {
          event.preventDefault();
          var index = stepOf(errs[0]);
          state.shown[index] = true;
          state.visited[index] = true;
          goTo(index);
          var here = stepErrors(index);
          render();
          showErrsum(here);
          announce(attentionMessage(errs.length));
          return;
        }
      }
      if (stepInput) {
        stepInput.value = String(state.step + 1);
      }
      state.submitting = draft ? 'draft' : 'create';
      clearSession();
      updateNav(state.values);
      submitBtn.disabled = Rules.isControlDisabled('', lockedFields, true);
    });

    window.addEventListener('pageshow', function (event) {
      if (!event.persisted || !state.submitting) {
        return;
      }
      if (state.submitting === 'draft') {
        // The draft may be saved by now: only the server knows its version.
        window.location.reload();
        return;
      }
      state.submitting = false;
      submitBtn.disabled = Rules.isControlDisabled('', lockedFields, false);
      updateNav(state.values);
    });

    /* ---------- sessionStorage ---------- */

    function storage() {
      try {
        return window.sessionStorage;
      } catch (e) {
        return null;
      }
    }

    var source = (function () {
      var params = new URLSearchParams(window.location.search);
      var name = SOURCE_PARAMS.filter(function (key) {
        return params.has(key);
      })[0];
      if (!name) {
        return null;
      }
      var version = qs(form, 'input[name="draft_version"]');
      return name + ':' + params.get(name) + ':' +
        (version ? version.value : '');
    }());
    var sessionKey = config.sessionKey && source
      ? config.sessionKey + ':' + source
      : config.sessionKey;

    // Opening a stored draft, template or copy shows what the server holds;
    // only a reload or the back button brings unsaved entries back.
    function isFreshVisit() {
      var entries = window.performance && window.performance.getEntriesByType
        ? window.performance.getEntriesByType('navigation')
        : [];
      return !entries.length || entries[0].type === 'navigate';
    }

    function sessionValues() {
      var values = {};
      qsa(form, 'input[name], select[name], textarea[name]').forEach(
        function (node) {
          var name = node.name;
          if (
            node.type === 'file' || node.type === 'submit' ||
            SESSION_EXCLUDE.indexOf(name) !== -1
          ) {
            return;
          }
          if (node.type === 'radio') {
            if (node.checked) {
              values[name] = node.value;
            } else if (!Object.prototype.hasOwnProperty.call(values, name)) {
              values[name] = null;
            }
          } else if (node.type === 'checkbox') {
            values[name] = node.checked;
          } else {
            values[name] = node.value;
          }
        }
      );
      return values;
    }

    function entrySnapshot() {
      var values = sessionValues();
      var image = named('image_id')[0];
      values.image_id = image ? image.value : '';
      return values;
    }

    function hasUnsavedEntries() {
      return state.unsaved || state.image.status === 'uploading' ||
        !Rules.sameEntries(state.baseline, entrySnapshot());
    }

    function saveSession() {
      var store = storage();
      if (!sessionKey || !store || state.submitting) {
        return;
      }
      var image = state.image;
      var payload = {
        values: sessionValues(),
        steps: STEP_COUNT,
        step: state.step,
        visited: state.visited,
        seen: state.seen,
        reqMap: state.reqMap,
        unlinked: state.unlinked,
        image: image.status === 'done' && image.imageId ? image : null
      };
      try {
        store.setItem(sessionKey, JSON.stringify(payload));
      } catch (e) {
        // Storage full or blocked: the wizard works without it.
      }
    }

    function clearSession() {
      var store = storage();
      if (!sessionKey || !store) {
        return;
      }
      try {
        store.removeItem(sessionKey);
      } catch (e) {
        // Nothing to clean up.
      }
    }

    function loadSession() {
      var store = storage();
      if (!sessionKey || !store || (source && isFreshVisit())) {
        return null;
      }
      try {
        var payload = JSON.parse(store.getItem(sessionKey));
        return payload && typeof payload === 'object' && payload.values
          ? payload
          : null;
      } catch (e) {
        return null;
      }
    }

    function restorePointTable(raw) {
      var wrapper = qs(form, '[data-ffa-editor]');
      var hidden = qs(form, 'input[name="point_table"]');
      if (!wrapper || !hidden || hidden.value === raw) {
        return;
      }
      if (raw === '') {
        qsa(wrapper, '.ffa-point-card__remove').forEach(function (button) {
          button.click();
        });
        return;
      }
      // The editor only redraws through its preset buttons.
      var preset = qs(wrapper, '[data-ffa-preset]');
      if (!preset) {
        hidden.value = raw;
        return;
      }
      var original = preset.getAttribute('data-ffa-preset');
      preset.setAttribute('data-ffa-preset', raw);
      preset.click();
      preset.setAttribute('data-ffa-preset', original);
    }

    function restoreSession() {
      var noServerState = (config.firstErrorStep === null ||
        config.firstErrorStep === undefined) &&
        Object.keys(config.serverErrors || {}).length === 0;
      var payload = noServerState ? loadSession() : null;
      if (!payload) {
        return false;
      }
      Object.keys(payload.values).forEach(function (name) {
        if (SESSION_EXCLUDE.indexOf(name) !== -1) {
          return;
        }
        if (name === 'point_table') {
          restorePointTable(String(payload.values[name] || ''));
        } else {
          writeValue(name, payload.values[name]);
        }
      });
      // A session from before the Playoffs step counts its steps otherwise.
      var sameSteps = payload.steps === STEP_COUNT;
      var step = parseInt(payload.step, 10);
      state.step = sameSteps && step >= 0 && step < STEP_COUNT ? step : 0;
      state.visited = sameSteps && payload.visited &&
        typeof payload.visited === 'object'
        ? payload.visited
        : {};
      state.seen = sameSteps && payload.seen &&
        typeof payload.seen === 'object'
        ? payload.seen
        : {};
      state.reqMap = payload.reqMap || null;
      state.unlinked = !!payload.unlinked;
      if (payload.image && payload.image.imageId && !config.stagedImage) {
        state.image = payload.image;
        writeValue('image_id', payload.image.imageId);
        pending.restoreImage = payload.image;
      }
      announce(t('Entries restored from this session.'));
      return true;
    }


    function startEnhanced() {
      layout.classList.add('lt-wiz', 'is-enhanced');
      form.classList.add('is-enhanced');
      form.noValidate = true;
      qsa(page, '[data-wiz-js-only]').forEach(function (node) {
        setShown(node, true);
      });
      qsa(page, '[data-wiz-server-banner]').forEach(function (node) {
        setShown(node, true);
      });
      qsa(page, '[data-wiz-nojs-intro]').forEach(function (node) {
        if (node.parentNode) {
          node.parentNode.removeChild(node);
        }
      });
      stepEls.forEach(function (stepEl, i) {
        var heading = headingOf(i);
        if (heading) {
          heading.textContent = stepTitle(i);
        }
      });
      buildStepper();
      buildNav();
      buildControls();
      buildSummary();

      var values = readValues();
      var first = config.firstErrorStep;
      Object.keys(config.serverErrors || {}).forEach(function (field) {
        var list = config.serverErrors[field];
        state.server[field] = Array.isArray(list) ? list.map(String) : [];
      });
      state.reqMap = config.request
        ? Rules.initialReqMap(values, config.request)
        : null;
      var failed = typeof first === 'number' && first >= 0 && first < STEP_COUNT;
      if (failed) {
        state.step = first;
      }
      state.stored = editMode || !!source ||
        form.hasAttribute('data-wiz-draft-step');
      // Edit mode starts from stored entries: every step counts as seen.
      if (failed || editMode) {
        for (var i = 0; i < REVIEW_STEP; i++) {
          state.visited[i] = true;
          state.shown[i] = true;
          state.seen[i] = true;
        }
      }
      state.baseline = entrySnapshot();
      // A refused submission comes back with entries nobody has saved.
      state.unsaved = failed || form.hasAttribute('data-wiz-unsaved');
      if (!failed && !editMode && !restoreSession()) {
        openDraftStep();
      }
    }

    startEnhanced();
    render();
    revealStep();
    if (pending.restoreImage) {
      document.dispatchEvent(new CustomEvent(
        'lt-wizard:image-restore', {detail: pending.restoreImage}
      ));
    }
    // After a server refusal: the first invalid field of its step, or the
    // refusal box when only the review holds an error.
    var firstInvalid = state.step < REVIEW_STEP ? stepErrors(state.step)[0] : null;
    if (typeof config.firstErrorStep === 'number' && firstInvalid) {
      focusField(firstInvalid);
    } else if (serverRefusalEl && state.step === REVIEW_STEP) {
      serverRefusalEl.focus();
    } else if (errsumEl && errsumEl.parentNode) {
      errsumEl.focus();
    }
    if (state.step === REVIEW_STEP) {
      startPrecheck();
    }
  }

  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', init);
  } else {
    init();
  }
})();
