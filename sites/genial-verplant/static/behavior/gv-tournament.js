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


  // tournament lists: status select and search field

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

    const status = create('select', '', { 'aria-label': 'Turnierstatus' });
    status.append(new Option('Alle Status', ''));
    for (const card of cards) {
      const value = card.dataset.status;
      const label = card.querySelector('.gv-stamp');
      if (value && label && ![...status.options].some((o) => o.value === value)) {
        status.append(new Option(label.textContent.trim(), value));
      }
    }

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
      for (const section of all(groups, list)) {
        section.classList.toggle(
          'gv-nomatch',
          !section.querySelector('.tournament-card:not(.gv-nomatch)')
        );
      }
      const found = cards.some((card) => !card.classList.contains('gv-nomatch'));
      empty.textContent = found ? '' : 'Kein Turnier gefunden.';
    };
    input.addEventListener('input', apply);
    status.addEventListener('change', apply);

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
    list.append(empty);
  }
})();
