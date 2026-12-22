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
  const controls = document.querySelector('.gv-zoom');
  const level = controls.querySelector('.gv-zoom-level');
  const areaWidth = parseFloat(area.style.width) || area.offsetWidth;
  let zoom = 1;

  const clamp = value => Math.min(MAX, Math.max(MIN, value));

  const fit = () => {
    const style = getComputedStyle(pane);
    const room = pane.clientWidth
      - parseFloat(style.paddingLeft) - parseFloat(style.paddingRight);
    return Math.min(1, room / areaWidth);
  };

  const apply = value => {
    zoom = clamp(value);
    area.style.zoom = zoom;
    area.style.setProperty('--gv-zoom', zoom);
    level.textContent = Math.round(zoom * 100) + ' %';
  };

  const reveal = seat => seat.scrollIntoView({block: 'center', inline: 'center'});

  controls.addEventListener('click', event => {
    const button = event.target.closest('[data-gv-zoom]');
    if (!button) {
      return;
    }
    const action = button.dataset.gvZoom;
    apply(action === 'fit' ? fit() : action === 'in' ? zoom * STEP : zoom / STEP);
  });
  controls.hidden = false;

  /* Below this size seats are too small to hit, so the pane scrolls instead. */
  apply(Math.max(0.6, fit()));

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
    const parts = ['Platz ' + seat.dataset.label, taken ? 'belegt' : 'frei'];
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
