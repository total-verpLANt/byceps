'use strict';

const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

const SOURCE = fs.readFileSync(path.join(
  __dirname, '../../sites/genial-verplant/static/behavior/gv-home.js'
), 'utf8');

function element() {
  return {
    dataset: {}, style: {}, hidden: false, textContent: '',
    addEventListener() {}
  };
}

// The hero with four photos; the numbers in `missing` cannot be loaded.
async function load(missing) {
  const decoded = [];
  const timers = [];
  const photos = [1, 2, 3, 4].map((number) => {
    const broken = missing.includes(number);
    const classes = new Set(number === 1 ? ['gv-show'] : []);
    return Object.assign(element(), {
      complete: true,
      naturalWidth: broken ? 0 : 100,
      parentElement: { querySelectorAll: () => [] },
      classList: {
        toggle: (name, on) => (on ? classes.add(name) : classes.delete(name)),
        contains: (name) => classes.has(name)
      },
      decode() {
        decoded.push(number);
        return broken ? Promise.reject(new Error('404')) : Promise.resolve();
      }
    });
  });
  const parts = {
    '.gv-arrows': Object.assign(element(), { hidden: true }),
    '.gv-caption': element(), '.gv-track b': element(),
    '.gv-current': element(), '.gv-num em': element(),
    '.gv-next': element(), '.gv-prev': element()
  };
  const hero = Object.assign(element(), {
    querySelector: (selector) => parts[selector],
    querySelectorAll: () => photos
  });

  vm.runInNewContext(SOURCE, {
    window: {
      gvMotion: { reduced: false },
      setTimeout: (callback) => timers.push(callback),
      clearTimeout: () => { timers.length = 0; }
    },
    document: {
      hidden: false,
      querySelector: (selector) => (selector === '.gv-hero' ? hero : null),
      querySelectorAll: () => [],
      getElementById: () => null,
      addEventListener() {}
    }
  });
  for (let turn = 0; turn < 20; turn += 1) {
    await new Promise((resolve) => setImmediate(resolve));
  }

  return {
    shown: photos.findIndex((p) => p.classList.contains('gv-show')) + 1,
    arrows: !parts['.gv-arrows'].hidden,
    total: parts['.gv-num em'].textContent,
    rotating: timers.length > 0,
    decoded
  };
}

test('the hero passes over two missing first photos', async () => {
  const hero = await load([1, 2]);

  assert.equal(hero.shown, 3);
  assert.equal(hero.total, '02');
  assert.equal(hero.arrows, true);
  assert.equal(hero.rotating, true);
});

test('the hero finds the only photo that is left', async () => {
  const hero = await load([1, 2, 3]);

  assert.equal(hero.shown, 4);
  assert.equal(hero.arrows, false);
  assert.equal(hero.rotating, false);
});

test('without any photo the hero tries each one once and rests', async () => {
  const hero = await load([1, 2, 3, 4]);

  assert.equal(hero.shown, 1);
  assert.equal(hero.arrows, false);
  assert.equal(hero.rotating, false);
  assert.deepEqual(hero.decoded, [2, 3, 4]);
});

const TICKET_WORDS = {
  gvFreeNone: 'Alle verkauft',
  gvFreeOne: '%d noch verfügbar',
  gvFreeMany: '%d noch verfügbar'
};
const SEAT_WORDS = {
  gvFreeNone: 'Kein Platz frei',
  gvFreeOne: '%d Platz frei',
  gvFreeMany: '%d Plätze frei'
};

// A seat meter of 4 places, rendered in its final state.
function loadMeter({
  percentage, taken = 3, words = TICKET_WORDS,
  rest = '1 noch verfügbar'
}) {
  const frames = [];
  let observe;
  const parts = {
    '.gv-filled': Object.assign(element(), { textContent: String(taken) }),
    '.gv-remaining': Object.assign(element(), { textContent: rest }),
    '.gv-matrix': element()
  };
  if (percentage) {
    parts['.gv-percent'] = Object.assign(element(), { textContent: '75 %' });
  }
  const lights = [0, 1, 2, 3].map((n) => n < taken).map((on) => {
    const classes = new Set(on ? ['gv-on'] : []);
    return {
      classList: {
        toggle: (name, force) =>
          (force ? classes.add(name) : classes.delete(name)),
        contains: (name) => classes.has(name)
      }
    };
  });
  const box = Object.assign(element(), {
    dataset: { gvTaken: String(taken), gvTotal: '4', ...words },
    querySelector: (selector) => parts[selector] || null,
    querySelectorAll: () => lights
  });
  class IntersectionObserver {
    constructor(callback) {
      observe = () => callback([{ isIntersecting: true }]);
    }
    observe() {}
    disconnect() {}
  }

  vm.runInNewContext(SOURCE, {
    IntersectionObserver,
    window: {
      gvMotion: { reduced: false },
      IntersectionObserver,
      requestAnimationFrame: (callback) => frames.push(callback),
      cancelAnimationFrame() {}
    },
    document: {
      querySelector: () => null,
      querySelectorAll: (selector) =>
        (selector === '[data-gv-meter]' ? [box] : []),
      getElementById: () => null,
      addEventListener() {}
    }
  });

  const texts = () => Object.fromEntries(
    Object.entries(parts)
      .filter(([selector]) => selector !== '.gv-matrix')
      .map(([selector, part]) => [selector.slice(4), part.textContent])
  );
  return {
    texts,
    lit: () => lights.filter((led) => led.classList.contains('gv-on')).length,
    enter: () => observe(),
    frame: (time) => frames.shift()(time),
    pending: () => frames.length
  };
}

test('the seat meter counts up without a percentage', () => {
  const meter = loadMeter({ percentage: false });

  meter.enter();
  assert.deepEqual(meter.texts(), {
    filled: '0', remaining: '4 noch verfügbar'
  });
  meter.frame(0);
  meter.frame(775);
  assert.deepEqual(meter.texts(), {
    filled: '2', remaining: '2 noch verfügbar'
  });
  meter.frame(1550);

  assert.deepEqual(meter.texts(), {
    filled: '3', remaining: '1 noch verfügbar'
  });
  assert.equal(meter.lit(), 3);
  assert.equal(meter.pending(), 0);
});

test('the seat meter counts the percentage up where there is one', () => {
  const meter = loadMeter({ percentage: true });

  meter.enter();
  assert.equal(meter.texts().percent, '0 %');
  meter.frame(0);
  meter.frame(775);
  assert.equal(meter.texts().percent, '50 %');
  meter.frame(1550);

  assert.equal(meter.texts().percent, '75 %');
});

// The free places as worded at the start, at 3 of 4, at 4 of 4 and at the end.
function countUp(options) {
  const meter = loadMeter({ percentage: true, taken: 4, ...options });
  const seen = [];
  const read = () => seen.push(meter.texts().remaining);

  meter.enter();
  read();
  meter.frame(0);
  meter.frame(775);
  read();
  meter.frame(1549);
  read();
  meter.frame(1550);
  read();
  assert.equal(meter.texts().filled, '4');
  return seen;
}

test('the seat meter counts with the words of the seating plan', () => {
  const seen = countUp({ words: SEAT_WORDS, rest: 'Kein Platz frei' });

  assert.deepEqual(seen, [
    '4 Plätze frei', '1 Platz frei', 'Kein Platz frei', 'Kein Platz frei'
  ]);
});

test('the seat meter counts with the words of the ticket sale', () => {
  const seen = countUp({ words: TICKET_WORDS, rest: 'Alle verkauft' });

  assert.deepEqual(seen, [
    '4 noch verfügbar', '1 noch verfügbar', 'Alle verkauft', 'Alle verkauft'
  ]);
});

test('a seat meter without words keeps the rendered text', () => {
  const seen = countUp({ words: {}, rest: 'Kein Platz frei' });

  assert.deepEqual(seen, Array(4).fill('Kein Platz frei'));
});
