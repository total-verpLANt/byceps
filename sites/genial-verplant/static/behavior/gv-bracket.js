((start) => {
  // Outlives the content, which the live updates replace.
  const state = {
    followed: '',
    isMaxed: false,
    scroll: new Map(),
    view: '',
    width: 0,
  };
  let controller;
  const run = () => {
    controller?.abort();
    controller = new AbortController();
    start(controller.signal, state);
    state.isStarted = true;
  };
  run();
  document.addEventListener('lt:swap', run);
})((signal, state) => {
  'use strict';

  const all = (selector, root = document) => [...root.querySelectorAll(selector)];

  const create = (tag, className, attributes = {}) => {
    const element = document.createElement(tag);
    element.className = className;
    for (const [name, value] of Object.entries(attributes)) {
      element.setAttribute(name, value);
    }
    return element;
  };
  const DIMS = {
    minMatchWidth: 201,
    connectorGap: 44,
    leftInset: 2,
    rightInset: 0,
    titleHeight: 38,
    titleGap: 10,
    slotHeight: 56,
    padding: 0,
    rowGap: 0,
    labelHeight: 23,
    teamHeight: 32,
    sourceBadgeMinWidth: 0,
    sourceBadgeHeight: 0,
    fontScale: 1,
  };

  const island = document.getElementById('bracket-data');
  const data = island ? JSON.parse(island.textContent) : {};
  const tournament = data.tournament || {};
  const isTeam = tournament.contestant_type === 'TEAM';

  // Read by the renderer on DOMContentLoaded, so this must not wait.
  window.ltBracketSettings = {
    shortRefs: true,
    plainNames: true,
    medals: true,
    namedDoubleRounds: true,
    voidLosers: true,
    neutralUnplayed: true,
    resetSection: true,
    thirdPlaceTitle: true,
    byeText: 'Freilos',
    strings: {
      statusDone: 'Bestätigt',
      statusBye: 'Freilos',
      statusVoid: 'Entfällt',
      statusUnplayed: 'Nicht gespielt',
      statusIfNeeded: 'Falls nötig',
      winnersFinal: 'Gewinnerfinale',
      losersFinal: 'Verliererfinale',
      thirdPlaceMatch: 'Spiel um Platz 3',
      secondPlaceMatch: 'Spiel um Platz 2 und 3',
      bracketReset: 'Bracket Reset',
      losersBracket: 'Verliererrunde',
      playedOnlyIfLbWinner: `Nur bei Sieg ${
        isTeam ? 'des Teams ' : ''
      }aus der Verliererrunde in G1`,
    },
    inlineSources: true,
    entrantBadges: true,
    fixedDims: {
      desktop: DIMS,
      mobile: { ...DIMS, teamHeight: 34, slotHeight: 58 },
    },
  };

  // readiness list, closed by default

  const readiness = document.querySelector('[data-lt-readiness-index]');
  if (readiness) {
    const more = create('details', 'gv-more');
    const summary = create('summary', '');
    summary.textContent = readiness.getAttribute('aria-label');
    readiness.before(more);
    more.append(summary, readiness);
  }

  // bracket: toolbar, follow, trophy, full screen

  const bracket = document.getElementById('bracket-app');
  if (bracket) {
    const tree = create('div', 'gv-tree');
    const tools = create('div', 'gv-tree-tools');
    const views = create('div', 'gv-tree-views');
    const actions = create('div', 'gv-tree-actions');
    const toggle = create('button', '', { type: 'button' });
    toggle.textContent = 'Vollbild';

    const SVG = 'http://www.w3.org/2000/svg';
    const MARGIN = 2;
    // Asked anew for every scroll.
    const scrollBehavior = () => {
      const reduced = window.gvMotion
        ? window.gvMotion.reduced
        : window.matchMedia('(prefers-reduced-motion: reduce)').matches;
      return reduced ? 'auto' : 'smooth';
    };

    const stepButton = (direction, icon, label) => {
      const button = create('button', 'gv-step', {
        type: 'button',
        'aria-label': label,
        title: label,
      });
      const svg = document.createElementNS(SVG, 'svg');
      svg.setAttribute('class', 'gv-i');
      svg.setAttribute('aria-hidden', 'true');
      const use = document.createElementNS(SVG, 'use');
      use.setAttribute('href', `#gv-i-${icon}`);
      svg.append(use);
      button.append(svg);
      button.hidden = true;
      button.addEventListener('click', () => step(direction));
      return button;
    };

    const previous = stepButton(-1, 'back', 'Vorige Runde');
    const next = stepButton(1, 'next', 'Nächste Runde');

    const VIEWS = {
      full: 'Alle Seiten',
      winners: 'Gewinnerrunde',
      losers: 'Verliererrunde',
      top8: 'Top 8',
    };

    const showView = (view) => {
      const select = bracket.querySelector('.view-select');
      if (!select) return;
      select.value = view;
      select.dispatchEvent(new Event('change', { bubbles: true }));
    };

    let kept = state.view;
    const restoreView = () => {
      const select = kept && bracket.querySelector('.view-select');
      if (!select) return;
      const view = kept;
      kept = '';
      if ([...select.options].some((option) => option.value === view)) {
        showView(view);
        // Or the cups and round pickers would be added a second time.
        observer.takeRecords();
      }
    };

    const updateViews = () => {
      const select = bracket.querySelector('.view-select');
      const single = tournament.elimination_mode === 'SINGLE_ELIMINATION';
      views.hidden = !select && !single;
      if (!select) {
        if (single && !views.children.length) {
          const heading = create('h3', '');
          heading.textContent = 'Einfaches K.-o.';
          views.append(heading);
        }
        return;
      }
      if (!views.children.length) {
        for (const option of select.options) {
          const button = create('button', '', { type: 'button' });
          button.textContent = VIEWS[option.value] || option.textContent;
          button.dataset.view = option.value;
          button.addEventListener('click', () => showView(option.value));
          views.append(button);
        }
      }
      for (const button of views.children) {
        button.setAttribute(
          'aria-pressed',
          String(button.dataset.view === select.value)
        );
      }
    };

    const matches = data.matches || [];

    const entrants = () => {
      const names = new Map();
      for (const match of matches) {
        for (const contestant of match.contestants || []) {
          const id = contestant.team_id || contestant.participant_id;
          if (id && contestant.name && contestant.name !== 'TBD') {
            names.set(String(id), contestant.name);
          }
        }
      }
      return names;
    };

    const names = entrants();
    const ownId = bracket.dataset.ownEntrant || '';
    // Only an entrant of the displayed tree can be followed.
    const own = names.has(ownId) ? ownId : '';
    let followed = names.has(state.followed) ? state.followed : '';
    let jump = false;

    const follow = create('button', 'gv-follow', { type: 'button' });
    follow.textContent = 'Mein Team verfolgen';
    follow.hidden = !own;

    const picker = create('select', 'gv-pick', {
      'aria-label': isTeam ? 'Team verfolgen' : 'Teilnehmer verfolgen',
    });
    picker.append(
      new Option(isTeam ? 'Team verfolgen' : 'Niemandem folgen', '')
    );
    [...names]
      .sort((a, b) => a[1].localeCompare(b[1], 'de'))
      .forEach(([id, name]) => picker.append(new Option(name, id)));
    picker.hidden = picker.options.length < 2;

    const mark = () => {
      all('.gv-followed', bracket).forEach((element) =>
        element.classList.remove('gv-followed')
      );
      follow.setAttribute('aria-pressed', String(!!own && followed === own));
      picker.value = followed;
      if (!followed) return;

      const refs = new Set();
      all('.lt-team[data-entrant]', bracket)
        .filter((team) => team.dataset.entrant === followed)
        .forEach((team) => {
          const match = team.closest('.lt-match');
          team.classList.add('gv-followed');
          match.classList.add('gv-followed');
          refs.add(match.dataset.matchRef);
        });
      all('.lt-connector', bracket)
        .filter(
          (line) =>
            refs.has(line.getAttribute('data-from')) &&
            refs.has(line.getAttribute('data-to'))
        )
        .forEach((line) => line.classList.add('gv-followed'));
    };

    const setFollowed = (id) => {
      followed = id;
      state.followed = id;
      mark();
    };

    follow.addEventListener('click', () =>
      setFollowed(followed === own ? '' : own)
    );
    picker.addEventListener('change', () => setFollowed(picker.value));

    if (own && !state.isStarted && window.location.hash === '#verfolgen') {
      setFollowed(own);
      jump = true;
    }

    const showOpenMatch = () => {
      const card =
        bracket.querySelector('.lt-match.gv-followed.match-open') ||
        bracket.querySelector('.lt-match.gv-followed.match-pending');
      card?.scrollIntoView({
        block: 'center',
        inline: 'center',
        behavior: scrollBehavior(),
      });
    };

    const cup = (width, caption) => {
      const box = create('div', 'gv-cup');
      const svg = document.createElementNS(SVG, 'svg');
      for (const [name, value] of Object.entries({
        viewBox: '0 0 90 84',
        width,
        fill: 'none',
        stroke: 'currentColor',
        'stroke-width': 4,
        'stroke-linejoin': 'round',
        'aria-hidden': 'true',
      })) {
        svg.setAttribute(name, value);
      }
      const path = (attributes) => {
        const element = document.createElementNS(SVG, 'path');
        for (const [name, value] of Object.entries(attributes)) {
          element.setAttribute(name, value);
        }
        svg.append(element);
      };
      path({
        d:
          'M22 6H68L65 35Q63 52 45 58Q27 52 25 35Z M23 14H6Q7 38 27 40' +
          'M67 14H84Q83 38 63 40M45 58V73M30 78H60',
      });
      path({
        fill: 'currentColor',
        stroke: 'none',
        d: 'M45 14L49 24L60 25L51 32L54 43L45 37L36 43L39 32L30 25L41 24Z',
      });
      const text = create('small', '');
      text.textContent = caption;
      box.append(svg, text);
      return box;
    };

    // seat tooltip and path of an entrant

    const ROW = '.lt-team[data-entrant]';
    const hoverData = data.hover_data || {};
    let anchor = null;
    let tip = null;
    let touch = false;

    const icon = (name) => {
      const svg = document.createElementNS(SVG, 'svg');
      svg.setAttribute('class', 'gv-i');
      svg.setAttribute('aria-hidden', 'true');
      const use = document.createElementNS(SVG, 'use');
      use.setAttribute('href', `#gv-i-${name}`);
      svg.append(use);
      return svg;
    };

    const text = (tag, content, className = '') => {
      const element = create(tag, className);
      element.textContent = content;
      return element;
    };

    // The matches of an entrant, winners tree first.
    const route = (id) => {
      const map = bracket._ltBracketInstance?.getMatchMap() || {};
      const rank = (match) => 'WLGP'.indexOf(match.shortRef?.[0]);
      return Object.values(map)
        .filter((match) =>
          [match.topResolved, match.bottomResolved].some(
            (side) =>
              side.entrant.type === 'player' && String(side.entrant.id) === id
          )
        )
        .sort(
          (a, b) =>
            rank(a) - rank(b) ||
            a.shortRef.slice(1) - b.shortRef.slice(1)
        );
    };

    const buildTip = (row, steps) => {
      const id = row.dataset.entrant;
      const box = create('aside', isTeam ? '' : 'gv-personal', {
        id: 'gv-seat-tip',
        role: 'tooltip',
      });
      if (steps.length) {
        const path = create('div', 'gv-tip-steps');
        const here = row.closest('.lt-match')?.dataset.matchRef;
        steps.forEach((match, index) => {
          if (index) path.append(icon('next'));
          path.append(
            text('b', match.shortRef, match.ref === here ? 'gv-here' : '')
          );
        });
        box.append(path);
      }
      if (isTeam) {
        const members = (hoverData.team_members || {})[id] || [];
        if (members.length) {
          const list = create('div', 'gv-tip-seats');
          for (const [name, seat] of members) {
            const line = create('div', '');
            line.append(text('span', name), text('b', seat || '–'));
            list.append(line);
          }
          box.append(list);
        }
      } else {
        const solo = text('div', 'Sitzplatz ', 'gv-tip-solo');
        solo.append(text('b', (hoverData.seats || {})[id] || '–'));
        box.append(solo);
      }
      const origin = row.querySelector('[data-origin-title]');
      if (origin) box.append(text('p', origin.dataset.originTitle));
      if (touch && row.closest('a[href]')) {
        box.append(text('p', 'Erneut tippen öffnet die Partie'));
      }
      return box;
    };

    const clamp = (value, max) => Math.max(8, Math.min(value, max - 8));

    const placeTip = () => {
      const rect = anchor.getBoundingClientRect();
      const card = anchor.closest('.lt-match').getBoundingClientRect();
      const { clientWidth, clientHeight } = document.documentElement;
      const { offsetWidth: width, offsetHeight: height } = tip;
      const below = () =>
        card.bottom + height + 16 <= clientHeight
          ? card.bottom + 8
          : card.top - height - 8;
      let x = rect.right + 12;
      let y = rect.top + (rect.height - height) / 2;
      if (!isTeam) {
        x = rect.left + (rect.width - width) / 2;
        y = below();
      } else if (x + width > clientWidth - 8) {
        x = rect.left - width - 12;
        if (x < 8) {
          x = rect.left;
          y = below();
        }
      }
      tip.style.left = `${clamp(x, clientWidth - width)}px`;
      tip.style.top = `${clamp(y, clientHeight - height)}px`;
    };

    const clearTip = () => {
      if (!anchor) return;
      anchor
        .querySelector('[aria-describedby]')
        ?.removeAttribute('aria-describedby');
      anchor = null;
      tip.remove();
      all('.gv-path', bracket).forEach((line) =>
        line.classList.remove('gv-path')
      );
    };

    const showTip = (row) => {
      if (anchor === row) return;
      clearTip();
      anchor = row;
      const steps = route(row.dataset.entrant);
      const refs = new Set(steps.map((match) => match.ref));
      all('.lt-connector', bracket)
        .filter(
          (line) =>
            refs.has(line.getAttribute('data-from')) &&
            refs.has(line.getAttribute('data-to'))
        )
        .forEach((line) => line.classList.add('gv-path'));
      tip = buildTip(row, steps);
      (tree.classList.contains('gv-maxed') ? tree : document.body).append(tip);
      row
        .querySelector('.lt-team-text')
        ?.setAttribute('aria-describedby', tip.id);
      placeTip();
    };

    const rowOf = (event) => {
      const row = event.target.closest?.(ROW);
      return row && bracket.contains(row) ? row : null;
    };

    document.addEventListener('pointerover', (event) => {
      if (event.pointerType === 'touch') return;
      const row = rowOf(event);
      if (row) showTip(row);
      else clearTip();
    }, { signal });
    document.addEventListener('pointerout', (event) => {
      if (event.pointerType === 'touch' || !anchor) return;
      if (!event.relatedTarget || !anchor.contains(event.relatedTarget)) {
        clearTip();
      }
    }, { signal });
    document.addEventListener(
      'pointerdown',
      (event) => {
        touch = event.pointerType === 'touch';
        if (!rowOf(event)) clearTip();
      },
      { capture: true, signal }
    );
    // The first tap on a name shows the tip, the second one opens the match.
    document.addEventListener(
      'click',
      (event) => {
        const row = rowOf(event);
        if (touch && row && event.detail !== 0 && anchor !== row) {
          event.preventDefault();
          event.stopPropagation();
          showTip(row);
        } else {
          clearTip();
        }
      },
      { capture: true, signal }
    );
    document.addEventListener('focusin', (event) => {
      const row = rowOf(event);
      if (row && !touch && event.target.matches(':focus-visible')) showTip(row);
    }, { signal });
    document.addEventListener('focusout', (event) => {
      if (anchor?.contains(event.target)) clearTip();
    }, { signal });
    document.addEventListener(
      'keydown',
      (event) => {
        touch = false;
        if (event.key === 'Escape' && anchor) {
          // Full screen stays open for the first Escape.
          event.preventDefault();
          event.stopImmediatePropagation();
          clearTip();
        } else if (
          (event.key === 'Enter' || event.key === ' ') &&
          rowOf(event) &&
          event.target.matches('.lt-team-text')
        ) {
          event.preventDefault();
          event.target.closest('a[href]')?.click();
        }
      },
      { capture: true, signal }
    );
    document.addEventListener(
      'scroll',
      () => {
        if (!anchor) return;
        // Focusing a name may scroll it into view.
        if (anchor.contains(document.activeElement)) placeTip();
        else clearTip();
      },
      { capture: true, passive: true, signal }
    );
    window.addEventListener?.('resize', clearTip, { signal });
    document.addEventListener('visibilitychange', clearTip, { signal });
    signal.addEventListener('abort', () => {
      clearTip();
      document.body.classList.remove('gv-locked');
    });

    // Above the last card of a bracket side, if there is room for it.
    const addCup = (section, width, caption) => {
      const canvas = section?.querySelector('.lt-bracket-canvas');
      if (!canvas) return;
      const card = all('.lt-match:not(.lt-p3-inline)', canvas).sort(
        (a, b) => b.offsetLeft - a.offsetLeft
      )[0];
      const title = canvas.querySelector('.lt-round-title');
      if (!card || !title) return;
      const space = card.offsetTop - title.offsetHeight;
      if (space < 80) return;
      const box = cup(space < 120 ? Math.min(width, 44) : width, caption);
      box.style.left = `${card.offsetLeft}px`;
      box.style.width = `${card.offsetWidth}px`;
      canvas.append(box);
      box.style.top = `${Math.max(
        title.offsetHeight,
        card.offsetTop - 22 - box.offsetHeight
      )}px`;
    };

    const decorate = () => {
      addCup(
        bracket.querySelector(
          '.lt-bracket-section[data-bracket-view="winners"], ' +
            '.lt-bracket-section:not([data-bracket-view])'
        ),
        74,
        'Um den Titel'
      );
      addCup(
        bracket.querySelector('.lt-bracket-section[data-bracket-view="losers"]'),
        44,
        'Um den Finaleinzug'
      );
      // Phones pick a round instead of stepping through them.
      all('.lt-bracket-scroll', bracket).forEach((scroller) => {
        const titles = all('.lt-round-title', scroller);
        if (titles.length < 2) return;
        const select = create('select', 'gv-jump', {
          'aria-label': 'Runde wählen',
        });
        select.append(new Option('Runde wählen', ''));
        titles.forEach((title, index) => {
          select.append(
            new Option(title.querySelector('span').textContent, index)
          );
        });
        select.hidden = scroller.scrollWidth - scroller.clientWidth <= 1;
        select.addEventListener('change', () => {
          const title = titles[select.value];
          if (title) {
            scroller.scrollTo({
              left: offsetIn(scroller, title) - MARGIN,
              behavior: scrollBehavior(),
            });
          }
          select.selectedIndex = 0;
        });
        scroller.before(select);
      });

      // The head of a round shows the number of matches only.
      all('.lt-round-title small', bracket).forEach((note) => {
        const count = note.textContent.match(/^\d+/);
        note.hidden = !count;
        if (count) note.textContent = count[0];
      });
    };

    bracket.before(tree);
    actions.append(follow, picker, previous, next, toggle);
    tools.append(views, actions);
    tools.hidden = !matches.length;
    tree.append(tools, bracket);

    const scrollers = () => all('.lt-bracket-scroll', bracket);

    // Phones resize when the address bar moves, so keep the visible round.
    const sideOf = (scroller) =>
      scroller.closest('.lt-bracket-section')?.dataset.bracketView || '';

    const keepScroll = () => {
      state.width = bracket.clientWidth;
      scrollers().forEach((element) =>
        state.scroll.set(sideOf(element), element.scrollLeft)
      );
    };

    const restoreScroll = () => {
      if (bracket.clientWidth !== state.width) return;
      scrollers().forEach((element) => {
        element.scrollLeft = state.scroll.get(sideOf(element)) || 0;
      });
    };

    const visibleHeight = (element) => {
      const box = element.getBoundingClientRect();
      return Math.min(box.bottom, window.innerHeight) - Math.max(box.top, 0);
    };

    // With two brackets the buttons move the one that fills more of the view.
    const current = () =>
      scrollers()
        .filter((element) => element.scrollWidth - element.clientWidth > 1)
        .sort((a, b) => visibleHeight(b) - visibleHeight(a))[0];

    const offsetIn = (scroller, element) =>
      element.getBoundingClientRect().left -
      scroller.getBoundingClientRect().left +
      scroller.scrollLeft;

    const target = (scroller, direction) => {
      const max = scroller.scrollWidth - scroller.clientWidth;
      const stops = all('.lt-round-title', scroller).map((title) =>
        Math.min(max, Math.max(0, offsetIn(scroller, title) - MARGIN))
      );
      stops.push(0);
      stops.sort((a, b) => direction * (a - b));
      return stops.find(
        (stop) => direction * (stop - scroller.scrollLeft) > 4
      );
    };

    const step = (direction) => {
      const scroller = current();
      if (!scroller) return;
      const left = target(scroller, direction);
      if (left === undefined) return;
      scroller.scrollTo({ left, behavior: scrollBehavior() });
    };

    const update = () => {
      const scroller = current();
      const held = document.activeElement;
      for (const [button, direction] of [[previous, -1], [next, 1]]) {
        button.hidden = !scroller;
        button.disabled = !scroller || target(scroller, direction) === undefined;
      }
      if ((held === previous || held === next) && held.disabled) {
        const other = held === previous ? next : previous;
        (other.disabled ? toggle : other).focus({ preventScroll: true });
      }
    };

    const rendered = () => {
      clearTip();
      // A re-render leaves the new view select unbound.
      window.initBracketViewSwitcher?.();
      restoreView();
      updateViews();
      decorate();
      mark();
      restoreScroll();
      update();
      if (jump && bracket.querySelector('.lt-match')) {
        jump = false;
        window.requestAnimationFrame(showOpenMatch);
      }
    };

    // The renderer replaces the scrollers on resize and on a view change.
    const observer = new MutationObserver(rendered);
    observer.observe(bracket, { childList: true });
    // Captured: the renderer replaces the select while it handles the change.
    bracket.addEventListener(
      'change',
      (event) => {
        if (event.target.matches('.view-select')) {
          state.view = event.target.value;
        }
      },
      { capture: true, signal }
    );
    document.addEventListener(
      'scroll',
      () => {
        keepScroll();
        update();
      },
      { capture: true, passive: true, signal }
    );
    rendered();

    const isMaxed = () => tree.classList.contains('gv-maxed');

    const setMaxed = (show) => {
      state.isMaxed = show;
      tree.classList.toggle('gv-maxed', show);
      document.body.classList.toggle('gv-locked', show);
      toggle.textContent = show ? 'Verkleinern' : 'Vollbild';
      clearTip();
      if (show) {
        tree.setAttribute('role', 'dialog');
        tree.setAttribute('aria-modal', 'true');
        tree.setAttribute('aria-label', 'Turnierbaum');
      } else {
        for (const name of ['role', 'aria-modal', 'aria-label']) {
          tree.removeAttribute(name);
        }
      }
      toggle.focus({ preventScroll: show });
      // The renderer lays the bracket out again for the new width.
      window.dispatchEvent(new Event('resize'));
    };

    toggle.addEventListener('click', () => setMaxed(!isMaxed()));
    if (state.isMaxed) setMaxed(true);

    document.addEventListener('keydown', (event) => {
      if (!isMaxed()) return;
      if (event.key === 'Escape') {
        setMaxed(false);
        return;
      }
      if (event.key !== 'Tab') return;

      const items = all(
        'button:not(:disabled), a[href], select, [tabindex]:not([tabindex="-1"])',
        tree
      ).filter((element) => element.getClientRects().length);
      const first = items[0];
      const last = items[items.length - 1];
      const outside = !tree.contains(document.activeElement);

      if (event.shiftKey && (outside || document.activeElement === first)) {
        event.preventDefault();
        last.focus();
      } else if (!event.shiftKey && (outside || document.activeElement === last)) {
        event.preventDefault();
        first.focus();
      }
    }, { signal });
  }
});
