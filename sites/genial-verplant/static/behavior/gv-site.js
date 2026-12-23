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

  for (const rail of all('.gv-rail')) {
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
  }


  // checklists, remembered in this browser

  for (const list of all('[data-gv-checklist]')) {
    const boxes = all('input[type="checkbox"]', list);
    const tally = list.querySelector('[data-gv-tally]');
    const reset = list.querySelector('[data-gv-reset]');
    const progress = list.querySelector('progress');
    const key =
      'gv-checklist-' + (list.dataset.gvChecklist || window.location.pathname);
    const name = (box) =>
      box.closest('label')?.textContent.trim() || box.name || box.value;

    const show = () => {
      const count = boxes.filter((box) => box.checked).length;
      if (tally) {
        tally.textContent = `${count} von ${boxes.length} eingepackt`;
      }
      if (reset) reset.disabled = !count;
      if (progress) {
        progress.max = boxes.length;
        progress.value = count;
      }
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

    list.addEventListener('change', () => {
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
    show();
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


  // contents list: folded on phones, open in the HTML for visitors without JS

  if (window.matchMedia && window.matchMedia('(max-width: 980px)').matches) {
    for (const list of all('.gv-toc details')) list.open = false;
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
