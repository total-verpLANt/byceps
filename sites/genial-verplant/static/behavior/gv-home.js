(() => {
  'use strict';

  const all = (selector, root = document) => [...root.querySelectorAll(selector)];
  const reduced = window.matchMedia('(prefers-reduced-motion: reduce)');
  const setIcon = (button, name) =>
    button.querySelector('use').setAttribute('href', `#gv-i-${name}`);

  // Arrow keys and horizontal swipes step through pictures.
  const steps = (element, move) => {
    element.addEventListener('keydown', (event) => {
      if (event.key === 'ArrowRight') move(1);
      if (event.key === 'ArrowLeft') move(-1);
    });
    let touch = null;
    element.addEventListener(
      'touchstart',
      (event) => {
        touch = event.touches.length === 1 ? event.touches[0] : null;
      },
      { passive: true }
    );
    element.addEventListener(
      'touchend',
      (event) => {
        if (!touch) return;
        const dx = event.changedTouches[0].clientX - touch.clientX;
        const dy = event.changedTouches[0].clientY - touch.clientY;
        if (Math.abs(dx) > 55 && Math.abs(dx) > 1.8 * Math.abs(dy)) {
          move(dx > 0 ? -1 : 1);
        }
        touch = null;
      },
      { passive: true }
    );
  };


  // hero slides

  const hero = document.querySelector('.gv-hero');
  const photos = hero ? all('.gv-photo img', hero) : [];
  if (photos.length > 1) {
    let index = 0;
    const at = (number) => (number + photos.length) % photos.length;
    const load = (photo) => {
      for (const element of [...all('source', photo.parentElement), photo]) {
        for (const name of ['srcset', 'src']) {
          const key = name === 'src' ? 'gvSrc' : 'gvSrcset';
          if (!element.dataset[key]) continue;
          element[name] = element.dataset[key];
          delete element.dataset[key];
        }
      }
    };
    const neighbours = () => [at(index + 1), at(index - 1)].forEach((k) => load(photos[k]));
    const slide = (move) => {
      index = at(index + move);
      const target = index;
      load(photos[target]);
      // Keep the old photo until the new one can be painted.
      const show = () => {
        if (index !== target) return;
        photos.forEach((photo, k) => photo.classList.toggle('gv-show', k === index));
        neighbours();
      };
      photos[target].decode().then(show, show);
      hero.querySelector('.gv-current').textContent = String(index + 1).padStart(2, '0');
      hero.querySelector('.gv-track b').style.transform = `translateX(${index * 100}%)`;
      hero.querySelector('.gv-caption').textContent =
        `${index + 1} von ${photos.length}. ${photos[index].dataset.gvCaption}`;
    };
    hero.querySelector('.gv-track b').style.width = `${100 / photos.length}%`;
    hero.querySelector('.gv-next').addEventListener('click', () => slide(1));
    hero.querySelector('.gv-prev').addEventListener('click', () => slide(-1));
    const arrows = hero.querySelector('.gv-arrows');
    for (const type of ['pointerenter', 'focusin']) {
      arrows.addEventListener(type, neighbours, { once: true });
    }
    arrows.hidden = false;
    steps(hero, slide);
  }


  // marquee and photo album

  const ribbon = document.querySelector('.gv-ribbon');
  const album = document.getElementById('gv-album');
  const run = ribbon && ribbon.querySelector('.gv-run');
  if (run && run.children.length && album) {
    const film = ribbon.querySelector('.gv-reel');
    const viewport = ribbon.querySelector('.gv-window');
    const motion = ribbon.querySelector('.gv-motion');
    const topics = [...run.children];
    let pos = 0;
    let period = 0;
    let last = 0;
    let frame = 0;
    let current = 0;
    let paused = reduced.matches;
    let over = false;
    let focused = false;
    let visible = false;
    let drag = null;
    let ignoreTap = false;

    const place = () => {
      if (!period) return;
      pos = ((pos % period) + period) % period;
      film.style.transform = `translate3d(${-pos}px,0,0)`;
    };

    // Repeat the run often enough to fill the window. Only the first one
    // holds tab stops.
    const size = () => {
      const width = run.getBoundingClientRect().width;
      if (!width) return;
      const fraction = period ? pos / period : 0;
      period = width;
      pos = period * fraction;
      const copies = 1 + Math.ceil(viewport.clientWidth / period);
      while (film.children.length > copies) film.lastElementChild.remove();
      while (film.children.length < copies) {
        const copy = document.createElement('div');
        copy.className = 'gv-run';
        copy.setAttribute('aria-hidden', 'true');
        for (const topic of topics) {
          const item = document.createElement('div');
          item.dataset.scene = topic.dataset.scene;
          item.append(...[...topic.childNodes].map((node) => node.cloneNode(true)));
          copy.append(item);
        }
        film.append(copy);
      }
      place();
    };

    const wind = (time) => {
      const dt = last ? Math.min(time - last, 70) : 0;
      last = time;
      pos += dt * (window.innerWidth < 740 ? 0.036 : 0.053);
      place();
      frame = window.requestAnimationFrame(wind);
    };

    const play = () => {
      const allowed =
        visible && !paused && !over && !drag && !focused && !album.open && !document.hidden;
      if (!allowed) {
        window.cancelAnimationFrame(frame);
        last = 0;
        frame = 0;
      } else if (!frame) {
        frame = window.requestAnimationFrame(wind);
      }
    };

    const mark = () => {
      const label = paused ? 'Laufband starten' : 'Laufband pausieren';
      motion.setAttribute('aria-label', label);
      motion.title = label;
      setIcon(motion, paused ? 'play' : 'pause');
      play();
    };

    motion.addEventListener('click', () => {
      paused = !paused;
      mark();
    });
    motion.hidden = false;
    reduced.addEventListener('change', () => {
      paused = reduced.matches;
      mark();
    });
    document.addEventListener('visibilitychange', play);
    const resize = new ResizeObserver(size);
    resize.observe(run);
    resize.observe(viewport);
    new IntersectionObserver((entries) => {
      visible = entries[0].isIntersecting;
      play();
    }).observe(viewport);

    viewport.addEventListener('pointerenter', (event) => {
      if (event.pointerType === 'mouse') {
        over = true;
        play();
      }
    });
    viewport.addEventListener('pointerleave', () => {
      over = false;
      play();
    });
    viewport.addEventListener('focusin', (event) => {
      if (!event.target.matches(':focus-visible')) return;
      focused = true;
      play();
      const left = event.target.offsetLeft;
      const width = event.target.offsetWidth;
      if (left < pos || left + width > pos + viewport.clientWidth) {
        pos = Math.max(0, left - (viewport.clientWidth - width) / 2);
        place();
      }
    });
    viewport.addEventListener('focusout', () => {
      focused = false;
      play();
    });
    viewport.addEventListener('pointerdown', (event) => {
      if (event.button !== 0 || !event.isPrimary) return;
      drag = { x: event.clientX, origin: pos };
      ignoreTap = false;
      play();
    });
    viewport.addEventListener('pointermove', (event) => {
      if (!drag || !event.isPrimary) return;
      const dx = event.clientX - drag.x;
      if (Math.abs(dx) > 7) {
        ignoreTap = true;
        viewport.setPointerCapture(event.pointerId);
      }
      if (ignoreTap) {
        pos = drag.origin - dx;
        place();
      }
    });
    const endDrag = () => {
      if (drag) {
        drag = null;
        play();
      }
    };
    window.addEventListener('pointerup', endDrag);
    window.addEventListener('pointercancel', endDrag);
    window.addEventListener('blur', endDrag);

    const show = (number) => {
      current = (number + topics.length) % topics.length;
      const topic = topics[current];
      const { gvSrc, gvAlt, gvNote, gvEvent } = topic.dataset;
      const shot = album.querySelector('.gv-shot');
      if (shot.getAttribute('src') !== gvSrc) shot.removeAttribute('src');
      shot.src = gvSrc;
      shot.alt = gvAlt;
      album.querySelector('h2').textContent = topic.textContent.trim();
      const eyebrow = album.querySelector('.gv-eyebrow');
      eyebrow.textContent = gvEvent ? `genial verpLANt #${gvEvent}` : '';
      eyebrow.hidden = !gvEvent;
      album.querySelector('.gv-note').textContent = gvNote;
      if (!album.open) {
        album.showModal();
        play();
      }
    };

    film.addEventListener('click', (event) => {
      const item = event.target.closest('[data-scene]');
      // A drag must not open the album; a keyboard click has no detail.
      if (!item || (ignoreTap && event.detail !== 0)) return;
      show(Number(item.dataset.scene));
    });
    album.querySelector('.gv-earlier').addEventListener('click', () => show(current - 1));
    album.querySelector('.gv-later').addEventListener('click', () => show(current + 1));
    album.querySelector('.gv-close').addEventListener('click', () => album.close());
    album.addEventListener('click', (event) => {
      if (event.target !== album) return;
      const box = album.getBoundingClientRect();
      if (
        event.clientX < box.left ||
        event.clientX > box.right ||
        event.clientY < box.top ||
        event.clientY > box.bottom
      ) {
        album.close();
      }
    });
    steps(album, (move) => show(current + move));
    album.addEventListener('close', () => {
      over = viewport.matches(':hover') && window.matchMedia('(hover: hover)').matches;
      play();
    });
    size();
    mark();
  }


  // seat meter: count up once when it comes into view

  for (const box of all('[data-gv-meter]')) {
    const taken = Number(box.dataset.gvTaken);
    const total = Number(box.dataset.gvTotal);
    const meter = box.querySelector('.gv-matrix');
    const lights = all('.gv-bank > i', box);
    const lit = lights.filter((led) => led.classList.contains('gv-on')).length;
    if (reduced.matches || !taken || !window.IntersectionObserver) continue;

    const texts = ['.gv-filled', '.gv-remaining', '.gv-percent'].map((selector) => {
      const element = box.querySelector(selector);
      return { element, final: element.textContent };
    });
    const [filled, remaining, percent] = texts.map((text) => text.element);
    let frame = 0;

    const light = (count, value) => {
      lights.forEach((led, n) => {
        led.classList.toggle('gv-on', n < count);
        led.classList.toggle('gv-now', count < lit && n < count && n >= count - 5);
      });
      const free = Math.max(total - value, 0);
      filled.textContent = String(value);
      remaining.textContent =
        free === 0 ? 'Kein Platz frei' : free === 1 ? '1 Platz frei' : `${free} Plätze frei`;
      percent.textContent =
        `${((value * 100) / total).toLocaleString('de-DE', { maximumFractionDigits: 1 })} %`;
    };

    const finish = () => {
      window.cancelAnimationFrame(frame);
      light(lit, taken);
      for (const text of texts) text.element.textContent = text.final;
    };

    const observer = new IntersectionObserver(
      (entries) => {
        if (!entries[0].isIntersecting) return;
        observer.disconnect();
        let begin;
        const step = (time) => {
          if (begin === undefined) begin = time;
          const p = Math.min(1, (time - begin) / 1550);
          const eased = 1 - Math.pow(1 - p, 2.1);
          if (p < 1) {
            light(Math.round(lit * eased), Math.round(taken * eased));
            frame = window.requestAnimationFrame(step);
          } else {
            finish();
          }
        };
        light(0, 0);
        frame = window.requestAnimationFrame(step);
      },
      { threshold: 0.4 }
    );
    observer.observe(meter);
    reduced.addEventListener('change', () => {
      if (reduced.matches) {
        observer.disconnect();
        finish();
      }
    });
  }


  // countdown: to the doors, then to the end, then the photo archive

  const clock = document.querySelector('.gv-count[data-starts]');
  if (clock) {
    const start = Date.parse(clock.dataset.starts);
    const end = Date.parse(clock.dataset.ends);
    const until = clock.closest('.gv-time').querySelector('.gv-until');
    const units = ['Tage', 'Stunden', 'Minuten', 'Sekunden'];
    let values = [];

    const build = () => {
      clock.textContent = '';
      values = units.map((unit, k) => {
        if (k) clock.append(document.createElement('i'));
        const cell = document.createElement('div');
        const value = document.createElement('b');
        const name = document.createElement('span');
        name.textContent = unit;
        cell.append(value, name);
        clock.append(cell);
        return value;
      });
    };

    const tick = () => {
      const now = Date.now();
      if (now >= end) {
        const link = document.createElement('a');
        link.className = 'gv-finish';
        link.href = '/galleries/';
        link.textContent = 'Zum Fotoarchiv';
        until.textContent = clock.dataset.gvTitle;
        clock.textContent = '';
        clock.classList.add('gv-done');
        clock.removeAttribute('aria-label');
        clock.removeAttribute('role');
        clock.append(link);
        return;
      }
      const left = Math.ceil(((now < start ? start : end) - now) / 1000);
      until.textContent = now < start ? 'Bis zum Einlass' : 'Bis zum Ende';
      const parts = [
        Math.floor(left / 86400),
        Math.floor(left / 3600) % 24,
        Math.floor(left / 60) % 60,
        left % 60,
      ];
      clock.setAttribute(
        'aria-label',
        `${parts[0]} Tage, ${parts[1]} Stunden, ${parts[2]} Minuten und ${parts[3]} Sekunden`
      );
      values.forEach((element, k) => {
        const text = String(parts[k]).padStart(2, '0');
        if (text !== element.textContent) element.textContent = text;
      });
      window.setTimeout(tick, 1005 - (Date.now() % 1000));
    };

    if (!Number.isNaN(start) && !Number.isNaN(end)) {
      if (Date.now() < end) build();
      tick();
    }
  }
})();
