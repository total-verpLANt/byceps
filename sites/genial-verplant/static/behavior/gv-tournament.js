((start) => {
  start();
  // The live updates replace the content of the page.
  document.addEventListener('lt:swap', start);
})(() => {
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


  // tournament lists: status select and search field
  // The category is a link with a page load, so search and status travel in
  // the URL.

  const cards = all('.tournament-card');
  const filter = document.querySelector('.tournament-category-filter');
  const params = new URLSearchParams(window.location.search);
  // Without cards, a carried search still needs its field and reset.
  if (cards.length || (filter && (params.has('q') || params.has('status')))) {
    const list = cards.length
      ? cards[0].closest('.main-body-box, .personal-tournaments') ||
        cards[0].parentElement
      : null;
    const search = create('div', 'gv-search');
    const input = create('input', '', {
      type: 'search',
      placeholder: 'Turnier suchen',
      'aria-label': 'Turnier suchen',
      autocomplete: 'off',
    });
    const empty = create('p', 'gv-search-empty', { role: 'status' });
    const reset = create('button', 'gv-quick', { type: 'button' });
    reset.textContent = 'Filter zurücksetzen';

    const textOf = (card) =>
      all('.tournament-name, .tournament-game', card)
        .map((element) => element.textContent)
        .join(' ')
        .toLocaleLowerCase('de');

    const status = create('select', '', { 'aria-label': 'Turnierstatus' });
    status.append(new Option('Alle Status', ''));
    for (const card of cards) {
      const value = card.dataset.status;
      const label = card.querySelector('.gv-state');
      if (value && label && ![...status.options].some((o) => o.value === value)) {
        status.append(new Option(label.textContent.trim(), value));
      }
    }

    input.value = params.get('q') || '';
    const wanted = params.get('status') || '';
    if (wanted) {
      // A status no card of this category has must still filter.
      if (![...status.options].some((o) => o.value === wanted)) {
        status.append(new Option('Gewählter Status', wanted));
      }
      status.value = wanted;
    }

    const categoryLinks = filter ? all('a', filter) : [];
    // The first link is "All"; it is current without a category.
    const inCategory = () =>
      Boolean(categoryLinks.length) &&
      !categoryLinks[0].getAttribute('aria-current');

    const withFilters = (href) => {
      const url = new URL(href, window.location.href);
      const values = { q: input.value.trim(), status: status.value };
      for (const [name, value] of Object.entries(values)) {
        if (value) url.searchParams.set(name, value);
        else url.searchParams.delete(name);
      }
      return url.pathname + url.search + url.hash;
    };

    // A class of its own, because the category filter owns `hidden`.
    const apply = () => {
      const query = input.value.trim().toLocaleLowerCase('de');
      for (const card of cards) {
        const matches =
          textOf(card).includes(query) &&
          (!status.value || card.dataset.status === status.value);
        card.classList.toggle('gv-nomatch', !matches);
      }
      const groups = '[data-tournament-category], [data-personal-group]';
      for (const section of list ? all(groups, list) : []) {
        section.classList.toggle(
          'gv-nomatch',
          !section.querySelector('.tournament-card:not(.gv-nomatch)')
        );
      }
      const found = cards.some((card) => !card.classList.contains('gv-nomatch'));
      empty.textContent = found ? '' : 'Kein Turnier gefunden.';
      reset.hidden = !(query || status.value || inCategory());
      for (const link of categoryLinks) {
        link.setAttribute('href', withFilters(link.getAttribute('href')));
      }
    };
    const changed = () => {
      apply();
      window.history.replaceState(
        window.history.state,
        '',
        withFilters(window.location.href)
      );
    };
    input.addEventListener('input', changed);
    status.addEventListener('change', changed);
    reset.addEventListener('click', () => {
      input.value = '';
      status.value = '';
      if (inCategory()) {
        window.location.assign(
          withFilters(categoryLinks[0].getAttribute('href'))
        );
      } else {
        changed();
      }
    });

    if (status.options.length > 1) {
      search.append(status);
    }
    search.append(input);
    const tools =
      document.querySelector('[data-gv-tools]') ||
      document.querySelector('.tournament-category-filter');
    if (tools) {
      tools.append(search);
    } else {
      list.before(search);
    }
    if (list) {
      list.append(empty, reset);
    } else {
      const toolbar = document.querySelector(
        '.gv-toolbar, .tournament-overview-controls'
      );
      (toolbar || filter).after(empty, reset);
    }
    apply();
  }
});
