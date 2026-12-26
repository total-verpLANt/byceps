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
