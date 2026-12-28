(() => {
  'use strict';

  const all = (selector, root = document) => [...root.querySelectorAll(selector)];


  // reduced motion: system setting

  const system = window.matchMedia
    ? window.matchMedia('(prefers-reduced-motion: reduce)')
    : null;

  window.gvMotion = {
    get reduced() {
      return Boolean(system && system.matches);
    },
  };

  if (system && system.addEventListener) {
    system.addEventListener('change', () => {
      document.dispatchEvent(
        new CustomEvent('gv:motion', {
          detail: { reduced: window.gvMotion.reduced },
        })
      );
    });
  }


  // news pictures: mark portraits, replace missing files

  for (const img of all('img[data-news-fallback]')) {
    const box = img.closest('figure');
    const fallback = img.dataset.newsFallback;
    const shape = () => {
      if (img.getAttribute('src') === fallback) return;
      if (img.naturalHeight > img.naturalWidth) box?.classList.add('is-poster');
    };
    const recover = () => {
      if (img.getAttribute('src') === fallback) {
        img.removeEventListener('error', recover);
        if (box) box.hidden = true;
        img.closest('a')?.classList.add('is-textonly');
        return;
      }
      img.removeAttribute('srcset');
      img.removeAttribute('sizes');
      img.alt = '';
      box?.classList.remove('is-poster');
      box?.classList.add('is-fallback');
      img.src = fallback;
    };
    img.addEventListener('load', shape);
    img.addEventListener('error', recover);
    if (img.complete) {
      if (img.naturalWidth === 0) recover();
      else shape();
    }
  }


  // header: dropdowns and mobile menu

  const header = document.querySelector('.gv-header');
  if (header) {
    const nav = header.querySelector('.gv-links');
    const menu = header.querySelector('.gv-menu');
    const triggers = all('.gv-drop > button', header);

    const flyOf = (trigger) =>
      document.getElementById(trigger.getAttribute('aria-controls'));

    const setDrop = (trigger, show) => {
      const fly = flyOf(trigger);
      if (!fly) return;
      trigger.setAttribute('aria-expanded', String(show));
      fly.hidden = !show;
    };

    // Close every dropdown that does not contain `target`.
    const closeDrops = (target) => {
      for (const trigger of triggers) {
        if (!target || !trigger.parentElement.contains(target)) {
          setDrop(trigger, false);
        }
      }
    };

    const isMenuOpen = () => Boolean(nav) && nav.classList.contains('gv-open');

    const setMenu = (show) => {
      if (!nav || !menu) return;
      nav.classList.toggle('gv-open', show);
      menu.setAttribute('aria-expanded', String(show));
      menu.setAttribute('aria-label', show ? 'Menü schließen' : 'Menü öffnen');
      const use = menu.querySelector('use');
      if (use) use.setAttribute('href', show ? '#gv-i-close' : '#gv-i-menu');
      if (!show) closeDrops(null);
    };

    for (const trigger of triggers) {
      trigger.addEventListener('click', () => {
        const show = trigger.getAttribute('aria-expanded') !== 'true';
        closeDrops(trigger);
        setDrop(trigger, show);
      });
    }

    if (menu && nav) {
      menu.addEventListener('click', () => {
        const show = !isMenuOpen();
        setMenu(show);
        if (show) {
          const first = nav.querySelector('a, button');
          if (first) first.focus({ preventScroll: true });
        }
      });
    }

    document.addEventListener('click', (event) => {
      closeDrops(event.target);
      if (!header.contains(event.target) || event.target.closest('a')) {
        if (isMenuOpen()) setMenu(false);
      }
    });

    document.addEventListener('focusin', (event) => {
      if (!header.contains(event.target) && isMenuOpen()) setMenu(false);
      closeDrops(event.target);
    });

    document.addEventListener('keydown', (event) => {
      if (event.key !== 'Escape' || document.querySelector('dialog[open]')) {
        return;
      }
      const open = triggers.find(
        (trigger) => trigger.getAttribute('aria-expanded') === 'true'
      );
      if (open) {
        setDrop(open, false);
        open.focus();
      } else if (isMenuOpen()) {
        setMenu(false);
        menu.focus();
      }
    });

    if (window.matchMedia) {
      const narrow = window.matchMedia('(max-width: 980px)');
      if (narrow.addEventListener) {
        narrow.addEventListener('change', () => setMenu(false));
      }
    }

    // Only now may the stylesheet collapse the menu.
    document.documentElement.classList.add('gv-js');
  }


  // subnavigation rail: fade the edges that can be scrolled to

  const startRail = (rail) => {
    const edges = () => {
      const left = rail.scrollLeft;
      const more = rail.scrollWidth - rail.clientWidth - left > 2;
      rail.style.setProperty('--gv-edge-start', left > 2 ? '26px' : '0px');
      rail.style.setProperty('--gv-edge-end', more ? '26px' : '0px');
    };

    const current = rail.querySelector('[aria-current], .tabs-tab--current');
    if (current) {
      const offset =
        current.getBoundingClientRect().left - rail.getBoundingClientRect().left;
      rail.scrollLeft += offset - (rail.clientWidth - current.offsetWidth) / 2;
    }

    rail.addEventListener('scroll', edges, { passive: true });
    if (window.ResizeObserver) new ResizeObserver(edges).observe(rail);
    edges();
  };


  // phone selects in place of the account tabs and the forum areas

  const startGoto = (select) => {
    select.addEventListener('change', () => {
      if (!select.value) return;
      const url = new URL(select.value, window.location.href);
      if (url.origin === window.location.origin) {
        window.location.assign(url.href);
      }
    });
    const box = select.closest('.gv-account-switch, .gv-area-switch');
    if (box) box.hidden = false;
  };

  // A page restored by "back" must not keep the choice that left it.
  window.addEventListener('pageshow', () => {
    for (const select of all('select[data-gv-goto]')) {
      for (const option of select.options || []) {
        option.selected = option.defaultSelected;
      }
    }
  });

  const startNavigation = () => {
    all('.gv-rail').forEach(startRail);
    all('select[data-gv-goto]').forEach(startGoto);
  };
  startNavigation();
  // The live updates replace the content of tournament pages.
  document.addEventListener('lt:swap', startNavigation);


  // controls of a content section; without JavaScript they stay hidden

  const area = (element) =>
    element.closest('section') || element.closest('.gv-copy') || document;
  const reveal = (button) => {
    const tools = button.closest('.gv-tools');
    if (tools) tools.hidden = false;
    button.hidden = false;
  };

  for (const button of all('[data-gv-filter]')) {
    button.addEventListener('click', () => {
      const scope = area(button);
      const value = button.dataset.gvFilter;
      for (const other of all('[data-gv-filter]', scope)) {
        other.setAttribute('aria-pressed', String(other === button));
      }
      for (const row of all('[data-gv-usk]', scope)) {
        row.hidden = value !== 'all' && row.dataset.gvUsk !== value;
      }
    });
    reveal(button);
  }

  for (const button of all('[data-gv-open-all]')) {
    const folds = all('details', area(button));
    const openText = button.textContent;
    const label = () => {
      button.textContent = folds.every((fold) => fold.open)
        ? button.dataset.gvOpenAll || 'Alle schließen'
        : openText;
    };
    button.addEventListener('click', () => {
      const open = folds.some((fold) => !fold.open);
      for (const fold of folds) fold.open = open;
      label();
    });
    for (const fold of folds) fold.addEventListener('toggle', label);
    reveal(button);
  }


  // a link to a fold, or to something inside one, opens it

  const openTarget = () => {
    const target = document.getElementById(
      (window.location.hash || '').slice(1)
    );
    const fold = target?.closest('details');
    if (!fold || fold.open) return;
    fold.open = true;
    target.scrollIntoView();
  };
  window.addEventListener('hashchange', openTarget);
  openTarget();


  // checklists, remembered in this browser

  for (const list of all('[data-gv-checklist]')) {
    const boxes = all('input[type="checkbox"]', list);
    const tally = list.querySelector('[data-gv-tally]');
    const reset = list.querySelector('[data-gv-reset]');
    const devices = all('[data-gv-device]', list);
    const panels = all('[data-gv-for]', list);
    const progress = list.querySelector('progress');
    const key =
      'gv-checklist-' + (list.dataset.gvChecklist || window.location.pathname);
    const name = (box) =>
      box.closest('label')?.textContent.trim() || box.name || box.value;

    const show = () => {
      // Boxes of the device not chosen do not count.
      const shown = boxes.filter(
        (box) => !box.closest('[data-gv-for][hidden]')
      );
      const count = shown.filter((box) => box.checked).length;
      if (tally) {
        tally.textContent = `${count} von ${shown.length} eingepackt`;
      }
      if (reset) reset.disabled = !boxes.some((box) => box.checked);
      if (progress) {
        progress.max = shown.length;
        progress.value = count;
      }
    };
    const pick = (device) => {
      for (const button of devices) {
        const chosen = button.dataset.gvDevice === device;
        button.setAttribute('aria-pressed', String(chosen));
      }
      for (const panel of panels) panel.hidden = panel.dataset.gvFor !== device;
      show();
    };

    const save = () => {
      try {
        const checked = boxes.filter((box) => box.checked).map(name);
        window.localStorage.setItem(key, JSON.stringify(checked));
      } catch {
        // no storage: the ticks last until the page is left
      }
    };

    try {
      const saved = JSON.parse(window.localStorage.getItem(key) || '[]');
      for (const box of boxes) box.checked = saved.includes(name(box));
    } catch {
      // no storage or a broken entry: start with an empty list
    }

    list.addEventListener('change', (event) => {
      // A thing on both device lists is one thing, as it is in the storage.
      const changed = event?.target;
      if (changed?.type === 'checkbox') {
        for (const box of boxes) {
          if (name(box) === name(changed)) box.checked = changed.checked;
        }
      }
      show();
      save();
    });
    if (reset) {
      reset.hidden = false;
      reset.addEventListener('click', () => {
        for (const box of boxes) box.checked = false;
        show();
        save();
      });
    }
    for (const button of devices) {
      button.addEventListener('click', () => pick(button.dataset.gvDevice));
      reveal(button);
    }
    const first =
      devices.find((button) => button.getAttribute('aria-pressed') === 'true') ||
      devices[0];
    if (first) pick(first.dataset.gvDevice);
    else show();
  }


  // copy a text to the clipboard

  for (const button of all('[data-gv-copy]')) {
    button.addEventListener('click', async () => {
      const text = button.dataset.gvCopy;
      const anchor = button.closest('.gv-actionRow') || button;
      let status = anchor.parentElement.querySelector(':scope > .gv-copy-status');
      if (!status) {
        status = document.createElement('p');
        status.className = 'gv-copy-status';
        status.setAttribute('role', 'status');
        anchor.after(status);
      }
      try {
        await navigator.clipboard.writeText(text);
        status.textContent = 'Kopiert.';
      } catch {
        status.textContent = text;
        const range = document.createRange();
        range.selectNodeContents(status);
        const selection = window.getSelection();
        selection.removeAllRanges();
        selection.addRange(range);
      }
    });
  }


  // contents list: a select, and a link back after each section

  for (const toc of all('.gv-toc')) {
    const links = all('a[href^="#"]', toc);
    if (!links.length) continue;
    toc.id ||= 'gv-toc';

    const label = document.createElement('label');
    label.className = 'gv-toc-pick';
    label.textContent = 'Inhalt';
    const select = document.createElement('select');
    const option = (value, text) => {
      const item = document.createElement('option');
      item.value = value;
      item.textContent = text;
      return item;
    };
    select.append(option('', 'Abschnitt auswählen'));
    const sections = new Set();
    for (const link of links) {
      const href = link.getAttribute('href');
      select.append(option(href, link.textContent.trim()));
      const target = document.getElementById(href.slice(1));
      const section = target?.closest('section');
      if (section) sections.add(section);
    }
    select.addEventListener('change', () => {
      const target = document.getElementById(select.value.slice(1));
      if (!target) return;
      window.history.replaceState(null, '', select.value);
      target.scrollIntoView();
    });
    label.append(select);
    toc.append(label);
    toc.classList.add('gv-toc-ready');

    for (const section of sections) {
      const up = document.createElement('a');
      up.className = 'gv-toc-up';
      up.href = `#${toc.id}`;
      up.textContent = 'Zum Inhalt';
      section.append(up);
    }
  }


  // calendar file for the current party or an event of the button's own

  const icsDate = (time) =>
    new Date(time).toISOString().replace(/[-:]/g, '').split('.')[0] + 'Z';
  const icsText = (value) =>
    value.replace(/[\\;,]/g, '\\$&').replace(/\r\n|\r|\n/g, '\\n');

  const { partyTitle, starts, ends } = document.body.dataset;

  for (const link of all('[data-gv-ics]')) {
    const own = link.dataset;
    const title = own.gvTitle || partyTitle;
    const start = Date.parse(own.gvStarts || starts);
    // An event with its own start must not end with the party.
    const end = Date.parse(own.gvStarts ? own.gvEnds : own.gvEnds || ends);
    if (!title || Number.isNaN(start)) {
      link.hidden = true;
      continue;
    }

    const uid = own.gvUid || `${icsDate(start)}@${window.location.hostname}`;
    const lines = [
      'BEGIN:VCALENDAR',
      'VERSION:2.0',
      'PRODID:-//total verpLANt e.V.//LAN//DE',
      'BEGIN:VEVENT',
      `UID:${icsText(uid)}`,
      `DTSTAMP:${icsDate(Date.now())}`,
      `DTSTART:${icsDate(start)}`,
    ];
    if (!Number.isNaN(end)) lines.push(`DTEND:${icsDate(end)}`);
    lines.push(`SUMMARY:${icsText(title)}`);
    if (link.dataset.location) {
      lines.push(`LOCATION:${icsText(link.dataset.location)}`);
    }
    lines.push('END:VEVENT', 'END:VCALENDAR', '');

    const href =
      'data:text/calendar;charset=utf-8,' +
      encodeURIComponent(lines.join('\r\n'));
    const filename = title.replace(/[^\p{L}\p{N}]+/gu, '-') + '.ics';

    if (link.tagName === 'A') {
      link.href = href;
      link.download = filename;
    } else {
      link.addEventListener('click', () => {
        const download = document.createElement('a');
        download.href = href;
        download.download = filename;
        download.click();
      });
    }
  }
})();
