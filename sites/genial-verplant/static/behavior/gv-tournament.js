(() => {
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


  // tournament lists: search field

  const cards = all('.tournament-card');
  if (cards.length) {
    const list =
      cards[0].closest('.main-body-box, .personal-tournaments') ||
      cards[0].parentElement;
    const search = create('div', 'gv-search');
    const input = create('input', '', {
      type: 'search',
      placeholder: 'Turnier suchen',
      'aria-label': 'Turnier suchen',
      autocomplete: 'off',
    });
    const empty = create('p', 'gv-search-empty', { role: 'status' });

    const textOf = (card) =>
      all('.tournament-name, .tournament-game', card)
        .map((element) => element.textContent)
        .join(' ')
        .toLocaleLowerCase('de');

    // A class of its own, because the category filter owns `hidden`.
    input.addEventListener('input', () => {
      const query = input.value.trim().toLocaleLowerCase('de');
      for (const card of cards) {
        card.classList.toggle('gv-nomatch', !textOf(card).includes(query));
      }
      const groups = '[data-tournament-category], [data-personal-group]';
      for (const section of all(groups, list)) {
        section.classList.toggle(
          'gv-nomatch',
          !section.querySelector('.tournament-card:not(.gv-nomatch)')
        );
      }
      const found = cards.some((card) => !card.classList.contains('gv-nomatch'));
      empty.textContent = found ? '' : 'Kein Turnier gefunden.';
    });

    search.append(input);
    const filter = document.querySelector('.tournament-category-filter');
    if (filter) {
      filter.append(search);
    } else {
      list.before(search);
    }
    list.append(empty);
  }


  // bracket: round by round, full screen

  const bracket = document.getElementById('bracket-app');
  if (bracket) {
    const tree = create('div', 'gv-tree');
    const tools = create('div', 'gv-tree-tools');
    const toggle = create('button', '', { type: 'button' });
    toggle.textContent = 'Vollbild';

    const SVG = 'http://www.w3.org/2000/svg';
    const MARGIN = 12;
    const calm = window.matchMedia('(prefers-reduced-motion: reduce)');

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

    bracket.before(tree);
    tools.append(previous, next, toggle);
    tree.append(tools, bracket);

    const scrollers = () => all('.lt-bracket-scroll', bracket);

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
      scroller.scrollTo({ left, behavior: calm.matches ? 'auto' : 'smooth' });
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

    // The renderer keeps room for source badges left of the first round. On a
    // phone that pushes the round out of view, so drop the unused part of it
    // and scroll past the rest.
    const showFirstRound = (scroller) => {
      const canvas = scroller.querySelector('.lt-bracket-canvas');
      const card = canvas && canvas.querySelector('.lt-match');
      if (!card || window.innerWidth > 700) return;

      const parts = all(
        '.lt-round-title, .lt-match, .lt-incoming-source',
        canvas
      );
      const unused = Math.min(...parts.map((part) => part.offsetLeft)) - MARGIN;
      if (unused > 0) {
        canvas.style.marginLeft = `${-unused}px`;
      }
      const left = offsetIn(scroller, card);
      if (left + card.offsetWidth > scroller.clientWidth) {
        scroller.scrollLeft = left - MARGIN;
      }
    };

    const rendered = () => {
      scrollers().forEach(showFirstRound);
      update();
    };

    // The renderer replaces the scrollers on resize and on a view change.
    new MutationObserver(rendered).observe(bracket, { childList: true });
    document.addEventListener('scroll', update, {
      capture: true,
      passive: true,
    });
    rendered();

    const isMaxed = () => tree.classList.contains('gv-maxed');

    const setMaxed = (show) => {
      tree.classList.toggle('gv-maxed', show);
      document.body.classList.toggle('gv-locked', show);
      toggle.textContent = show ? 'Verkleinern' : 'Vollbild';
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
    });
  }
})();
