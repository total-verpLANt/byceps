/*
 * Admin tournament list: filtering, sorting, the detail pane and dialogs.
 *
 * Filtering and sorting only rearrange what the server rendered; the stored
 * order changes by dragging alone (`lan_tournament_sort.js`), which stays
 * off while the list is sorted or filtered.
 *
 * Node: `module.exports` (the pure part). Browser: the page is wired up.
 */
(function (factory) {
  if (typeof module === 'object' && module.exports) {
    module.exports = factory();
  } else {
    factory().init();
  }
})(function () {
  'use strict';

  var SHORT_ROUND_LABELS = {
    'Round %(round)s': 'R%(round)s',
    'Quarterfinals': 'QF',
    'Semifinals': 'Semis',
    'Winners bracket final': 'WB final',
    'Losers bracket': 'Lower',
    'Grand final': 'GF',
    'Third place match': 'P3',
    'Match for places 2 and 3': 'P2/3',
    'Consolation round': 'Cons.'
  };

  /* ---------- pure rules ---------- */

  // A row is {name, status, start, utilisation, position}.
  function matches(row, query) {
    var text = (query.text || '').trim().toLowerCase();
    return (!query.status || row.status === query.status) &&
      (!text || row.name.toLowerCase().indexOf(text) !== -1);
  }

  // Rows without a value come last.
  function compareOptional(a, b, compare) {
    if (a === '' || b === '') {
      return (a === '') - (b === '');
    }
    return compare(a, b);
  }

  function sortRows(rows, order) {
    var compare = {
      start: function (a, b) {
        return compareOptional(a.start, b.start, function (x, y) {
          return x < y ? -1 : x > y ? 1 : 0;
        });
      },
      name: function (a, b) {
        return a.name.localeCompare(b.name, 'de', {numeric: true});
      },
      utilisation: function (a, b) {
        return compareOptional(a.utilisation, b.utilisation, function (x, y) {
          return Number(y) - Number(x);
        });
      }
    }[order];
    return rows.slice().sort(function (a, b) {
      return (compare ? compare(a, b) : 0) || a.position - b.position;
    });
  }

  // The reorder endpoint takes the complete list in its stored order.
  function isDragAllowed(query) {
    return (!query.order || query.order === 'standard') &&
      !(query.text || '').trim() && !query.status && !query.category;
  }

  // The fewest entrants the schedule can plan, and whether the highest
  // selectable number is still below that.
  function sliderRange(Schedule, settings, max) {
    var min = 2;
    while (min <= max && Schedule.plan(settings, min).tooFew) {
      min += 1;
    }
    return min > max ? {min: 2, tooFew: true} : {min: min, tooFew: false};
  }

  function countText(template, shown, total) {
    return template.replace('{shown}', shown).replace('{total}', total);
  }

  function format(text, params) {
    return text.replace(/%\((\w+)\)s/g, function (found, key) {
      return params && key in params ? params[key] : found;
    });
  }

  /* ---------- page ---------- */

  function init() {
    var page = document.querySelector('.lt-admin-list');
    if (!page) {
      return;
    }
    var confirmed = null;
    var sourceRequest = 0;

    function all(root, selector) {
      return Array.prototype.slice.call(root.querySelectorAll(selector));
    }

    function el(tag, className, text) {
      var node = document.createElement(tag);
      if (className) {
        node.className = className;
      }
      if (text !== undefined) {
        node.textContent = text;
      }
      return node;
    }

    /* ----- dialogs ----- */

    function showModal(dialog, opener) {
      dialog.returnFocusTo = opener;
      dialog.showModal();
      var close = dialog.querySelector('.lt-admin-list__close');
      if (close) {
        // A dialog inside `details` is only laid out in the next frame.
        requestAnimationFrame(function () {
          close.focus();
        });
      }
    }

    function openMore(details) {
      var dialog = details.querySelector('dialog');
      details.open = true;
      dialog.removeAttribute('open');
      showModal(dialog, details.querySelector('summary'));
    }

    function onClose(event) {
      var dialog = event.target;
      var details = dialog.parentNode;
      if (details.tagName === 'DETAILS') {
        details.open = false;
      }
      if (dialog.returnFocusTo && !document.querySelector('dialog:modal')) {
        dialog.returnFocusTo.focus();
      }
    }

    // Without JavaScript the dialogs are open boxes inside `details`.
    function enhance(root) {
      all(root, '[data-list-needs-js]').forEach(function (node) {
        node.hidden = false;
      });
      all(root, 'dialog').forEach(function (dialog) {
        dialog.removeAttribute('open');
        dialog.addEventListener('close', onClose);
      });
    }

    /* ----- import and duplicate ----- */

    function box(name) {
      return page.querySelector('[data-list-box="' + name + '"]');
    }

    // Closes the dialog the opener sits in and returns what gets focus back.
    function leaveDialog(opener) {
      var details = opener.closest('details');
      if (!details) {
        return opener;
      }
      details.querySelector('dialog').close();
      return details.querySelector('summary');
    }

    function selectSource(id) {
      var select = box('duplicate').querySelector('[name="copy_from"]');
      var found = select && all(select, 'option').some(function (option) {
        return option.value === id;
      });
      if (found) {
        select.value = id;
      }
      return found;
    }

    function loadSources(form, then) {
      var party = form.querySelector('[name="copy_party"]').value;
      var url = form.getAttribute('action') + '?copy_party=' +
        encodeURIComponent(party);
      var mine = ++sourceRequest;
      fetch(url, {credentials: 'same-origin'})
        .then(function (response) {
          if (!response.ok) {
            throw new Error('HTTP ' + response.status);
          }
          return response.text();
        })
        .then(function (html) {
          var source = new DOMParser().parseFromString(html, 'text/html')
            .querySelector('[data-list-copy-source]');
          if (!source) {
            throw new Error('Unexpected page');
          }
          if (mine !== sourceRequest) {
            return;
          }
          box('duplicate').querySelector('[data-list-copy-source]')
            .replaceWith(document.importNode(source, true));
          if (then) {
            then();
          }
        })
        .catch(function () {
          if (mine === sourceRequest) {
            form.submit();
          }
        });
    }

    function openDuplicate(opener, id) {
      var dialog = box('duplicate');
      showModal(dialog, leaveDialog(opener));
      if (!id || selectSource(id)) {
        return;
      }
      var form = dialog.querySelector('[data-list-copy-parties]');
      if (form) {
        form.querySelector('[name="copy_party"]').value =
          dialog.getAttribute('data-list-party');
        loadSources(form, function () {
          selectSource(id);
        });
      }
    }

    /* ----- participation ----- */

    var participationRequest = 0;
    // What the open dialog was painted from, and how long it counts as fresh.
    var participationHtml = null;
    var participationTimer = null;
    var PARTICIPATION_STALE_MS = 60000;

    // The page's own notifications say what the dialog's action did.
    function copyMessages(target) {
      all(document, '.notification.block-with-icon').forEach(function (note) {
        if (!note.closest('.lt-admin-list')) {
          target.appendChild(note.cloneNode(true));
        }
      });
    }

    function participationBody(html, id) {
      var body = new DOMParser().parseFromString(html, 'text/html')
        .querySelector('[data-list-participation-body]');
      return body && body.getAttribute('data-list-participation-body') === id
        ? body : null;
    }

    function showNewer(dialog, shown) {
      var hint = dialog.querySelector('[data-list-participation-newer]');
      if (hint) {
        hint.hidden = !shown;
      }
    }

    function paintParticipation(dialog, body, html) {
      var slot = dialog.querySelector('[data-list-participation-slot]');
      slot.replaceChildren(document.importNode(body, true));
      participationHtml = html;
      showNewer(dialog, false);
      enhance(slot);
    }

    function copyCheckInCount(dialog) {
      var count = dialog.querySelector('[data-list-check-in-count] b');
      var line = page.querySelector('[data-list-check-in-line] b');
      if (count && line) {
        line.textContent = count.textContent;
      }
    }

    // A post is under way, or the removal of an entry is being asked.
    function participationBusy(dialog) {
      var confirm = dialog.querySelector('[data-list-confirm-dialog]');
      return (confirm && confirm.open) ||
        all(dialog, '[data-list-check-in]').some(function (box) {
          return box.disabled;
        });
    }

    function hasUnsavedInput(dialog) {
      return all(dialog, 'input[type="text"]').some(function (input) {
        return input.value !== input.defaultValue;
      });
    }

    function watchParticipation(dialog) {
      clearTimeout(participationTimer);
      participationTimer = null;
      if (dialog.open) {
        participationTimer = setTimeout(
          refreshParticipation, PARTICIPATION_STALE_MS);
      }
    }

    // Others change the entries too. Typed input is never overwritten.
    function refreshParticipation() {
      var dialog = page.querySelector('[data-list-participation-dialog]');
      var link = page.querySelector('[data-list-participation]');
      if (!dialog || !dialog.open || !link) {
        return;
      }
      watchParticipation(dialog);
      if (document.hidden || participationBusy(dialog)) {
        return;
      }
      var id = link.getAttribute('data-list-participation');
      var mine = participationRequest;
      fetch(link.getAttribute('data-fragment-url'), {credentials: 'same-origin'})
        .then(function (response) {
          return response.ok ? response.text() : null;
        })
        .then(function (html) {
          if (html === null || mine !== participationRequest ||
              !dialog.open || participationBusy(dialog)) {
            return;
          }
          var body = participationBody(html, id);
          if (!body) {
            return;
          }
          if (html === participationHtml) {
            showNewer(dialog, false);
          } else if (hasUnsavedInput(dialog)) {
            showNewer(dialog, true);
          } else {
            var focused = document.activeElement;
            paintParticipation(dialog, body, html);
            copyCheckInCount(dialog);
            var again = focused && focused.id &&
              dialog.querySelector('#' + focused.id);
            if (again) {
              again.focus();
            }
          }
        })
        .catch(function () {
          // The dialog keeps what it shows; the next round tries again.
        });
    }

    function openParticipation(link, withMessages, done) {
      var dialog = page.querySelector('[data-list-participation-dialog]');
      var id = link.getAttribute('data-list-participation');
      var mine = ++participationRequest;
      fetch(link.getAttribute('data-fragment-url'), {credentials: 'same-origin'})
        .then(function (response) {
          if (!response.ok) {
            throw new Error('HTTP ' + response.status);
          }
          return response.text();
        })
        .then(function (html) {
          if (mine !== participationRequest) {
            return;
          }
          var body = participationBody(html, id);
          if (!body) {
            throw new Error('Unexpected fragment');
          }
          var messages = dialog.querySelector(
            '[data-list-participation-messages]');
          paintParticipation(dialog, body, html);
          messages.textContent = '';
          if (withMessages) {
            copyMessages(messages);
          }
          if (!dialog.open) {
            showModal(dialog, link);
          }
          if (done) {
            done();
          }
          watchParticipation(dialog);
        })
        .catch(function () {
          if (mine === participationRequest) {
            window.location.assign(link.href);
          }
        });
    }

    // Post a check box of the dialog and load the dialog again.
    function submitCheckIn(input) {
      var form = input.form;
      var link = page.querySelector('[data-list-participation]');
      var body = new URLSearchParams(new FormData(form));
      var dialog = page.querySelector('[data-list-participation-dialog]');
      all(dialog, '[data-list-check-in]').forEach(function (other) {
        other.disabled = true;
      });
      fetch(form.getAttribute('action'),
        {method: 'POST', body: body, credentials: 'same-origin'})
        .then(function (response) {
          if (!response.ok) {
            throw new Error('HTTP ' + response.status);
          }
          return response.text();
        })
        .then(function (html) {
          // The redirected page holds the message about the change.
          var notes = all(
            new DOMParser().parseFromString(html, 'text/html'),
            '.notification.block-with-icon'
          ).filter(function (note) {
            return !note.closest('.lt-admin-list');
          });
          openParticipation(link, false, function () {
            var messages = dialog.querySelector(
              '[data-list-participation-messages]');
            notes.forEach(function (note) {
              messages.appendChild(document.importNode(note, true));
            });
            copyCheckInCount(dialog);
            var again = dialog.querySelector('#' + input.id);
            if (again) {
              again.focus();
            }
          });
        })
        .catch(function () {
          window.location.assign(link.href);
        });
    }

    // Back from an action of the dialog: open it again, once.
    function reopenParticipation() {
      if (!window.location || !window.location.search) {
        return;
      }
      var query = new URLSearchParams(window.location.search);
      var link = page.querySelector('[data-list-participation]');
      if (!query.has('participation') || !link) {
        return;
      }
      query.delete('participation');
      history.replaceState(
        null, '', window.location.pathname + '?' + query.toString());
      openParticipation(link, true);
    }

    function modified(event) {
      return event.button || event.ctrlKey || event.metaKey ||
        event.shiftKey || event.altKey;
    }

    function openBox(event) {
      var participation = event.target.closest('[data-list-participation]');
      if (participation && !modified(event)) {
        event.preventDefault();
        openParticipation(participation, false);
        return true;
      }
      var opener = event.target.closest('[data-list-open], [data-list-duplicate]');
      if (!opener || modified(event)) {
        return false;
      }
      var name = opener.getAttribute('data-list-open') || 'duplicate';
      if (!box(name)) {
        return false;
      }
      event.preventDefault();
      if (name === 'duplicate') {
        openDuplicate(opener, opener.getAttribute('data-list-duplicate'));
      } else {
        box(name).querySelector('[data-list-import-file]').value = '';
        showModal(box(name), leaveDialog(opener));
      }
      return true;
    }

    page.addEventListener('change', function (event) {
      var target = event.target;
      if (target.hasAttribute('data-list-check-in')) {
        submitCheckIn(target);
      } else if (target.hasAttribute('data-list-import-file')) {
        if (target.value) {
          target.form.submit();
        }
      } else if (target.name === 'copy_party') {
        loadSources(target.form);
      }
    });

    page.addEventListener('click', function (event) {
      if (openBox(event)) {
        return;
      }
      var summary = event.target.closest('.lt-admin-list__more > summary');
      if (summary) {
        event.preventDefault();
        openMore(summary.parentNode);
        return;
      }
      if (event.target.closest('[data-list-participation-reload]')) {
        openParticipation(
          page.querySelector('[data-list-participation]'), false);
        return;
      }
      var close = event.target.closest('[data-list-close]');
      if (close) {
        close.closest('dialog').close();
      }
    });

    page.addEventListener('submit', function (event) {
      var form = event.target;
      var confirm = page.querySelector('[data-list-confirm-dialog]');
      if (form.hasAttribute('data-list-confirm') && confirm) {
        event.preventDefault();
        confirmed = form;
        confirm.querySelector('[data-list-confirm-name]').textContent =
          form.getAttribute('data-list-confirm');
        showModal(confirm, form.querySelector('[type="submit"]'));
        return;
      }
      // A download leaves the page as it is: close the dialog behind it.
      var dialog = form.closest('dialog');
      if (dialog && form.method === 'post' &&
          !form.closest('[data-list-participation-dialog]')) {
        setTimeout(function () {
          dialog.close();
        }, 0);
      }
    });

    page.addEventListener('click', function (event) {
      if (event.target.closest('[data-list-confirm-yes]') && confirmed) {
        confirmed.submit();
      }
    });

    if (document.addEventListener) {
      document.addEventListener('visibilitychange', refreshParticipation);
    }

    var copyOpen = page.querySelector('.lt-admin-list__more[open]');
    var copyBody = page.querySelector('[data-list-copy-body]');
    enhance(page);
    if (copyBody && box('duplicate')) {
      box('duplicate').appendChild(copyBody);
      copyBody.querySelector('h3').hidden = true;
      all(copyBody, '[data-list-copy-show]').forEach(function (button) {
        button.hidden = true;
      });
      page.querySelector('[data-list-copy]').hidden = true;
      if (copyOpen) {
        copyOpen.open = false;
        openDuplicate(copyOpen.querySelector('summary'));
      }
    }

    // A short message goes away by itself.
    all(page, '[data-list-toast]').forEach(function (toast) {
      setTimeout(function () {
        toast.hidden = true;
      }, 3000);
    });

    /* ----- run simulation ----- */

    function paintSimulation(pane) {
      var Schedule = window.LtTournamentSchedule;
      var source = pane.querySelector('[data-list-simulation-config]');
      if (!Schedule || !source) {
        return;
      }
      var config = JSON.parse(source.textContent);
      var slider = pane.querySelector('[data-list-simulation-count]');
      var result = pane.querySelector('[data-list-simulation-result]');
      var range = sliderRange(Schedule, config.settings, Number(slider.max));
      slider.min = range.min;
      var count = Number(slider.value);
      var entrants = count + ' ' + config.unit;
      var settings = config.settings;

      function t(msgid, params) {
        return format(config.strings[msgid] || msgid, params);
      }

      function line(label, value, icon) {
        var node = el('div', 'lt-admin-list__line');
        var name = el('span');
        if (icon) {
          name.appendChild(icon.content.cloneNode(true));
        }
        name.appendChild(document.createTextNode(label));
        node.appendChild(name);
        node.appendChild(el('b', null, value));
        return node;
      }

      function clock(minutes) {
        var time = /T(\d{2}):(\d{2})/.exec(settings.start_time || '');
        if (!time) {
          return null;
        }
        var total = (+time[1] * 60 + +time[2] + minutes) % 1440;
        return ('0' + Math.floor(total / 60)).slice(-2) + ':' +
          ('0' + total % 60).slice(-2);
      }

      pane.querySelector('[data-list-simulation-value]').textContent =
        entrants;
      slider.setAttribute('aria-valuetext', entrants);

      [slider, pane.querySelector('[data-list-simulation-head]')].forEach(
        function (node) {
          node.hidden = range.tooFew;
        });
      if (range.tooFew) {
        result.textContent = '';
        result.appendChild(el(
          'p', 'notification color-warning',
          t('Double elimination needs at least four contestants.')
        ));
        return;
      }

      var plan = Schedule.plan(settings, count);
      var rounds = el('ul', 'lt-admin-list__rounds');
      plan.rounds.forEach(function (round) {
        var tile = el('li');
        var full = t(round.label, round.params);
        var short = SHORT_ROUND_LABELS[round.label]
          ? t(SHORT_ROUND_LABELS[round.label], round.params) : full;
        tile.appendChild(el('b', null, String(round.count)));
        var label = tile.appendChild(el('span', null, short));
        if (short !== full) {
          tile.title = full;
          label.setAttribute('aria-hidden', 'true');
          tile.appendChild(el('span', 'lt-admin-list__sr', full));
        }
        rounds.appendChild(tile);
      });

      var end = clock(plan.minutes);
      var latest = clock(plan.minutes + plan.extraMinutes);
      result.textContent = '';
      result.appendChild(rounds);
      result.appendChild(line(
        t(settings.game_format === 'HIGHSCORE'
          ? 'Attempts incl. playoffs' : 'Encounters'),
        plan.matches + (plan.extraMatch ? '–' + (plan.matches + 1) : '')
      ));
      var averaged = result.getAttribute('data-list-average');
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
      result.appendChild(line(t('Duration'), t(
        'approx. %(hours)s h %(minutes)s min',
        {hours: Math.floor(plan.minutes / 60), minutes: plan.minutes % 60}
      )));
      result.appendChild(line(
        t('End'),
        end === null ? t('Start open')
          : plan.extraMinutes
            ? t('approx. %(from)s to %(to)s', {from: end, to: latest})
            : t('approx. %(time)s', {time: end}),
        pane.querySelector('[data-list-clock]')
      ));
      if (plan.overrunMinutes > 0) {
        result.appendChild(el('p', 'notification color-warning', t(
          Schedule.OVERRUN_MSGID, {minutes: plan.overrunMinutes}
        )));
      }
      result.appendChild(el('p', 'lt-admin-list__note', t(
        Schedule.ESTIMATE_MSGID,
        {parallel: plan.parallelMatches, changeover: plan.changeoverMinutes}
      )));
    }

    /* ----- participants and teams of one tournament ----- */

    var people = page.querySelector('[data-list-people-search]');
    if (people) {
      var peopleFoot = page.querySelector('[data-list-people-foot]');
      var filterPeople = function () {
        var query = {text: people.value};
        var shown = 0;
        var total = 0;
        all(page, '[data-list-person]').forEach(function (row) {
          row.hidden = !matches(
            {name: row.getAttribute('data-list-person')}, query);
          if (!row.hasAttribute('data-list-person-extra')) {
            total += 1;
            shown += row.hidden ? 0 : 1;
          }
        });
        peopleFoot.textContent = countText(
          peopleFoot.getAttribute('data-template'), shown, total);
      };
      people.addEventListener('input', filterPeople);
      // The browser may restore the field on the way back.
      filterPeople();
    }

    /* ----- list ----- */

    var root = page.querySelector('[data-list-root]');
    if (!root) {
      return;
    }
    var pane = root.querySelector('[data-list-pane]');
    var controls = root.querySelector('[data-list-controls]');
    var search = root.querySelector('[data-list-search]');
    var status = root.querySelector('[data-list-status]');
    var sort = root.querySelector('[data-list-sort]');
    var foot = root.querySelector('[data-list-foot]');
    var heading = page.querySelector('.lt-admin-list__head .title small');
    var category = root.getAttribute('data-list-category');
    var groups = all(root, 'tbody[data-tournament-group]').map(function (body) {
      return {
        body: body,
        categoryHidden: body.hidden,
        count: body.querySelector('.lt-admin-list__category small')
      };
    });
    var total = Number(foot.getAttribute('data-total')) ||
      all(root, '[data-tournament-id]').length;
    var appliedOrder = 'standard';
    var request = 0;
    var pendingRow = null;
    var paneError = root.querySelector('[data-list-pane-error]');
    var numbers = all(page, '[data-list-number]');

    function markNumbers(value) {
      numbers.forEach(function (button) {
        button.setAttribute('aria-pressed',
          String(button.getAttribute('data-list-number') === value));
      });
    }

    function isShown(row) {
      return !row.hidden && !row.parentNode.hidden;
    }

    // A pane whose row is filtered away must not offer its actions.
    function setStale(stale) {
      pane.toggleAttribute('inert', stale);
      if (paneError) {
        paneError.hidden = true;
      }
    }

    function dropRequest() {
      request++;
      pendingRow = null;
    }

    function rowData(element) {
      return {
        element: element,
        name: element.getAttribute('data-name'),
        status: element.getAttribute('data-status'),
        start: element.getAttribute('data-start'),
        utilisation: element.getAttribute('data-utilisation'),
        position: Number(element.getAttribute('data-position'))
      };
    }

    function rows() {
      return all(root, 'tbody [data-tournament-id]');
    }

    function selectedRow() {
      return root.querySelector('.lt-admin-list__row--selected');
    }

    function mark(row) {
      rows().forEach(function (other) {
        var current = other === row;
        var link = other.querySelector('[data-list-select]');
        other.classList.toggle('lt-admin-list__row--selected', current);
        if (current) {
          link.setAttribute('aria-current', 'true');
        } else {
          link.removeAttribute('aria-current');
        }
      });
    }

    // Loads the pane of a row; `fail` runs if only the server can show it.
    function load(row, fail, done) {
      var link = row.querySelector('[data-list-select]');
      var id = row.getAttribute('data-tournament-id');
      var mine = ++request;
      pendingRow = row;
      fetch(link.getAttribute('data-pane-url'), {credentials: 'same-origin'})
        .then(function (response) {
          if (!response.ok) {
            throw new Error('HTTP ' + response.status);
          }
          return response.text();
        })
        .then(function (html) {
          if (mine !== request) {
            return;
          }
          var detail = new DOMParser().parseFromString(html, 'text/html')
            .querySelector('[data-list-detail]');
          if (!detail || detail.getAttribute('data-list-detail') !== id) {
            throw new Error('Unexpected pane');
          }
          pendingRow = null;
          pane.replaceChildren(document.importNode(detail, true));
          setStale(false);
          pane.hidden = false;
          enhance(pane);
          mark(row);
          if (done) {
            done(link);
          }
        })
        .catch(function () {
          if (mine === request) {
            pendingRow = null;
            fail(link);
          }
        });
    }

    function apply() {
      var query = {
        text: search.value,
        status: status.value,
        order: sort.value,
        category: category
      };
      var shown = 0;

      markNumbers(status.value);

      // While the list is in stored order, a drag may have changed it.
      if (appliedOrder === 'standard') {
        rows().forEach(function (row, index) {
          row.setAttribute('data-position', index);
        });
      }
      appliedOrder = query.order;

      groups.forEach(function (group) {
        var visible = 0;
        var list = all(group.body, '[data-tournament-id]').map(rowData);
        sortRows(list, query.order).forEach(function (row) {
          group.body.appendChild(row.element);
          row.element.hidden = !matches(row, query);
          visible += row.element.hidden ? 0 : 1;
        });
        group.body.hidden = group.categoryHidden || !visible;
        if (group.count) {
          group.count.textContent = visible;
        }
        shown += group.categoryHidden ? 0 : visible;
      });

      root.toggleAttribute('data-sort-locked', !isDragAllowed(query));
      foot.textContent = countText(
        foot.getAttribute('data-template'), shown, total
      );
      if (heading) {
        heading.textContent = shown;
      }

      var current = selectedRow();
      var visibleRows = rows().filter(isShown);
      if (pendingRow && !isShown(pendingRow)) {
        dropRequest();
      }
      if (!visibleRows.length) {
        dropRequest();
        pane.hidden = true;
      } else if (current && visibleRows.indexOf(current) !== -1) {
        setStale(false);
        pane.hidden = false;
        return;
      }
      setStale(true);
      if (visibleRows.length && !pendingRow) {
        load(visibleRows[0], function (link) {
          pane.hidden = true;
          if (paneError) {
            paneError.querySelector('a').href = link.href;
            paneError.hidden = false;
          }
        }, function (link) {
          history.replaceState(null, '', link.href);
        });
      }
    }

    root.addEventListener('click', function (event) {
      var row = event.target.closest('.lt-admin-list__row');
      if (!row || event.target.closest('.drag-handle')) {
        return;
      }
      var link = row.querySelector('[data-list-select]');
      if (!event.target.closest('a')) {
        link.click();
        return;
      }
      if (event.button || event.ctrlKey || event.metaKey || event.shiftKey ||
          event.altKey) {
        return;
      }
      event.preventDefault();
      load(row, function () {
        window.location.assign(link.href);
      }, function () {
        if (link.href !== window.location.href) {
          history.pushState(null, '', link.href);
        }
        if (window.matchMedia('(max-width: 940px)').matches) {
          pane.scrollIntoView({
            behavior: window.matchMedia('(prefers-reduced-motion: reduce)')
              .matches ? 'auto' : 'smooth'
          });
        }
      });
    });

    root.addEventListener('click', function (event) {
      var opener = event.target.closest('[data-list-simulate]');
      if (!opener) {
        return;
      }
      var details = opener.closest('details');
      if (details) {
        details.querySelector('dialog').close();
        opener = details.querySelector('summary');
      }
      paintSimulation(pane);
      showModal(pane.querySelector('[data-list-simulation]'), opener);
    });

    root.addEventListener('input', function (event) {
      if (event.target.hasAttribute('data-list-simulation-count')) {
        paintSimulation(pane);
      }
    });

    var initial = selectedRow();
    window.addEventListener('popstate', function () {
      var id = new URLSearchParams(window.location.search).get('selected');
      var row = id ? rows().filter(function (candidate) {
        return candidate.getAttribute('data-tournament-id') === id;
      })[0] : initial;
      if (!row) {
        window.location.reload();
        return;
      }
      load(row, function () {
        window.location.reload();
      });
    });

    controls.hidden = false;
    numbers.forEach(function (button) {
      button.disabled = false;
      button.addEventListener('click', function () {
        var value = button.getAttribute('data-list-number');
        status.value = status.value === value ? '' : value;
        apply();
      });
    });
    search.addEventListener('input', apply);
    status.addEventListener('change', apply);
    sort.addEventListener('change', apply);
    apply();
    // On the way back, the browser restores the fields after this script.
    window.addEventListener('pageshow', apply);
    reopenParticipation();
  }

  return {
    matches: matches,
    sortRows: sortRows,
    isDragAllowed: isDragAllowed,
    countText: countText,
    sliderRange: sliderRange,
    init: init
  };
});
