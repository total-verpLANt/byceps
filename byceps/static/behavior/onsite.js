/*
 * On-site page: keep the content current, filter the messages, copy
 * addresses, mark messages as read.
 *
 * Replace the content every 30 seconds and keep what the guest has set:
 * scroll position, open details, focus, tab, search text and status.
 * Any failed answer keeps the present content. After two minutes of them a
 * notice appears; a 403 or 404 loads the page again, once.
 *
 * Node: `module.exports`. Browser: starts on its own.
 */
(function () {
  'use strict';

  var POLL_MS = 30000;
  var TIMEOUT_MS = 10000;
  var TOAST_MS = 3200;
  var STALE_MS = 120000;

  function isUsable(response, payload) {
    if (response.status !== 200 || response.redirected) {
      return false;
    }
    var type = response.headers.get('Content-Type') || '';
    return (
      type.indexOf('application/json') === 0 &&
      Boolean(payload) &&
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
      clipboard: window.navigator.clipboard,
      getScroll: function () {
        return [window.scrollX, window.scrollY];
      },
      scrollTo: function (x, y) {
        window.scrollTo(x, y);
      },
      now: function () {
        return Date.now();
      },
      reload: function () {
        window.location.reload();
      },
    };
  }

  function init(document, env) {
    var page = document.querySelector('[data-ons-page]');
    if (!page) {
      return;
    }
    env = env || browserEnv();

    var content = page.querySelector('[data-ons-content]');
    var toast = page.querySelector('[data-ons-toast]');
    var stateUrl = page.getAttribute('data-state-url');
    var stale = page.querySelector('[data-ons-stale]');
    var goodAt = env.now();
    var reloaded = false;
    var category = 'all';
    var status = 'all';
    var search = '';
    var timer = null;
    var toastTimer = null;
    var busy = false;
    var again = false;

    function all(selector) {
      return Array.prototype.slice.call(content.querySelectorAll(selector));
    }

    function matches(message) {
      if (
        category !== 'all' &&
        message.getAttribute('data-ons-category-value') !== category
      ) {
        return false;
      }
      if (status === 'new') {
        if (message.getAttribute('data-ons-unread') !== '1') {
          return false;
        }
      } else if (
        status !== 'all' &&
        message.getAttribute('data-ons-status-value') !== status
      ) {
        return false;
      }
      var text = message.getAttribute('data-ons-text');
      return text.indexOf(search.toLowerCase()) !== -1;
    }

    // A date is shown if one of the messages up to the next date is.
    function filter() {
      var date = null;
      var any = false;
      all('[data-ons-date], [data-ons-message]').forEach(function (element) {
        if (element.hasAttribute('data-ons-date')) {
          date = element;
          date.hidden = true;
          return;
        }
        element.hidden = !matches(element);
        if (!element.hidden) {
          any = true;
          if (date) {
            date.hidden = false;
          }
        }
      });
      all('[data-ons-category]').forEach(function (tab) {
        var pressed = tab.getAttribute('data-ons-category') === category;
        tab.setAttribute('aria-pressed', String(pressed));
      });
      all('[data-ons-empty]').forEach(function (empty) {
        empty.hidden = any;
      });
    }

    // The full timetable takes the place of the short one.
    function fold() {
      var open = all('[data-ons-key="allplan"]').some(function (details) {
        return details.open;
      });
      all('[data-ons-short]').forEach(function (list) {
        list.hidden = open;
      });
    }

    // Show what only works with the script.
    function enhance() {
      all('[data-ons-script]').forEach(function (element) {
        element.hidden = false;
      });
      if (env.clipboard) {
        all('[data-ons-clipboard]').forEach(function (button) {
          button.hidden = false;
        });
      }
      all('[data-ons-search]').forEach(function (input) {
        input.value = search;
      });
      all('[data-ons-status]').forEach(function (select) {
        select.value = status;
      });
      filter();
      fold();
    }

    function replace(html) {
      var scroll = env.getScroll();
      var open = {};
      all('[data-ons-key]').forEach(function (details) {
        open[details.getAttribute('data-ons-key')] = details.open;
      });
      var active = document.activeElement;
      var focus = active && active.getAttribute('data-ons-focus');
      var selection = focus === 'search' && [
        active.selectionStart,
        active.selectionEnd,
      ];

      content.innerHTML = html;

      all('[data-ons-key]').forEach(function (details) {
        var key = details.getAttribute('data-ons-key');
        if (key in open) {
          details.open = open[key];
        }
      });
      enhance();
      all('[data-ons-focus]').some(function (element) {
        if (!focus || element.getAttribute('data-ons-focus') !== focus) {
          return false;
        }
        element.focus({ preventScroll: true });
        if (selection) {
          element.setSelectionRange(selection[0], selection[1]);
        }
        return true;
      });
      env.scrollTo(scroll[0], scroll[1]);
    }

    // The badges of the navigation, if the site has any.
    function count(unread) {
      // The menu button names its badge only while there is something.
      var menus = document.querySelectorAll('[data-onsite-menu]');
      Array.prototype.forEach.call(menus, function (menu) {
        if (unread) {
          menu.setAttribute('aria-labelledby', 'gv-menu-button gv-menu-unread');
        } else {
          menu.removeAttribute('aria-labelledby');
        }
      });

      var badges = document.querySelectorAll('[data-onsite-unread]');
      Array.prototype.forEach.call(badges, function (badge) {
        badge.textContent = String(unread);
        badge.hidden = !unread;
        var label = badge.getAttribute('aria-label');
        if (label) {
          badge.setAttribute('aria-label', label.replace(/\d+/, unread));
        }
      });
    }

    function paused() {
      return document.hidden || Boolean(document.querySelector('dialog[open]'));
    }

    function request(url, options) {
      var controller = new env.AbortController();
      var limit = env.setTimeout(function () {
        controller.abort();
      }, TIMEOUT_MS);
      options.cache = 'no-store';
      options.credentials = 'same-origin';
      options.signal = controller.signal;
      function clear() {
        env.clearTimeout(limit);
      }
      var answer = env.fetch(url, options);
      answer.then(clear, clear);
      return answer;
    }

    function good() {
      goodAt = env.now();
      stale.hidden = true;
    }

    function failed() {
      if (env.now() - goodAt >= STALE_MS) {
        stale.hidden = false;
      }
    }

    function load() {
      if (paused()) {
        return Promise.resolve();
      }
      return request(stateUrl, { headers: { Accept: 'application/json' } })
        .then(function (response) {
          // The session or the page is gone: show what the server says now.
          if (
            (response.status === 403 || response.status === 404) &&
            !reloaded &&
            !paused()
          ) {
            reloaded = true;
            env.reload();
          }
          return response.json().then(function (payload) {
            if (!isUsable(response, payload)) {
              failed();
              return;
            }
            good();
            // A dialog may have opened while the answer was on its way.
            if (!paused()) {
              replace(payload.html);
              count(payload.unread);
            }
          });
        })
        // Keep the present content.
        .catch(failed);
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

    function notify(message) {
      env.clearTimeout(toastTimer);
      toast.textContent = message;
      toastTimer = env.setTimeout(function () {
        toast.textContent = '';
      }, TOAST_MS);
    }

    content.addEventListener('input', function (event) {
      if (event.target.hasAttribute('data-ons-search')) {
        search = event.target.value;
        filter();
      }
    });

    content.addEventListener('change', function (event) {
      if (event.target.hasAttribute('data-ons-status')) {
        status = event.target.value;
        filter();
      }
    });

    content.addEventListener('click', function (event) {
      var tab = event.target.closest('[data-ons-category]');
      if (tab) {
        category = tab.getAttribute('data-ons-category');
        filter();
      }
      var button = event.target.closest('[data-ons-copy]');
      if (button) {
        env.clipboard
          .writeText(button.getAttribute('data-ons-copy'))
          .then(function () {
            notify(toast.getAttribute('data-copied'));
          })
          .catch(function () {
            // The address stays readable.
          });
      }
    });

    // `toggle` does not bubble.
    content.addEventListener('toggle', fold, true);

    content.addEventListener('submit', function (event) {
      var form = event.target;
      if (!form.hasAttribute('data-ons-read')) {
        return;
      }
      event.preventDefault();
      var body = new URLSearchParams();
      var inputs = form.querySelectorAll('input[name="read"]');
      Array.prototype.forEach.call(inputs, function (input) {
        body.append('read', input.value);
      });
      // The redirect to the page is of no use here.
      request(form.getAttribute('action'), {
        method: 'POST',
        body: body,
        redirect: 'manual',
      }).then(poll, poll);
    });

    document.addEventListener('visibilitychange', function () {
      if (!document.hidden) {
        poll();
      }
    });
    enhance();
    timer = env.setTimeout(poll, POLL_MS);
  }

  if (typeof module === 'object' && module.exports) {
    module.exports = { init: init };
  } else {
    // Loaded with `defer`, so the document is parsed.
    init(document);
  }
})();
