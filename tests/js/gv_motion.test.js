'use strict';

const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

const SOURCE = fs.readFileSync(path.join(
  __dirname, '../../sites/genial-verplant/static/behavior/gv-site.js'
), 'utf8');

const FALLBACK = '/images/news-eule.webp';
const PARTY = {
  partyTitle: 'LAN',
  starts: '2027-03-05T16:00:00Z',
  ends: '2027-03-07T09:00:00Z'
};

function element(dataset = {}) {
  const classes = new Set();
  return {
    dataset, attributes: {}, listeners: {}, hidden: false, tagName: 'BUTTON',
    classList: {
      add: (name) => classes.add(name),
      remove: (name) => classes.delete(name),
      contains: (name) => classes.has(name)
    },
    setAttribute(key, value) { this.attributes[key] = value; },
    getAttribute(key) { return this.attributes[key] ?? null; },
    removeAttribute(key) { delete this.attributes[key]; },
    addEventListener(type, listener) { this.listeners[type] = listener; },
    removeEventListener(type) { delete this.listeners[type]; }
  };
}

function image({ src = '/photo.webp', complete = false, width = 0,
                 height = 0 } = {}) {
  const box = element();
  const link = element();
  const img = element({ newsFallback: FALLBACK });
  Object.assign(img, {
    attributes: { src, srcset: 'a 1x', sizes: '50vw' },
    alt: 'Stuhl', complete, naturalWidth: width, naturalHeight: height,
    closest: (selector) => ({ figure: box, a: link })[selector] || null
  });
  Object.defineProperty(img, 'src', {
    set(value) { this.attributes.src = value; }
  });
  return { img, box, link };
}

function load({ system = false, calendars = [], images = [],
                body = PARTY } = {}) {
  const media = {
    matches: system, listeners: {},
    addEventListener(type, listener) { this.listeners[type] = listener; }
  };
  const events = [];
  const downloads = [];
  const found = {
    '[data-gv-ics]': calendars,
    'img[data-news-fallback]': images
  };
  const window = {
    location: { hostname: 'lan.example', pathname: '/' },
    addEventListener() {},
    matchMedia: () => media
  };

  vm.runInNewContext(SOURCE, {
    window,
    document: {
      getElementById: () => null,
      body: { dataset: body },
      querySelector: () => null,
      querySelectorAll: (selector) => found[selector] || [],
      createElement: () => {
        const link = { click() { downloads.push(link); } };
        return link;
      },
      addEventListener() {},
      dispatchEvent: (event) => events.push(event)
    },
    CustomEvent: class {
      constructor(type, options) {
        this.type = type;
        this.detail = options.detail;
      }
    }
  });

  const change = (matches) => {
    media.matches = matches;
    media.listeners.change();
  };
  return {
    motion: window.gvMotion, events, change, downloads
  };
}

function calendarFile(button, options = {}) {
  const page = load({ calendars: [button], ...options });
  button.listeners.click();
  return decodeURIComponent(page.downloads[0].href.split(',')[1]);
}

test('follows the system setting', () => {
  const page = load({ system: true });
  assert.equal(page.motion.reduced, true);
  assert.equal(page.events.length, 0);

  page.change(false);
  assert.equal(page.motion.reduced, false);
  assert.deepEqual(
    page.events.map((event) => [event.type, event.detail.reduced]),
    [['gv:motion', false]]
  );
});

test('a button with its own data does not use the party data', () => {
  const file = calendarFile(element({
    gvIcs: '', gvTitle: 'Gaming Night',
    gvStarts: '2027-04-09T18:00:00+02:00',
    gvEnds: '2027-04-10T09:00:00+02:00', gvUid: 'gn-2027@total-verplant.de'
  }));
  assert.match(file, /\r\nDTSTART:20270409T160000Z\r\n/);
  assert.match(file, /\r\nDTEND:20270410T070000Z\r\n/);
  assert.match(file, /\r\nSUMMARY:Gaming Night\r\n/);
  assert.match(file, /\r\nUID:gn-2027@total-verplant.de\r\n/);
});

test('an own start without an end borrows none from the party', () => {
  const file = calendarFile(element({
    gvStarts: '2027-04-09T18:00:00+02:00'
  }));
  assert.doesNotMatch(file, /DTEND/);
  assert.match(file, /\r\nSUMMARY:LAN\r\n/);
});

test('a plain button uses the party data', () => {
  const file = calendarFile(element({ gvIcs: '' }));
  assert.match(file, /\r\nDTSTART:20270305T160000Z\r\n/);
  assert.match(file, /\r\nDTEND:20270307T090000Z\r\n/);
  assert.match(file, /\r\nUID:20270305T160000Z@lan.example\r\n/);
});

test('a button is hidden only if neither source has data', () => {
  const plain = element({ gvIcs: '' });
  const own = element({
    gvTitle: 'Gaming Night', gvStarts: '2027-04-09T18:00:00+02:00'
  });
  load({ calendars: [plain, own], body: {} });
  assert.equal(plain.hidden, true);
  assert.equal(own.hidden, false);
});

test('a missing picture shows the fallback, a broken fallback none', () => {
  const { img, box, link } = image();
  load({ images: [img] });
  img.listeners.error();
  assert.equal(img.attributes.src, FALLBACK);
  assert.equal(img.attributes.srcset, undefined);
  assert.equal(img.attributes.sizes, undefined);
  assert.equal(img.alt, '');
  assert.equal(box.classList.contains('is-fallback'), true);
  assert.equal(box.hidden, false);

  img.listeners.error();
  assert.equal(box.hidden, true);
  assert.equal(link.classList.contains('is-textonly'), true);
  assert.equal(img.listeners.error, undefined);
});

test('a picture that failed before the script ran is replaced', () => {
  const { img } = image({ complete: true });
  load({ images: [img] });
  assert.equal(img.attributes.src, FALLBACK);
});

test('portraits become posters, the fallback owl does not', () => {
  const tall = image({ complete: true, width: 600, height: 900 });
  const late = image();
  const wide = image({ complete: true, width: 900, height: 600 });
  const owl = image({
    src: FALLBACK, complete: true, width: 600, height: 900
  });
  load({ images: [tall.img, late.img, wide.img, owl.img] });
  Object.assign(late.img, { naturalWidth: 600, naturalHeight: 900 });
  late.img.listeners.load();

  assert.equal(tall.box.classList.contains('is-poster'), true);
  assert.equal(late.box.classList.contains('is-poster'), true);
  assert.equal(wide.box.classList.contains('is-poster'), false);
  assert.equal(owl.box.classList.contains('is-poster'), false);
});
