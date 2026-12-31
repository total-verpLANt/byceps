/*
 * Menu screen: keep the shown menu current and turn its pages.
 *
 * Ask for the state again and again and replace the content if the menu has
 * a new revision. Any failed answer keeps the present content.
 *
 * A long menu has several pages; show one after the other. That needs no
 * server. In a combined show (`embedded=1`) the screen loads anew on each
 * turn and goes on after the page it showed last.
 *
 * Node: `module.exports`. Browser: starts on its own.
 */
(function () {
  'use strict';

  var POLL_MS = 15000;
  var PAGE_MS = 15000;
  var TIMEOUT_MS = 10000;

  function isUsable(response, payload) {
    if (response.status !== 200 || response.redirected) {
      return false;
    }
    var type = response.headers.get('Content-Type') || '';
    return (
      type.indexOf('application/json') === 0 &&
      Boolean(payload) &&
      typeof payload.revision === 'number' &&
      typeof payload.html === 'string' &&
      payload.html !== ''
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
    var stage = document.querySelector('[data-menu-card-screen]');
    if (!stage) {
      return;
    }
    env = env || browserEnv();

    var stateUrl = stage.getAttribute('data-state-url');
    var revision = Number(stage.getAttribute('data-revision'));
    var timer = null;
    var busy = false;
    var again = false;
    var current = 0;
    var memory = showMemory(env, 'mc-page:' + stateUrl);

    // The pages are the children of the stage. Fall back to the first one.
    function show(index) {
      var pages = stage.children;
      current = index < pages.length ? index : 0;
      for (var i = 0; i < pages.length; i++) {
        pages[i].hidden = i !== current;
      }
      stage.setAttribute('data-turning', '');
      memory.write(current);
    }

    function turn() {
      show(current + 1);
      env.setTimeout(turn, PAGE_MS);
    }

    function load() {
      var controller = new env.AbortController();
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
            if (isUsable(response, payload) && payload.revision !== revision) {
              stage.innerHTML = payload.html;
              revision = payload.revision;
              show(current);
            }
          });
        })
        .catch(function () {
          // Keep the present content.
        })
        .then(function () {
          env.clearTimeout(limit);
        });
    }

    function done() {
      busy = false;
      if (again) {
        poll();
      } else {
        timer = env.setTimeout(poll, POLL_MS);
      }
    }

    // Never two requests at once: a wish during one is served right after it.
    function poll() {
      if (busy) {
        again = true;
        return;
      }
      env.clearTimeout(timer);
      busy = true;
      again = false;
      load().then(done, done);
    }

    document.addEventListener('visibilitychange', function () {
      if (document.visibilityState === 'visible') {
        poll();
      }
    });
    var last = memory.read();
    if (typeof last === 'number') {
      show(last + 1);
    } else {
      memory.write(current);
    }
    timer = env.setTimeout(poll, POLL_MS);
    env.setTimeout(turn, PAGE_MS);
  }

  if (typeof module === 'object' && module.exports) {
    module.exports = { init: init };
  } else {
    // Loaded with `defer`, so the document is parsed.
    init(document);
  }
})();
