/* Seat search and zoom for the hall plan. */
(() => {
  const pane = document.querySelector('.gv-pan');
  const area = pane && pane.querySelector('.area');
  if (!area) {
    return;
  }

  const MIN = 0.4;
  const MAX = 2.5;
  const STEP = 1.25;
  const seats = Array.from(area.querySelectorAll('.seat-with-tooltip'));
  for (const seat of seats) {
    if (seat.dataset.blocked === 'true') {
      seat.setAttribute('role', 'img');
      seat.setAttribute('aria-label', 'Platz ' + seat.dataset.label + ' · gesperrt');
    }
  }

  const controls = document.querySelector('.gv-zoom');
  const level = controls.querySelector('.gv-zoom-level');
  const areaWidth = parseFloat(area.style.width) || area.offsetWidth;
  const areaHeight = parseFloat(area.style.height) || area.offsetHeight;
  let zoom = 1;
  let base = 1;
  let boxHeight = 0;

  const clamp = value => Math.min(MAX, Math.max(MIN, value));

  /* The image has blank space above and below the seats; fit the seats. */
  const MARGIN = 24;
  const tops = seats.map(seat => parseFloat(seat.style.top));
  const seatSize = seats.length ? seats[0].querySelector('.seat').offsetHeight : 0;
  const first = seats.length ? Math.max(0, Math.min(...tops) - MARGIN) : 0;
  const last = seats.length
    ? Math.min(areaHeight, Math.max(...tops) + seatSize + MARGIN)
    : areaHeight;

  const px = (style, name) => parseFloat(style[name]) || 0;

  const borders = () => {
    const style = getComputedStyle(pane);
    return px(style, 'borderTopWidth') + px(style, 'borderBottomWidth');
  };

  const fit = () => {
    const style = getComputedStyle(pane);
    const width = pane.clientWidth
      - px(style, 'paddingLeft') - px(style, 'paddingRight');
    const height = boxHeight - borders();
    const scale = Math.min(1, width / areaWidth,
      height > 0 ? height / (last - first) : 1);
    return Math.floor(scale * 1000) / 1000;
  };

  /* The image point shown in the middle of the pane. */
  const middle = () => {
    const image = area.getBoundingClientRect();
    const box = pane.getBoundingClientRect();
    return {
      x: (box.left + box.width / 2 - image.left) / zoom,
      y: (box.top + box.height / 2 - image.top) / zoom,
    };
  };

  const centre = point => {
    const image = area.getBoundingClientRect();
    const box = pane.getBoundingClientRect();
    pane.scrollLeft += image.left + point.x * zoom - box.left - box.width / 2;
    pane.scrollTop += image.top + point.y * zoom - box.top - box.height / 2;
  };

  const apply = value => {
    zoom = clamp(value);
    area.style.zoom = zoom;
    area.style.setProperty('--gv-zoom', zoom);
    level.textContent = Math.round(zoom / base * 100) + ' %';
    /* Hide scrollbars only while every seat row is inside the pane. */
    pane.classList.toggle('gv-fitted', zoom <= base
      && (last - first) * zoom <= boxHeight - borders() + 1);
  };

  /* The fitted size reads as 100 %. */
  const reset = () => {
    pane.classList.add('gv-fitted');
    base = clamp(fit());
    apply(base);
    centre({x: areaWidth / 2, y: (first + last) / 2});
  };

  /* The pane keeps one height, so zooming only changes the image. */
  const size = () => {
    const limit = px(getComputedStyle(pane), 'maxHeight');
    const top = pane.getBoundingClientRect().top + window.scrollY;
    /* Stacked layouts start the plan too far down to fit the first screen. */
    const stacked = top >= window.innerHeight / 2;
    boxHeight = stacked ? limit : Math.min(limit, window.innerHeight - top - 16);
    if (stacked) {
      boxHeight = Math.min(limit, (last - first) * clamp(fit()) + borders());
    }
    /* A low window scrolls the page rather than cutting seats off. */
    boxHeight = Math.max(boxHeight,
      Math.min(limit, (last - first) * MIN + borders()));
    pane.style.height = boxHeight + 'px';
  };

  const reveal = seat => seat.scrollIntoView({block: 'center', inline: 'center'});

  controls.addEventListener('click', event => {
    const button = event.target.closest('[data-gv-zoom]');
    if (!button) {
      return;
    }
    const action = button.dataset.gvZoom;
    if (action === 'fit') {
      size();
      reset();
    } else {
      const point = middle();
      apply(action === 'in' ? zoom * STEP : zoom / STEP);
      centre(point);
    }
  });
  controls.hidden = false;

  /* Turn a tooltip around when the pane would clip it. */
  area.addEventListener('mouseover', event => {
    const seat = event.target.closest('.seat-with-tooltip');
    if (!seat) {
      return;
    }
    seat.classList.remove('gv-below', 'gv-left');
    const tooltip = seat.querySelector('.seat-tooltip:last-child');
    if (!tooltip) {
      return;
    }
    if (seat.dataset.blocked === 'true') {
      tooltip.querySelector('.seat-label').append(' · Gesperrt');
    }
    const tip = tooltip.getBoundingClientRect();
    const box = pane.getBoundingClientRect();
    seat.classList.toggle('gv-below', tip.top < box.top + pane.clientTop);
    seat.classList.toggle(
      'gv-left', tip.right > box.left + pane.clientLeft + pane.clientWidth);
  });

  size();
  reset();

  const target = seats.find(seat => '#' + seat.id === location.hash);
  if (target) {
    reveal(target);
  }

  const form = document.getElementById('gv-seat-search');
  const input = document.getElementById('gv-seat-query');
  const result = document.getElementById('gv-seat-result');
  if (!form || seats.length === 0) {
    return;
  }

  const sample = seats.find(seat => seat.dataset.label);
  if (sample) {
    input.placeholder = 'z. B. ' + sample.dataset.label;
  }

  const normalize = text => text.trim().toLocaleLowerCase('de');

  const find = query => {
    const labels = seats.map(seat => normalize(seat.dataset.label || ''));
    let index = labels.indexOf(query);
    if (index < 0) {
      index = labels.findIndex(label => label.startsWith(query));
    }
    if (index < 0) {
      index = labels.findIndex(label => label.includes(query));
    }
    return seats[index];
  };

  const unmark = () => seats.forEach(seat => seat.classList.remove('gv-found'));

  form.addEventListener('submit', event => {
    event.preventDefault();
    unmark();
    const query = normalize(input.value);
    if (!query) {
      result.textContent = '';
      return;
    }
    const seat = find(query);
    if (!seat) {
      result.textContent = 'Kein Platz gefunden.';
      return;
    }
    seat.classList.add('gv-found');
    reveal(seat);
    const taken = seat.querySelector('.seat').classList.contains('seat--occupied');
    const status = seat.dataset.blocked === 'true' ? 'gesperrt' : taken ? 'belegt' : 'frei';
    const parts = ['Platz ' + seat.dataset.label, status];
    if (seat.dataset.occupierName !== undefined) {
      parts.push(seat.dataset.occupierName);
    }
    result.textContent = parts.join(' · ');
  });

  input.addEventListener('input', () => {
    if (!input.value) {
      unmark();
      result.textContent = '';
    }
  });
  form.hidden = false;
})();
