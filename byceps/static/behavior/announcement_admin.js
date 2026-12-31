'use strict';

(() => {
  const SCREEN_TEXT_LENGTH = 120;

  // Values of `datetime-local` fields: they sort and compare as strings.
  const addMinutes = (value, minutes) =>
    new Date(Date.parse(`${value}Z`) + minutes * 60000)
      .toISOString()
      .slice(0, 16);

  // As `format_when` on the server: `window` is "from to" around the party.
  const formatTime = (value, now, window = '', weekdays = '') => {
    if (!value) return '–';

    const [date, time] = value.split('T');
    if (date === now.split('T')[0]) return time;

    const [from, to] = window.split(' ');
    if (from < value && value < to) {
      const weekday = new Date(`${value}Z`).getUTCDay();
      return `${weekdays.split(' ')[weekday]} ${time}`;
    }

    const [, month, day] = date.split('-');
    return `${Number(day)}.${Number(month)}. ${time}`;
  };

  const pinEnd = ({ duration, now, publishAt, expiresAt, keptUntil }) => {
    if (duration === 'keep') return keptUntil;
    if (duration === 'validity' || !expiresAt) return expiresAt;

    const start = publishAt > now ? publishAt : now;
    const end = addMinutes(start, Number(duration));
    return end < expiresAt ? end : expiresAt;
  };

  const cut = text =>
    text.length > SCREEN_TEXT_LENGTH
      ? `${text.slice(0, SCREEN_TEXT_LENGTH - 1).trimEnd()}…`
      : text;

  const update = editor => {
    const form = editor.closest('form');
    const field = name => form.elements.namedItem(name);
    const value = name => field(name)?.value ?? '';
    const checked = name => Boolean(field(name)?.checked);
    const show = (name, visible) => {
      editor.querySelectorAll(`[data-ann-show="${name}"]`).forEach(element => {
        element.hidden = !visible;
      });
    };

    const data = editor.dataset;
    const pinned = data.pin === 'always' || checked('pin');
    const planned = value('publish') === 'plan';
    const inFeed = pinned || data.feed === '1';

    // The pin dialog has no other fields to hide, and its note stays.
    if (data.pin !== 'always') {
      show('pin', pinned);
      show('plan', planned);
      show('feed', inFeed);
      show('sensitive', checked('sensitive') && inFeed);
    }

    const counter = editor.querySelector('[data-ann-counter]');
    if (counter) {
      const length = value('screen_text').length;
      counter.textContent = length
        ? counter.dataset.label.replace('{length}', length)
        : '';
    }

    const submit = form.querySelector('[data-ann-submit]');
    if (submit) {
      submit.textContent = planned ? submit.dataset.plan : submit.dataset.now;
    }

    const duration = field('duration');
    const expiresAt = field('expires_at') ? value('expires_at') : data.expires;
    const end = pinned && duration
      ? pinEnd({
        duration: duration.value,
        now: data.now,
        publishAt: planned ? value('publish_at') : data.now,
        expiresAt,
        keptUntil: duration.selectedOptions[0]?.dataset.until,
      })
      : expiresAt;

    const rows = {};
    editor.querySelectorAll('[data-ann-row]').forEach(row => {
      rows[row.dataset.annRow] = row;
    });
    const setRow = (name, text, sub, active) => {
      const row = rows[name];
      if (!row) return;
      row.querySelector('[data-ann-text]').textContent = text;
      if (sub !== null) {
        row.querySelector('[data-ann-sub]').textContent = sub;
      }
      if (active !== null) row.classList.toggle('ann-no', !active);
    };
    const texts = (name, part = 'text') =>
      rows[name]?.querySelector(`[data-ann-${part}]`).dataset;

    if (data.pin !== 'always') {
      const feed = texts('feed');
      setRow(
        'feed', pinned ? feed.pinned : inFeed ? feed.on : feed.off, null,
        inFeed);
      const site = texts('site');
      setRow('site', pinned ? site.on : site.off, null, pinned);
      const screen = texts('screen');
      const also = texts('screen', 'sub');
      const screens = pinned || Number(screen.count) > 0;
      setRow(
        'screen',
        pinned ? screen.pinned : screens ? screen.on : screen.off,
        pinned ? also.pinned : screens ? also.on : also.off,
        screens);
      editor.querySelector('[data-ann-preview]').hidden = !screens;
    }

    const endTexts = texts('end');
    // Closed messages have no time fields; their end stays as rendered.
    if (expiresAt !== undefined) {
      const after = texts('end', 'sub');
      const hide = field('after_expiry')
        ? value('after_expiry') === 'hide'
        : after.hide === '1';
      let outcome;
      if (pinned) {
        outcome = hide && end >= expiresAt ? 'gone' : 'guest';
      } else {
        outcome = !inFeed ? 'screens' : hide ? 'hidden' : 'expired';
      }
      setRow(
        'end',
        (pinned ? endTexts.pinned : endTexts.on).replace(
          '{time}',
          formatTime(end, data.now, data.window, data.weekdays)),
        after[outcome],
        null);
    }

    if (!field('title')) return;

    const band = name => editor.querySelector(`[data-ann-band="${name}"]`);
    if (data.origin === 'projector') {
      band('label').textContent = value('title');
      band('text').textContent = cut(data.fallback || value('body'));
    } else {
      band('label').textContent =
        field('category').selectedOptions[0].textContent;
      band('text').textContent = cut(
        value('screen_text') || data.fallback || value('title'));
      const tone = value('priority') === 'urgent' ? 'red' : 'orange';
      band('text').parentElement.className = `ann-band ann-tone-${tone}`;
    }
  };

  // Opening, saving and closing a dialog load the page again: keep the place.
  const keepPosition = document => {
    const key = 'ann-scroll';
    const dialog = document.querySelector('dialog.ann-dialog[open]');
    // A refused POST has another address; its close link names the page.
    const back = dialog?.querySelector('a[data-ann-close]');
    const page = back ? back.pathname : location.pathname;
    const save = path => {
      sessionStorage.setItem(
        key, JSON.stringify({ path, y: window.scrollY }));
    };

    const stored = JSON.parse(sessionStorage.getItem(key) || 'null');
    sessionStorage.removeItem(key);

    document.addEventListener('click', event => {
      const link = event.target.closest('a[href*="dialog="]');
      if (link) save(link.pathname);
    });
    dialog?.addEventListener('submit', () => save(page));

    return () => {
      if (stored && stored.path === page) {
        window.scrollTo({ top: stored.y, behavior: 'instant' });
      }
    };
  };

  const init = document => {
    const restorePosition = typeof sessionStorage === 'undefined'
      ? () => {}
      : keepPosition(document);

    document.querySelectorAll('dialog.ann-dialog[open]').forEach(dialog => {
      dialog.removeAttribute('open');
      dialog.showModal();

      // Else a reload opens the dialog again.
      const back = dialog.querySelector('a[data-ann-close]');
      dialog.addEventListener('close', () => {
        let url = back?.href;
        if (!url) {
          url = new URL(location.href);
          url.searchParams.delete('dialog');
          url = url.href;
        }
        history.replaceState(null, '', url);
      });

      dialog.addEventListener('click', event => {
        if (event.target.closest('a[data-ann-close]')) {
          event.preventDefault();
          dialog.close();
        }
      });

      const editor = dialog.querySelector('[data-ann-editor]');
      if (editor) {
        const form = editor.closest('form');
        form.addEventListener('input', () => update(editor));
        form.addEventListener('change', () => update(editor));
        update(editor);
      }
    });
    restorePosition();
  };

  if (typeof module !== 'undefined') {
    module.exports = { addMinutes, cut, formatTime, init, pinEnd };
  } else {
    init(document);
  }
})();
