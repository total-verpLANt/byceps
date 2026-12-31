/*
 * Projector screen: rotate the pages and keep them current.
 *
 * The page is complete without this script (first page only). Before each
 * change the script fetches all pages as rendered HTML. An answer that
 * fails keeps the pages at hand and the rotation goes on.
 *
 * In a combined show (`embedded=1`) the screen loads anew on each turn and
 * goes on after the page it showed last.
 *
 * Node: `module.exports`. Browser: the global `LtProjector`.
 */
(function (root, factory) {
  if (typeof module === 'object' && module.exports) {
    module.exports = factory();
  } else {
    root.LtProjector = factory();
    if (typeof document !== 'undefined') {
      var start = function () {
        root.LtProjector.init(document);
      };
      if (document.readyState === 'loading') {
        document.addEventListener('DOMContentLoaded', start);
      } else {
        start();
      }
    }
  }
})(typeof self !== 'undefined' ? self : this, function () {
  'use strict';

  var TIMEOUT_MS = 10000;
  var TICK_MS = 1000;
  var MINUTE_MS = 60000;
  var STALE_MINUTES = 2;
  var DEFAULT_SECONDS = 15;
  var MIN_SECONDS = 5;
  var MAX_SECONDS = 120;
  var SINGLE_MIN_SECONDS = 15;
  var SINGLE_MAX_SECONDS = 30;

  function clamp(value, low, high) {
    return Math.min(high, Math.max(low, value));
  }

  function toSeconds(value, fallback) {
    var seconds = parseInt(value, 10);
    return isNaN(seconds) ? fallback : clamp(seconds, MIN_SECONDS, MAX_SECONDS);
  }

  function indexOfKey(pages, key) {
    for (var i = 0; i < pages.length; i++) {
      if (pages[i].key === key) {
        return i;
      }
    }
    return -1;
  }

  function nextKey(pages, currentKey, currentIndex) {
    if (!pages.length) {
      return undefined;
    }
    var found = indexOfKey(pages, currentKey);
    var next = found < 0 ? currentIndex : found + 1;
    return pages[next < pages.length ? next : 0].key;
  }

  function isUsable(response, payload) {
    if (!response || response.status !== 200 || response.redirected) {
      return false;
    }
    var type = response.headers.get('Content-Type') || '';
    if (type.indexOf('application/json') !== 0) {
      return false;
    }
    return Boolean(
      payload &&
        Array.isArray(payload.pages) &&
        payload.pages.length &&
        payload.pages.every(function (page) {
          return (
            page &&
            typeof page.key === 'string' &&
            typeof page.html === 'string'
          );
        })
    );
  }

  function ageText(milliseconds, template) {
    var minutes = Math.floor(milliseconds / MINUTE_MS);
    if (minutes < STALE_MINUTES || !template) {
      return '';
    }
    return template.replace('{minutes}', String(minutes));
  }

  function clockText(date, timeZone) {
    var options = { hour: '2-digit', minute: '2-digit' };
    if (timeZone) {
      options.timeZone = timeZone;
    }
    try {
      return date.toLocaleTimeString('de-DE', options);
    } catch (error) {
      // Unknown zone: take the one of the browser.
      delete options.timeZone;
      return date.toLocaleTimeString('de-DE', options);
    }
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
      storage: function () {
        return window.sessionStorage;
      },
    };
  }

  // What a screen in a show keeps across its loads. Storage may be refused.
  function showMemory(env, name) {
    var embedded = /[?&]embedded=1(&|$)/.test(env.search || '');
    return {
      read: function () {
        try {
          return embedded ? JSON.parse(env.storage().getItem(name)) : null;
        } catch (error) {
          return null;
        }
      },
      write: function (value) {
        try {
          if (embedded) {
            env.storage().setItem(name, JSON.stringify(value));
          }
        } catch (error) {
          // The next load starts with the first page.
        }
      },
    };
  }

  function init(document, env) {
    var root = document.querySelector('[data-projector]');
    var stage = root && root.querySelector('[data-projector-stage]');
    if (!stage) {
      return null;
    }
    env = env || browserEnv();

    var stateUrl = root.getAttribute('data-state-url');
    var ageTemplate = root.getAttribute('data-age-text');
    var seconds = toSeconds(root.getAttribute('data-seconds'), DEFAULT_SECONDS);
    var pages = Array.prototype.map.call(stage.children, function (node) {
      return {
        key: node.getAttribute('data-page-key'),
        html: node.outerHTML,
      };
    });
    var index = 0;
    var key = pages.length ? pages[0].key : undefined;
    var timeZone = root.getAttribute('data-time-zone');
    var answeredAt = env.now();
    var serverTime = Date.parse(root.getAttribute('data-now'));
    var failed = false;
    var memory = showMemory(env, 'ltp-page:' + stateUrl);

    function delay() {
      if (pages.length > 1) {
        return seconds * 1000;
      }
      return clamp(seconds, SINGLE_MIN_SECONDS, SINGLE_MAX_SECONDS) * 1000;
    }

    function showTimes() {
      var elapsed = env.now() - answeredAt;
      var age = root.querySelector('[data-projector-age]');
      var clock = root.querySelector('[data-projector-clock]');
      if (age) {
        age.textContent = failed ? ageText(elapsed, ageTemplate) : '';
      }
      if (clock && !isNaN(serverTime)) {
        clock.textContent = clockText(
          new Date(serverTime + elapsed),
          timeZone
        );
      }
    }

    // New elements each time, so that the CSS animation starts again.
    function showBars() {
      var bars = root.querySelector('[data-projector-bars]');
      if (!bars) {
        return;
      }
      var items = [];
      for (var i = 0; pages.length > 1 && i < pages.length; i++) {
        var bar = document.createElement('i');
        bar.className = i < index ? 'ltp-done' : i === index ? 'ltp-on' : '';
        items.push(bar);
      }
      bars.style.setProperty('--ltp-duration', delay() / 1000 + 's');
      bars.replaceChildren.apply(bars, items);
    }

    function showAfter(lastKey, lastIndex) {
      key = nextKey(pages, lastKey, lastIndex);
      index = indexOfKey(pages, key);
      var holder = document.createElement('template');
      holder.innerHTML = pages[index].html;
      stage.replaceChildren(holder.content);
    }

    function remember() {
      memory.write({ key: key, index: index });
    }

    function change() {
      if (pages.length) {
        showAfter(key, index);
        remember();
      }
      showBars();
      showTimes();
    }

    function take(payload) {
      pages = payload.pages.map(function (page) {
        return { key: page.key, html: page.html };
      });
      seconds = toSeconds(payload.seconds, seconds);
      answeredAt = env.now();
      serverTime = Date.parse(payload.now);
    }

    function load() {
      var controller = new env.AbortController();
      var usable = false;
      var limit = env.setTimeout(function () {
        controller.abort();
      }, TIMEOUT_MS);
      return env
        .fetch(stateUrl, {
          cache: 'no-store',
          credentials: 'same-origin',
          headers: { Accept: 'application/json' },
          signal: controller.signal,
        })
        .then(function (response) {
          return response.json().then(function (payload) {
            if (isUsable(response, payload)) {
              usable = true;
              take(payload);
            }
          });
        })
        .catch(function () {
          // Keep the pages at hand.
        })
        .then(function () {
          env.clearTimeout(limit);
          failed = !usable;
        });
    }

    function schedule() {
      env.setTimeout(function () {
        load().then(change).then(schedule, schedule);
      }, delay());
    }

    function tick() {
      env.setTimeout(function () {
        showTimes();
        tick();
      }, TICK_MS);
    }

    var last = memory.read();
    if (last && pages.length) {
      showAfter(last.key, last.index);
    }
    remember();
    showBars();
    showTimes();
    schedule();
    tick();
    return root;
  }

  return {
    ageText: ageText,
    init: init,
    isUsable: isUsable,
    nextKey: nextKey,
  };
});
