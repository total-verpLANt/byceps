'use strict';

(() => {
  let opener = null;

  const closeMenus = keep => {
    document.querySelectorAll('details.mce-menu[open]').forEach(menu => {
      if (!menu.contains(keep)) menu.open = false;
    });
  };

  // A new element, as a changed `src` would add a step to the browser history.
  const loadFrame = (frame, src, classes) => {
    const next = frame.cloneNode();
    next.className = classes;
    next.setAttribute('src', src);
    frame.replaceWith(next);
  };

  const isFormatClass = name => name.startsWith('mce-frame-');

  const fillZoom = dialog => {
    const source = document.getElementById('mce-frame');
    const zoom = dialog.querySelector('[data-mce-zoom-frame]');
    if (!source || !zoom) return;

    const classes = [
      ...[...zoom.classList].filter(name => !isFormatClass(name)),
      ...[...source.classList].filter(isFormatClass),
    ];
    loadFrame(zoom, source.getAttribute('src'), classes.join(' '));
  };

  document.querySelectorAll('.mca-dialog[id]').forEach(dialog => {
    dialog.addEventListener('close', () => opener?.focus());

    // Make a dialog that the server rendered open modal.
    if (dialog.open) {
      opener = document.querySelector(
        dialog.dataset.mcaFocus || `[data-mca-open="${dialog.id}"]`
      );
      // Else Chromium moves the focus to the target of the hash once loaded.
      const target = document.getElementById(location.hash.slice(1));
      if (target?.contains(dialog)) {
        history.replaceState(null, '', location.pathname + location.search);
      }
      dialog.removeAttribute('open');
      dialog.showModal();

      // Else a reload opens the dialog again, and the link to this form, which
      // may differ by its hash only, loads nothing.
      const back = dialog.querySelector('a[data-mca-back], a[data-mca-close]');
      if (back) {
        dialog.addEventListener('close', () => {
          history.replaceState(null, '', back.href);
        });
      }
    }
  });

  document.addEventListener('click', event => {
    closeMenus(event.target);

    const openLink = event.target.closest('[data-mca-open]');
    const dialog = openLink && document.getElementById(openLink.dataset.mcaOpen);
    if (dialog) {
      event.preventDefault();
      opener = openLink;
      if (openLink.hasAttribute('data-mce-zoom')) fillZoom(dialog);
      dialog.showModal();
      return;
    }

    const closeLink = event.target.closest('[data-mca-close]');
    if (closeLink) {
      event.preventDefault();
      closeLink.closest('dialog').close();
    }
  });

  document.addEventListener('keydown', event => {
    const menu = document.querySelector('details.mce-menu[open]');
    if (event.key !== 'Escape' || !menu) return;

    event.preventDefault();
    menu.open = false;
    menu.querySelector('summary').focus();
  });

  // Without JavaScript the button stays hidden and the field is copied by hand.
  document.querySelectorAll('[data-mca-copy]').forEach(button => {
    const field = document.getElementById(button.dataset.mcaCopy);
    const label = button.querySelector('[aria-live]');
    const text = label.textContent;
    let timer = null;

    button.hidden = false;
    button.addEventListener('click', async () => {
      field.select();
      try {
        await navigator.clipboard.writeText(field.value);
      } catch {
        return; // No clipboard access, so the text stays selected.
      }

      label.textContent = button.dataset.mcaCopied;
      clearTimeout(timer);
      timer = setTimeout(() => (label.textContent = text), 2000);
    });
  });

  document.querySelectorAll('[data-mca-autosubmit]').forEach(select => {
    select.addEventListener('change', () => select.form.requestSubmit());
  });

  document.querySelectorAll('[data-mce-view]').forEach(select => {
    select.addEventListener('change', () => {
      const src = select.selectedOptions[0].dataset.src;
      const frame = document.getElementById('mce-frame');
      if (frame) {
        loadFrame(frame, src, `mce-frame mce-frame-${select.value}`);
      }
      document.querySelectorAll('[data-mce-poster-note]').forEach(note => {
        note.hidden = select.value !== 'poster';
      });
      document.querySelectorAll('[data-mce-zoom]').forEach(link => {
        link.setAttribute('href', src);
      });
    });
  });

  // The browser may forbid the storage; the sections then just start open.
  const withStorage = action => {
    try {
      return action(window.sessionStorage);
    } catch {
      return null;
    }
  };

  const collapsibles = [...document.querySelectorAll('[data-mce-collapse]')]
    .map(button => ({
      button,
      block: document.getElementById(button.dataset.mceCollapse),
      key: `mce-closed-${button.dataset.mceCollapse}`,
    }))
    .filter(({ block }) => block);

  const setClosed = ({ button, block, key }, closed) => {
    block.hidden = closed;
    button.setAttribute('aria-expanded', String(!closed));
    withStorage(storage =>
      closed ? storage.setItem(key, '1') : storage.removeItem(key)
    );
  };

  const hashTarget = () => document.getElementById(location.hash.slice(1));

  const openHashTarget = () => {
    const target = hashTarget();
    collapsibles
      .filter(({ block }) => block.contains(target))
      .forEach(entry => setClosed(entry, false));
    return target;
  };

  collapsibles.forEach(entry => {
    entry.button.hidden = false;
    entry.button.addEventListener('click', () => {
      setClosed(entry, !entry.block.hidden);
    });
    if (withStorage(storage => storage.getItem(entry.key))) {
      setClosed(entry, true);
    }
  });

  // Only a dialog of the server has set the opener yet; show it behind that.
  if (opener) {
    collapsibles
      .filter(({ block }) => block.contains(opener))
      .forEach(entry => setClosed(entry, false));
    opener.scrollIntoView({ block: 'center' });
  }

  // Closing sections moves the page, so go to the target of the hash again.
  if (collapsibles.length) {
    openHashTarget()?.scrollIntoView();
    window.addEventListener('hashchange', () => {
      openHashTarget()?.scrollIntoView();
    });
  }

  // Dragging with the mouse; the menu of the grip is the other way to move.
  document.querySelectorAll('[data-mce-sortable]').forEach(list => {
    let dragged = null;
    let drop = null;

    const itemAt = node => {
      const element = node.nodeType === Node.ELEMENT_NODE ? node : node.parentNode;
      return element.closest('.mce-item');
    };

    const clearDropLine = () => {
      drop?.item.classList.remove('mce-drop-before', 'mce-drop-after');
      drop = null;
    };

    list.querySelectorAll('.mce-grip').forEach(grip => {
      grip.draggable = true;
    });

    list.addEventListener('dragstart', event => {
      const item = itemAt(event.target);
      if (!item || !event.target.closest?.('.mce-grip')) return;

      dragged = item;
      closeMenus(null);
      const box = item.getBoundingClientRect();
      event.dataTransfer.effectAllowed = 'move';
      event.dataTransfer.setData('text/plain', item.id); // Firefox needs data.
      event.dataTransfer.setDragImage(
        item,
        event.clientX - box.left,
        event.clientY - box.top
      );
    });

    list.addEventListener('dragover', event => {
      if (!dragged) return;

      const item = itemAt(event.target);
      if (item) {
        clearDropLine();
        if (item === dragged) return;

        const box = item.getBoundingClientRect();
        const after = event.clientY > box.top + box.height / 2;
        item.classList.add(after ? 'mce-drop-after' : 'mce-drop-before');
        drop = { item, after };
      }
      if (drop) event.preventDefault();
    });

    list.addEventListener('dragleave', event => {
      if (!list.contains(event.relatedTarget)) clearDropLine();
    });

    list.addEventListener('drop', event => {
      if (!dragged || !drop) return;

      event.preventDefault();
      const items = [...list.children].filter(el => el.matches('.mce-item'));
      const others = items.filter(item => item !== dragged);
      // The index counts without the dragged entry.
      const position = others.indexOf(drop.item) + (drop.after ? 1 : 0);
      if (position === items.indexOf(dragged)) return;

      const form = document.createElement('form');
      form.method = 'post';
      form.action = dragged.dataset.mcePositionUrl;
      const field = document.createElement('input');
      field.type = 'hidden';
      field.name = 'position';
      field.value = position;
      form.append(field);
      document.body.append(form);
      form.submit();
    });

    list.addEventListener('dragend', () => {
      clearDropLine();
      dragged = null;
    });
  });
})();
