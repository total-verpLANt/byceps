/* Search field for users, with its own suggestion list. Without this
   script the native list of the input stays in use.
   `data-user-search="fill"`: a choice only fills the field. */

(function () {
  'use strict';

  function create(tag, className) {
    const node = document.createElement(tag);
    node.className = className;
    return node;
  }

  function createClearIcon() {
    const ns = 'http://www.w3.org/2000/svg';
    const svg = document.createElementNS(ns, 'svg');
    const attributes = {
      'aria-hidden': 'true',
      width: '12',
      height: '12',
      viewBox: '0 0 12 12',
      fill: 'none',
      stroke: 'currentColor',
      'stroke-width': '1.8',
      'stroke-linecap': 'round',
    };
    Object.keys(attributes).forEach(function (name) {
      svg.setAttribute(name, attributes[name]);
    });
    const path = document.createElementNS(ns, 'path');
    path.setAttribute('d', 'M2 2l8 8M10 2l-8 8');
    svg.appendChild(path);
    return svg;
  }

  // Names are untrusted: text nodes only.
  function createName(name, needle) {
    const node = create('span', 'user-search-name');
    const at = needle ? name.toLowerCase().indexOf(needle) : -1;
    if (at < 0) {
      node.textContent = name;
      return node;
    }
    const match = document.createElement('b');
    match.textContent = name.slice(at, at + needle.length);
    node.append(name.slice(0, at), match, name.slice(at + needle.length));
    return node;
  }

  function enhance(root) {
    const input = root.querySelector('input');
    const source = root.querySelector('datalist');
    if (!input || !source || !input.form) {
      return;
    }

    const form = input.form;
    const fillOnly = root.dataset.userSearch === 'fill';
    const people = Array.from(source.options, function (option) {
      return { name: option.value, meta: option.dataset.meta || '' };
    });
    const listId = source.id + '-popup';

    const clear = create('button', 'user-search-clear');
    clear.type = 'button';
    clear.setAttribute('aria-label', root.dataset.clear);
    clear.appendChild(createClearIcon());
    input.parentNode.appendChild(clear);

    const popup = create('div', 'user-search-popup');
    const list = create('div', 'user-search-list');
    list.id = listId;
    list.setAttribute('role', 'listbox');
    list.setAttribute('aria-label', root.dataset.options);
    const none = create('p', 'user-search-none');
    none.setAttribute('role', 'status');
    popup.append(list, none);
    popup.hidden = true;
    root.appendChild(popup);

    input.removeAttribute('list');
    input.setAttribute('role', 'combobox');
    input.setAttribute('aria-autocomplete', 'list');
    input.setAttribute('aria-expanded', 'false');
    input.setAttribute('aria-controls', listId);
    root.classList.add('is-enhanced');

    let hits = [];
    let active = -1;

    function setActive(index) {
      active = index;
      Array.from(list.children).forEach(function (option, i) {
        option.setAttribute('aria-selected', String(i === active));
      });
      const current = list.children[active];
      if (!current) {
        input.removeAttribute('aria-activedescendant');
        return;
      }
      input.setAttribute('aria-activedescendant', current.id);
      // Scroll the list only, never the page.
      const box = list.getBoundingClientRect();
      const row = current.getBoundingClientRect();
      if (row.top < box.top) {
        list.scrollTop -= box.top - row.top;
      } else if (row.bottom > box.bottom) {
        list.scrollTop += row.bottom - box.bottom;
      }
    }

    function render() {
      const needle = input.value.trim().toLowerCase();
      hits = people.filter(function (person) {
        return person.name.toLowerCase().includes(needle);
      });
      list.replaceChildren.apply(
        list,
        hits.map(function (person, i) {
          const option = create('div', 'user-search-option');
          option.id = listId + '-' + i;
          option.setAttribute('role', 'option');
          const meta = create('span', 'user-search-meta');
          meta.textContent = person.meta;
          option.append(createName(person.name, needle), meta);
          option.addEventListener('mousemove', function () {
            if (active !== i) {
              setActive(i);
            }
          });
          option.addEventListener('click', function () {
            choose(person.name);
          });
          return option;
        })
      );
      list.hidden = hits.length === 0;
      none.hidden = hits.length > 0;
      none.textContent = hits.length ? '' : root.dataset.empty;
      list.scrollTop = 0;
      setActive(-1);
    }

    function open() {
      popup.hidden = false;
      input.setAttribute('aria-expanded', 'true');
      render();
    }

    function close() {
      popup.hidden = true;
      input.setAttribute('aria-expanded', 'false');
      setActive(-1);
    }

    function showClear() {
      clear.hidden = input.value === '';
    }

    function submit() {
      close();
      form.requestSubmit();
    }

    function choose(name) {
      input.value = name;
      showClear();
      if (fillOnly) {
        close();
      } else {
        submit();
      }
    }

    input.addEventListener('focus', function () {
      // The list would cover the message about a rejected name.
      if (!fillOnly || input.getAttribute('aria-invalid') !== 'true') {
        open();
      }
    });
    input.addEventListener('click', function () {
      if (popup.hidden) {
        open();
      }
    });
    input.addEventListener('blur', close);
    input.addEventListener('input', function () {
      showClear();
      open();
    });
    input.addEventListener('keydown', function (event) {
      if (event.isComposing) {
        return;
      }
      if (event.key === 'ArrowDown' || event.key === 'ArrowUp') {
        event.preventDefault();
        if (popup.hidden) {
          open();
        }
        if (!hits.length) {
          return;
        }
        const step = event.key === 'ArrowDown' ? 1 : -1;
        setActive(
          active < 0 && step < 0
            ? hits.length - 1
            : (active + step + hits.length) % hits.length
        );
      } else if (event.key === 'Enter') {
        event.preventDefault();
        if (!popup.hidden && hits[active]) {
          choose(hits[active].name);
        } else {
          submit();
        }
      } else if (event.key === 'Escape') {
        // A search input would clear itself.
        event.preventDefault();
        close();
      }
    });

    // The focus stays in the input.
    popup.addEventListener('mousedown', function (event) {
      event.preventDefault();
    });
    clear.addEventListener('mousedown', function (event) {
      event.preventDefault();
    });
    clear.addEventListener('click', function () {
      input.value = '';
      showClear();
      input.focus();
      close();
      if (!fillOnly && root.hasAttribute('data-filtered')) {
        form.requestSubmit();
      }
    });

    // An empty search stays out of the URL. A submit to the same URL with
    // a fragment loads no new page, but takes the focus: restore both.
    const argument = input.name;
    form.addEventListener('submit', function () {
      if (fillOnly || input.value.trim() !== '') {
        return;
      }
      const focused = document.activeElement === input;
      input.removeAttribute('name');
      setTimeout(function () {
        input.name = argument;
        if (focused && document.activeElement !== input) {
          input.focus({ preventScroll: true });
          close();
        }
      }, 100);
    });
    window.addEventListener('pageshow', function () {
      input.name = argument;
      showClear();
    });

    showClear();
  }

  document.querySelectorAll('[data-user-search]').forEach(enhance);
})();
