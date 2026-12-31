/*
 * A combined show, and the page of a single fullscreen message.
 *
 * Show: the screens of the show take turns in iframes. The next one loads
 * hidden and replaces the present one when it is there; one that does not
 * load is skipped. There are never more than two iframes. The time of a
 * screen stands still while a message covers it.
 *
 * Single message: show it while it is on air, else the pause picture. A
 * failed answer keeps it, but at most two minutes.
 *
 * Needs the render functions of `projector_banner.js`.
 * Node: `module.exports`. Browser: starts on its own.
 */
(function () {
  'use strict';

  var POLL_MS = 15000;
  var TIMEOUT_MS = 10000;
  var TICK_MS = 1000;
  var OFFLINE_MS = 120000;
  // What a tournament or menu screen has, and an error page has not.
  var SCREEN_MARKER = '[data-projector], [data-menu-card-screen]';

  function texts(element) {
    return {
      brand: element.getAttribute('data-brand'),
      label: element.getAttribute('data-label'),
      count: element.getAttribute('data-count') || '',
      pause: element.getAttribute('data-pause'),
    };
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
      banner: window.ProjectorBanner,
      reload: function () {
        window.location.reload();
      },
      onResize: function (callback) {
        window.addEventListener('resize', callback);
        if (document.fonts) {
          document.fonts.ready.then(callback);
        }
      },
    };
  }

  // Ask again and again; `receive` gets each good answer.
  function poll(env, url, receive) {
    var controller = new env.AbortController();
    var limit = env.setTimeout(function () {
      controller.abort();
    }, TIMEOUT_MS);
    function done() {
      env.clearTimeout(limit);
      env.setTimeout(function () {
        poll(env, url, receive);
      }, POLL_MS);
    }
    env
      .fetch(url, {
        cache: 'no-store',
        credentials: 'same-origin',
        headers: { Accept: 'application/json' },
        signal: controller.signal,
      })
      .then(function (response) {
        var type = response.headers.get('Content-Type') || '';
        if (
          response.status !== 200 ||
          response.redirected ||
          type.indexOf('application/json') !== 0
        ) {
          return undefined;
        }
        return response.json().then(receive);
      })
      .catch(function () {
        // Keep the present content.
      })
      .then(done, done);
  }

  function initShow(document, env, stage) {
    var only = stage.getAttribute('data-announcements-only') !== null;
    var items = [];
    var key = null;
    var current = null; // the visible iframe, as `{frame, url}`
    var pending = null; // the loading one
    var position = -1;
    var remaining = 0;
    var last = env.now();
    var pause = null;

    function showPause() {
      if (!pause) {
        pause = env.banner.renderSlide(document, null, 0, 0, texts(stage));
        stage.appendChild(pause);
      }
    }

    function hidePause() {
      if (pause) {
        stage.removeChild(pause);
        pause = null;
      }
    }

    function cancel() {
      if (pending) {
        env.clearTimeout(pending.limit);
        stage.removeChild(pending.frame);
        pending = null;
      }
    }

    function load(index, attempts) {
      var item = items[index];
      if (current && current.url === item.url) {
        position = index;
        remaining = item.seconds * 1000;
        return;
      }

      var frame = document.createElement('iframe');
      var next = { frame: frame, url: item.url, limit: null };

      function fail() {
        if (pending !== next) {
          return;
        }
        cancel();
        if (attempts + 1 < items.length) {
          load((index + 1) % items.length, attempts + 1);
          return;
        }
        // None loads: try again later.
        remaining = POLL_MS;
        if (!current) {
          showPause();
        }
      }

      frame.className = 'ps-loading';
      frame.setAttribute(
        'src',
        item.url + (item.url.indexOf('?') < 0 ? '?' : '&') + 'embedded=1'
      );
      frame.addEventListener('load', function () {
        if (pending !== next) {
          return;
        }
        var page = frame.contentDocument;
        if (!page || !page.querySelector(SCREEN_MARKER)) {
          fail();
          return;
        }
        env.clearTimeout(next.limit);
        pending = null;
        if (current) {
          stage.removeChild(current.frame);
        }
        hidePause();
        frame.className = '';
        current = next;
        position = index;
        remaining = item.seconds * 1000;
      });
      pending = next;
      next.limit = env.setTimeout(fail, TIMEOUT_MS);
      stage.appendChild(frame);
    }

    function change() {
      cancel();
      if (!items.length) {
        if (current) {
          stage.removeChild(current.frame);
          current = null;
        }
        position = -1;
        showPause();
        return;
      }

      var urls = items.map(function (item) {
        return item.url;
      });
      var kept = -1;
      if (current) {
        kept =
          urls[position] === current.url ? position : urls.indexOf(current.url);
      }
      if (kept >= 0) {
        position = kept;
        remaining = Math.min(remaining, items[kept].seconds * 1000);
      } else {
        // The next item has moved up into the place of a vanished one.
        load(Math.max(position, 0) % items.length, 0);
      }
    }

    function receive(state) {
      if (!state || !Array.isArray(state.items)) {
        return;
      }
      // The banner reads this once, so the page has to start anew.
      if (Boolean(state.announcements_only) !== only) {
        env.reload();
        return;
      }
      var newKey = JSON.stringify(state.items);
      if (newKey !== key) {
        key = newKey;
        items = state.items;
        change();
      }
    }

    function tick() {
      var now = env.now();
      var covered = document.querySelector('[data-projector-banner] .pb-slide');
      if (!covered) {
        remaining -= now - last;
      }
      last = now;
      if (!covered && !pending && items.length && remaining <= 0) {
        load((position + 1) % items.length, 0);
      }
      env.setTimeout(tick, TICK_MS);
    }

    env.setTimeout(tick, TICK_MS);
    poll(env, stage.getAttribute('data-state-url'), receive);
  }

  function initMessage(document, env, frame) {
    var message = null;
    var answeredAt = 0;
    var shown = null;

    function paint() {
      var node = env.banner.renderSlide(
        document,
        message,
        0,
        1,
        texts(frame)
      );
      frame.textContent = '';
      frame.appendChild(node);
      env.banner.fitText(node);
    }

    function update() {
      var now = env.now();
      if (
        message &&
        (now - answeredAt >= OFFLINE_MS || message.until <= now)
      ) {
        message = null;
      }
      var key = JSON.stringify(
        message && [
          message.revision,
          message.title,
          message.highlight,
          message.text,
          message.accent,
        ]
      );
      if (key !== shown) {
        shown = key;
        paint();
      }
    }

    function receive(state) {
      if (!state || state.message === undefined) {
        return;
      }
      answeredAt = env.now();
      message =
        state.message &&
        Object.assign({}, state.message, {
          until: answeredAt + state.message.seconds_left * 1000,
        });
      update();
    }

    function tick() {
      update();
      env.setTimeout(tick, TICK_MS);
    }

    env.onResize(paint);
    update();
    env.setTimeout(tick, TICK_MS);
    poll(env, frame.getAttribute('data-state-url'), receive);
  }

  function init(document, env) {
    var stage = document.querySelector('[data-projector-show]');
    var frame = document.querySelector('[data-single-message]');
    if (!stage && !frame) {
      return;
    }
    env = env || browserEnv();
    if (stage) {
      initShow(document, env, stage);
    } else {
      initMessage(document, env, frame);
    }
  }

  if (typeof module === 'object' && module.exports) {
    module.exports = { init: init };
  } else {
    // Loaded with `defer`, so the document is parsed.
    init(document);
  }
})();
