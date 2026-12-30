'use strict';

// Filter the list while the user types. In the dialog on the overview,
// report entries without leaving the page.
(() => {
  const list = document.querySelector('[data-mcs-list]');
  if (!list) return;

  const search = document.querySelector('[data-mcs-search]');
  const input = search?.querySelector('input');
  const hits = search?.querySelector('[data-mcs-hits]');

  const fold = text =>
    text
      .normalize('NFD')
      .replace(/[\u0300-\u036f]/g, '')
      .toLowerCase()
      .replace(/ß/g, 'ss')
      .trim();

  const filter = () => {
    if (!input) return;

    const query = fold(input.value);
    let count = 0;

    list.querySelectorAll('[data-mcs-menu]').forEach(menu => {
      let inMenu = 0;
      menu.querySelectorAll('li').forEach(row => {
        const match = fold(row.querySelector('b').textContent).includes(query);
        row.hidden = !match;
        if (match) inMenu += 1;
      });
      menu.hidden = inMenu === 0;
      count += inMenu;
    });

    const nothing = list.querySelector('[data-mcs-nothing]');
    if (nothing) nothing.hidden = count > 0;
    hits.textContent = query
      ? hits.dataset.mcsText.replace('{number}', count)
      : '';
  };

  if (input) {
    input.addEventListener('input', filter);
    search.hidden = false;
    filter();
  }

  const dialog = list.closest('dialog');
  if (!dialog) return;

  // A dialog that was opened by the server had no search field to focus yet.
  if (dialog.open) input?.focus();

  const returnUrl = new URL(
    dialog.querySelector('[data-mcs-return]').dataset.mcsReturn,
    location.href
  );
  const pending = new Set();
  let queue = Promise.resolve();
  let leaving = false;

  // Without a usable answer the browser sends the form and shows the result.
  const submitNormally = form => {
    leaving = true;
    // An earlier answer may have replaced the form.
    if (!form.isConnected) {
      form.hidden = true;
      document.body.append(form);
    }
    form.submit();
  };

  const fetchPage = async form => {
    const response = await fetch(form.action, {
      method: 'POST',
      body: new URLSearchParams(new FormData(form)),
      signal: AbortSignal.timeout(10000),
    });
    const url = new URL(response.url);
    // A login page or another redirect target is not the expected page.
    if (
      !response.ok ||
      url.pathname !== returnUrl.pathname ||
      url.search !== returnUrl.search
    ) {
      return null;
    }

    return new DOMParser().parseFromString(await response.text(), 'text/html');
  };

  const show = (page, rowId) => {
    const newList = page?.querySelector('[data-mcs-list]');
    const newCards = page?.querySelector('[data-mcl-cards]');
    const cards = document.querySelector('[data-mcl-cards]');
    if (!newList || !newCards || !cards) return false;

    const active = document.activeElement;
    // Keep the focus if the user has moved on to the search field or a link.
    const keepRow = list.contains(active)
      ? active.closest('li')?.id
      : (active === document.body || active === dialog) && rowId;

    list.replaceChildren(...newList.childNodes);
    cards.replaceChildren(...newCards.childNodes);
    filter();

    if (keepRow && dialog.open) {
      const button = document.getElementById(keepRow)?.querySelector('button');
      (button ?? input)?.focus({ preventScroll: true });
    }
    return true;
  };

  const send = async form => {
    if (leaving) return;

    const rowId = form.closest('li')?.id;
    let shown = false;
    try {
      shown = show(await fetchPage(form), rowId);
    } catch {
      // The request failed; the normal submit below reports why.
    }
    if (!shown) submitNormally(form);
    pending.delete(rowId);
  };

  list.addEventListener('submit', event => {
    if (leaving) return;

    event.preventDefault();
    const form = event.target;
    const rowId = form.closest('li')?.id;
    if (pending.has(rowId)) return; // a double tap

    pending.add(rowId);
    // One after the other, so that an older answer never wins.
    queue = queue.then(() => send(form));
  });

  window.addEventListener('pageshow', event => {
    if (event.persisted) {
      leaving = false;
      pending.clear();
    }
  });
})();
