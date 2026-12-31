/*
 * Server panel of a match: countdown, copy buttons, label of the veto button.
 *
 * The panel works without this script. Node: `module.exports`. Browser: the
 * global `LtServer`, started again on `lt:swap`.
 */
(function (root, factory) {
  if (typeof module === 'object' && module.exports) {
    module.exports = factory();
  } else {
    root.LtServer = factory();
    if (typeof document !== 'undefined') {
      var stop = function () {};
      var start = function () {
        stop();
        stop = root.LtServer.init(document, root);
      };
      document.addEventListener('lt:swap', start);
      if (document.readyState === 'complete') {
        start();
      } else {
        document.addEventListener('DOMContentLoaded', start);
      }
    }
  }
})(typeof self !== 'undefined' ? self : this, function () {
  'use strict';

  var COPIED_MS = 2000;

  function all(node, selector) {
    return Array.prototype.slice.call(node.querySelectorAll(selector));
  }

  function format(seconds) {
    var rest = seconds % 60;
    return Math.floor(seconds / 60) + ':' + (rest < 10 ? '0' : '') + rest;
  }

  // Put the veto form back into the state it was loaded in.
  function freeForm(form) {
    if (!form) {
      return;
    }
    all(form, 'input[name="map"]').forEach(function (radio) {
      radio.checked = false;
    });
    var button = form.querySelector('button[type="submit"]');
    if (button) {
      button.disabled = true;
    }
  }

  // Counts the seconds of the server down; returns a function that stops it.
  function countdown(clock, form, env) {
    var left = parseInt(clock.getAttribute('data-remaining'), 10);
    var text = clock.querySelector('[data-clock]');
    var timer = null;
    if (!text || !(left >= 0)) {
      return function () {};
    }

    function stop() {
      if (timer !== null) {
        env.clearInterval(timer);
        timer = null;
      }
    }

    function show() {
      text.textContent = format(left);
      if (left === 0) {
        stop();
        freeForm(form);
      }
    }

    var end = env.now() + left * 1000;
    timer = env.setInterval(function () {
      // By the clock: a background tab runs its timers late.
      left = Math.max(0, Math.ceil((end - env.now()) / 1000));
      show();
    }, 1000);
    show();
    return stop;
  }

  function nameButton(form) {
    var button = form.querySelector('button[type="submit"]');
    var template = form.getAttribute('data-label');
    if (!button || !template) {
      return;
    }
    form.addEventListener('change', function (event) {
      var radio = event.target;
      if (radio.name !== 'map') {
        return;
      }
      var tile = radio.closest('.lt-map');
      var name = tile && tile.querySelector('b');
      if (name) {
        button.textContent = template.replace('__MAP__', name.textContent);
      }
    });
  }

  // Without the clipboard API, as on plain HTTP, select the text and copy.
  function copyText(document, window, code) {
    var clipboard = window.navigator && window.navigator.clipboard;
    var fallback = function () {
      var range = document.createRange();
      range.selectNodeContents(code);
      var selection = window.getSelection();
      selection.removeAllRanges();
      selection.addRange(range);
      return Boolean(document.execCommand('copy'));
    };
    if (clipboard && clipboard.writeText) {
      return clipboard.writeText(code.textContent).then(
        function () {
          return true;
        },
        fallback
      );
    }
    return Promise.resolve(fallback());
  }

  function wireCopy(document, window, env, button) {
    var line = button.closest('.lt-line');
    var code = line && line.querySelector('code');
    if (!code) {
      return;
    }
    var label = button.textContent;
    button.hidden = false;
    button.addEventListener('click', function () {
      copyText(document, window, code).then(function (copied) {
        if (!copied) {
          return;
        }
        button.textContent = button.getAttribute('data-copied') || label;
        env.setTimeout(function () {
          button.textContent = label;
        }, COPIED_MS);
      });
    });
  }

  function browserEnv(window) {
    return {
      now: function () {
        return Date.now();
      },
      setInterval: function (callback, ms) {
        return window.setInterval(callback, ms);
      },
      clearInterval: function (id) {
        window.clearInterval(id);
      },
      setTimeout: function (callback, ms) {
        return window.setTimeout(callback, ms);
      },
    };
  }

  // Returns a function that stops the timers of this start.
  function init(document, window, env) {
    env = env || browserEnv(window);
    all(document, '[data-copy]').forEach(function (button) {
      wireCopy(document, window, env, button);
    });
    var form = document.querySelector('[data-server-veto]');
    if (form) {
      nameButton(form);
    }
    var stops = all(document, '[data-remaining]').map(function (clock) {
      return countdown(clock, form, env);
    });
    return function () {
      stops.forEach(function (stop) {
        stop();
      });
    };
  }

  return { init: init, countdown: countdown, format: format };
});
