'use strict';

(() => {
  // The screens are laid out for a projector: render them at that size.
  const scalePreviews = document => {
    const observer = new ResizeObserver(entries => {
      entries.forEach(({ target }) => {
        const portrait = target.classList.contains('pra-portrait');
        const width = portrait ? 1080 : 1920;
        const frame = target.querySelector('iframe');
        frame.style.width = `${width}px`;
        frame.style.height = `${portrait ? 1920 : 1080}px`;
        frame.style.transform = `scale(${target.clientWidth / width})`;
      });
    });
    document.querySelectorAll('.pra-frame').forEach(element => {
      observer.observe(element);
    });
  };

  // Fit the real screen into the room that a banner leaves.
  const scaleScreen = view => {
    const content = view.querySelector('.pra-view-content');
    const frame = content.querySelector('iframe');
    if (!frame) return;

    const portrait = view.classList.contains('pra-portrait');
    const width = portrait ? 1080 : 1920;
    const height = portrait ? 1920 : 1080;
    const scale = Math.min(
      content.clientWidth / width, content.clientHeight / height);
    frame.style.width = `${width}px`;
    frame.style.height = `${height}px`;
    frame.style.left = `${(content.clientWidth - width * scale) / 2}px`;
    frame.style.transform = `scale(${scale})`;
  };

  // Draw like the screen does. Return `false` if the text is too small.
  const draw = (document, view, message) => {
    const banner = window.ProjectorBanner;
    const content = view.querySelector('.pra-view-content');
    const frame = view.querySelector('.pb-frame');
    frame.textContent = '';
    content.style.top = '0';
    content.style.bottom = '0';

    let fits = true;
    if (banner && message) {
      const full = message.only || message.mode !== 'banner';
      const node = full
        ? banner.renderSlide(document, message.title ? message : null, 0, 1, {
          brand: view.dataset.brand,
          label: view.dataset.label,
          count: view.dataset.count,
          pause: view.dataset.pause,
        })
        : banner.renderBanner(document, message);
      frame.appendChild(node);
      fits = banner.fitText(node);
      // Parts of a banner can overlap without making the banner overflow.
      if (!full) {
        fits = fits && [...node.children].every(
          part => part.scrollWidth <= part.clientWidth + 1);
      }
      if (!full) {
        content.style[message.at_top ? 'top' : 'bottom'] =
          `${node.offsetHeight}px`;
      }
    }
    scaleScreen(view);
    return fits;
  };

  // The fit check measures the text: run it again with the fonts.
  const whenFontsLoad = (document, callback) => {
    document.fonts?.ready.then(callback);
    document.fonts?.addEventListener('loadingdone', callback);
  };

  const initEditor = (document, form) => {
    const field = name => form.elements.namedItem(name);
    const value = name => field(name)?.value ?? '';
    const checked = name => Boolean(field(name)?.checked);
    const find = selector => form.querySelector(selector);
    const boxes = () => [...form.querySelectorAll('[name="screen_key"]')];
    const view = find('[data-pra-preview]');
    const select = find('[data-pra-screen]');
    const template = Boolean(form.dataset.template);
    const webSwitch = find('[data-pra-web-switch]');
    let checkedIn = true;

    // The website preview: the typed message joins the strip if pinned.
    const paintWebsite = pinned => {
      const own = value('title') || form.dataset.headline;
      form.querySelectorAll('[data-pra-own]').forEach(node => {
        node.hidden = !pinned;
      });
      form.querySelectorAll('[data-pra-own-title]').forEach(node => {
        node.textContent = own;
      });
      find('[data-pra-own-text]').textContent =
        form.dataset.fallback || value('body');

      const key = pinned ? 'with' : 'without';
      const strip = find('.pra-strip');
      strip.hidden = !checkedIn || !(pinned || Number(strip.dataset.others));
      const more = find('.pra-more');
      more.textContent = more.dataset[key];
      const count = find('.pra-web-count');
      count.textContent = count.dataset[checkedIn ? key : 'none'];
    };

    const update = () => {
      const mode = value('mode');
      const reach = value('reach');
      const pinned = reach === 'pin';
      const all = Boolean(value('all_screens'));
      const hint = field('mode').selectedOptions[0].dataset.hint;
      find('[data-pra-hint]').textContent = hint;
      field('at_top').disabled = mode !== 'banner';

      if (!template) {
        const selected = boxes().filter(box => box.checked).length;
        find('[data-pra-targets]').hidden = pinned;
        find('[data-pra-list]').hidden = all;
        const count = find('[data-pra-count]');
        count.textContent = pinned || all
          ? count.dataset.all
          : count.dataset.some.replace('{selected}', selected);

        const at = find('[data-pra-at]');
        if (at) at.hidden = !value('start');

        paintWebsite(pinned);
      }

      if (!view || !select) return;

      const screen = select.selectedOptions[0];
      const content = view.querySelector('.pra-view-content');
      let frame = content.querySelector('iframe');
      const url = screen.dataset.url;
      view.classList.toggle(
        'pra-portrait', screen.dataset.orientation === 'portrait');
      if (url && !frame) {
        frame = document.createElement('iframe');
        frame.setAttribute('sandbox', 'allow-scripts allow-same-origin');
        frame.tabIndex = -1;
        frame.inert = true;
        content.appendChild(frame);
      }
      if (frame && frame.getAttribute('src') !== url) {
        frame.src = url;
        frame.title = screen.textContent;
      }

      const only = Boolean(screen.dataset.only);
      const hit = template || pinned || all ||
        boxes().some(box => box.checked && box.value === screen.value);
      const fits = draw(document, view, hit || only ? {
        title: hit ? value('title') || form.dataset.headline : '',
        highlight: value('highlight'),
        text: form.dataset.fallback || value('body'),
        accent: value('accent'),
        mode,
        at_top: mode === 'banner' && Boolean(value('at_top')),
        only,
      } : null);

      const note = find('[data-pra-note]');
      note.textContent = !hit
        ? note.dataset.missed
        : only ? note.dataset.only : '';
      find('[data-pra-long]').hidden = fits;
    };

    const load = find('[data-pra-load]');
    const templates = find('[data-pra-template]');
    if (load && templates) {
      load.hidden = true;
      templates.addEventListener('change', () => {
        if (templates.value) form.requestSubmit(load);
      });
    }

    if (webSwitch) {
      webSwitch.hidden = false;
      webSwitch.addEventListener('click', event => {
        const button = event.target.closest('[data-pra-web]');
        if (!button) return;
        if (button.dataset.praWeb === 'device') {
          const phone = find('.pra-site').classList.toggle('pra-phone');
          button.textContent =
            button.dataset[phone ? 'desktop' : 'phone'];
          return;
        }
        checkedIn = button.dataset.praWeb === 'in';
        webSwitch.querySelectorAll('[aria-pressed]').forEach(other => {
          const on = other === button;
          other.classList.toggle('pra-on', on);
          other.setAttribute('aria-pressed', String(on));
        });
        update();
      });
    }

    form.addEventListener('input', update);
    form.addEventListener('change', event => {
      const box = event.target;
      // Show a screen that was just chosen.
      if (select && box.name === 'screen_key' && box.checked) {
        select.value = box.value;
      }
      update();
    });
    update();
    if (view) new ResizeObserver(update).observe(view);
    whenFontsLoad(document, update);
  };

  const initDialog = (document, dialog) => {
    dialog.removeAttribute('open');
    dialog.showModal();
    dialog.addEventListener('click', event => {
      if (event.target.closest('[data-pra-close]')) {
        event.preventDefault();
        dialog.close();
      }
    });

    const view = dialog.querySelector('[data-pra-preview]');
    if (!view) return;

    const data = view.dataset;
    const paint = () => draw(document, view, {
      title: data.title,
      highlight: data.highlight,
      text: data.text,
      accent: data.accent,
      mode: data.mode,
      at_top: Boolean(data.atTop),
      only: Boolean(data.only),
    });
    new ResizeObserver(paint).observe(view);
    paint();
    whenFontsLoad(document, paint);
  };

  const init = (document, clipboard) => {
    scalePreviews(document);

    const editor = document.querySelector('[data-pra-editor]');
    if (editor) initEditor(document, editor);
    document.querySelectorAll('dialog.pra-dialog[open]').forEach(dialog => {
      initDialog(document, dialog);
    });

    const fullscreen = document.querySelector('[data-pra-fullscreen]');
    const stage = document.querySelector('.pra-stage .pra-frame');
    if (fullscreen && stage?.requestFullscreen) {
      fullscreen.hidden = false;
      fullscreen.addEventListener('click', () => stage.requestFullscreen());
    }

    const address = document.querySelector('.pra-address');
    address?.addEventListener('focus', () => address.select());

    const copy = document.querySelector('[data-pra-copy]');
    if (copy && clipboard) {
      copy.hidden = false;
      copy.addEventListener('click', () => {
        clipboard.writeText(address.value).then(
          () => { copy.textContent = copy.dataset.copied; },
          () => { address.select(); }
        );
      });
    }
  };

  init(document, navigator.clipboard);
})();
