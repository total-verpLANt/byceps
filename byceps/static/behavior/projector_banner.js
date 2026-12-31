/*
 * Messages on a screen: banner, fullscreen, or in rotation with the content.
 *
 * Ask for the messages again and again. A failed answer keeps them, but at
 * most two minutes. A banner takes its own row and the content shrinks.
 * Does nothing if the address has `embedded=1`.
 *
 * Node: `module.exports`. Browser: the global `ProjectorBanner`.
 */
(function () {
  'use strict';

  var POLL_MS = 15000;
  var TIMEOUT_MS = 10000;
  var TICK_MS = 1000;
  var OFFLINE_MS = 120000;
  var DEFAULT_SECONDS = 15;
  var MIN_ZOOM = 0.3;
  var READABLE_ZOOM = 0.62;

  /*
   * What to show in that turn: `{full: true, message, index, count}` replaces
   * the content (no `message`: the pause picture), else `{full: false,
   * message}` is the banner beside the content, if any.
   */
  function chooseOutput(messages, turn, announcementsOnly) {
    function full(list, index) {
      return {
        full: true,
        message: list[index] || null,
        index: index,
        count: list.length,
      };
    }
    function inMode(mode) {
      return messages.filter(function (message) {
        return message.mode === mode;
      });
    }

    if (announcementsOnly) {
      return full(messages, messages.length ? turn % messages.length : 0);
    }
    var fullscreen = inMode('fullscreen');
    if (fullscreen.length) {
      return full(fullscreen, turn % fullscreen.length);
    }
    var rotation = inMode('rotation');
    var cycle = rotation.length + 1;
    if (turn % cycle) {
      return full(rotation, (turn % cycle) - 1);
    }
    var banners = inMode('banner');
    var banner = banners[(turn / cycle) % banners.length];
    return { full: false, message: banner || null };
  }

  function element(document, tag, className, text) {
    var node = document.createElement(tag);
    node.className = className;
    if (text !== undefined) {
      node.textContent = text;
    }
    return node;
  }

  function renderBanner(document, message) {
    var band = element(
      document,
      'div',
      'pb-band pb-' + message.accent + (message.at_top ? ' pb-top' : '')
    );
    band.appendChild(element(document, 'b', 'pb-title', message.title));
    if (message.highlight) {
      band.appendChild(
        element(document, 'strong', 'pb-highlight', message.highlight)
      );
    }
    band.appendChild(element(document, 'span', 'pb-text', message.text));
    return band;
  }

  /*
   * `texts`: `brand`, `label`, `count` with `{number}`/`{total}`, `pause`.
   * A page may bring the brand mark as `<template data-projector-brand>`;
   * its `[data-projector-name]` is the name on the pause picture.
   */
  function renderSlide(document, message, index, count, texts) {
    var slide = element(
      document,
      'div',
      'pb-slide pb-' + (message ? message.accent : 'orange')
    );
    var template = document.querySelector('template[data-projector-brand]');
    var mark = template && template.content;
    var name = mark && mark.querySelector('[data-projector-name]');
    var mast = element(document, 'div', 'pb-mast');
    var brand = element(document, 'div', 'pb-brand');
    if (mark) {
      brand.appendChild(mark.cloneNode(true));
    } else {
      brand.textContent = texts.brand;
    }
    mast.appendChild(brand);
    mast.appendChild(element(document, 'div', 'pb-label', texts.label));

    var copy = element(document, 'div', 'pb-copy');
    if (message) {
      copy.appendChild(element(document, 'h3', 'pb-title', message.title));
      if (message.highlight) {
        copy.appendChild(
          element(document, 'h4', 'pb-highlight', message.highlight)
        );
      }
      copy.appendChild(element(document, 'p', 'pb-text', message.text));
    } else {
      var pauseName = name ? name.textContent : texts.brand;
      copy.appendChild(element(document, 'h4', 'pb-highlight', pauseName));
    }

    var foot = message
      ? texts.count.replace('{number}', index + 1).replace('{total}', count)
      : texts.pause;

    slide.appendChild(mast);
    slide.appendChild(copy);
    slide.appendChild(element(document, 'div', 'pb-foot', foot));
    return slide;
  }

  /*
   * Shrink the text of a banner or slide until it fits. Return `false` if it
   * had to become too small to read.
   */
  function fitText(node) {
    var box = node.querySelector('.pb-copy') || node;
    var zoom = 1;
    var fits;
    for (;;) {
      box.style.setProperty('--pb-z', String(zoom));
      fits =
        box.scrollHeight <= box.clientHeight + 1 &&
        box.scrollWidth <= box.clientWidth + 1;
      if (fits || zoom <= MIN_ZOOM) {
        break;
      }
      zoom = Math.round((zoom - 0.04) * 100) / 100;
    }
    return fits && zoom >= READABLE_ZOOM;
  }

  function isUsable(response, payload) {
    if (response.status !== 200 || response.redirected) {
      return false;
    }
    var type = response.headers.get('Content-Type') || '';
    return (
      type.indexOf('application/json') === 0 &&
      Boolean(payload) &&
      Array.isArray(payload.messages)
    );
  }

  function browserEnv() {
    return {
      fetch: function (url, options) {
        return window.fetch(url, options);
      },
      setTimeout: function (callback, ms) {
        return window.setTimeout(callback, ms);
      },
      clearTimeout: function (id) {
        window.clearTimeout(id);
      },
      now: function () {
        return window.performance.now();
      },
      AbortController: window.AbortController,
      search: window.location.search,
      height: function () {
        return window.innerHeight;
      },
      onResize: function (callback) {
        window.addEventListener('resize', callback);
        if (document.fonts) {
          document.fonts.ready.then(callback);
        }
      },
    };
  }

  function init(document, env) {
    var frame = document.querySelector('[data-projector-banner]');
    if (!frame) {
      return;
    }
    env = env || browserEnv();
    if (/[?&]embedded=1(&|$)/.test(env.search)) {
      return;
    }

    var url = frame.getAttribute('data-messages-url');
    var only = frame.getAttribute('data-announcements-only') !== null;
    var texts = {
      brand: frame.getAttribute('data-brand'),
      label: frame.getAttribute('data-label'),
      count: frame.getAttribute('data-count'),
      pause: frame.getAttribute('data-pause'),
    };
    var page = document.documentElement;
    var messages = [];
    var answeredAt = 0;
    var turn = 0;
    var turnEnds = 0;
    var output = null;
    var shown = null;

    // Make room beside the content, or give it back.
    function makeRoom(band, atTop) {
      page.classList.toggle('pb-has-banner', Boolean(band));
      page.classList.toggle('pb-banner-top', Boolean(band) && atTop);
      if (!band) {
        return;
      }
      var height = env.height();
      var taken = band.offsetHeight;
      page.style.setProperty('--pb-band', taken + 'px');
      page.style.setProperty('--pb-scale', String((height - taken) / height));
    }

    function paint() {
      var message = output.message;
      var node = null;
      if (output.full) {
        node = renderSlide(
          document,
          message,
          output.index,
          output.count,
          texts
        );
      } else if (message) {
        node = renderBanner(document, message);
      }
      frame.textContent = '';
      if (node) {
        frame.appendChild(node);
        fitText(node);
      }
      makeRoom(output.full ? null : node, Boolean(message && message.at_top));
    }

    function duration() {
      var next =
        output.message ||
        messages.filter(function (message) {
          return message.mode === 'rotation';
        })[0];
      return ((next && next.seconds) || DEFAULT_SECONDS) * 1000;
    }

    function update() {
      var now = env.now();
      messages = messages.filter(function (message) {
        return now - answeredAt < OFFLINE_MS && message.until > now;
      });
      output = chooseOutput(messages, turn, only);
      var message = output.message;
      var key = JSON.stringify([
        output.full,
        output.index,
        output.count,
        message && [message.id, message.revision, message.at_top],
        message && [message.title, message.highlight, message.text],
        message && message.accent,
      ]);
      if (key !== shown) {
        shown = key;
        turnEnds = now + duration();
        paint();
      }
    }

    function tick() {
      if (env.now() >= turnEnds) {
        turn += 1;
        turnEnds = env.now() + duration();
      }
      update();
      env.setTimeout(tick, TICK_MS);
    }

    function poll() {
      var controller = new env.AbortController();
      var limit = env.setTimeout(function () {
        controller.abort();
      }, TIMEOUT_MS);
      function done() {
        env.clearTimeout(limit);
        env.setTimeout(poll, POLL_MS);
      }
      env
        .fetch(url, {
          cache: 'no-store',
          credentials: 'same-origin',
          headers: { Accept: 'application/json' },
          signal: controller.signal,
        })
        .then(function (response) {
          return response.json().then(function (payload) {
            if (!isUsable(response, payload)) {
              return;
            }
            answeredAt = env.now();
            messages = payload.messages.map(function (message) {
              return Object.assign({}, message, {
                until: answeredAt + message.seconds_left * 1000,
              });
            });
            update();
          });
        })
        .catch(function () {
          // Keep the present messages.
        })
        .then(done, done);
    }

    env.onResize(paint);
    update();
    env.setTimeout(tick, TICK_MS);
    poll();
  }

  var api = {
    chooseOutput: chooseOutput,
    renderBanner: renderBanner,
    renderSlide: renderSlide,
    fitText: fitText,
    init: init,
  };

  if (typeof module === 'object' && module.exports) {
    module.exports = api;
  } else {
    window.ProjectorBanner = api;
    // Loaded with `defer`, so the document is parsed.
    init(document);
  }
})();
