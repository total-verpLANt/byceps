/*
 * Live updates: ask the server whether the page is out of date.
 *
 * With a new state, an idle page fetches itself and swaps its content. A
 * page in use gets a notice with a button instead, so that no input is
 * lost. Reads only.
 *
 * Scripts with `data-lt-swap` start again on the event `lt:swap`. A page
 * with any other script file reloads instead.
 *
 * Node: `module.exports`. Browser: the global `LtLive`.
 */
(function (root, factory) {
  if (typeof module === 'object' && module.exports) {
    module.exports = factory();
  } else {
    root.LtLive = factory();
    if (typeof document !== 'undefined') {
      var start = function () {
        root.LtLive.init(document);
      };
      // Deferred: wait for the scripts that build the bracket and controls.
      if (document.readyState === 'complete') {
        start();
      } else {
        document.addEventListener('DOMContentLoaded', start);
      }
    }
  }
})(typeof self !== 'undefined' ? self : this, function () {
  'use strict';

  var TIMEOUT_MS = 10000;
  var DELAYS_MS = [15000, 30000, 60000];
  var JITTER_MS = 2000;
  // While a page asks for it, as during a map veto.
  var FAST_DELAY_MS = 3000;
  var FAST_JITTER_MS = 500;
  var STOP_STATUSES = [401, 403, 404];
  var STATE_PATTERN = /^[0-9a-f]{32}$/;
  var BUTTON_TYPES = ['button', 'submit', 'reset', 'image'];
  var NO_TEXT_TYPES = BUTTON_TYPES.concat([
    'checkbox',
    'color',
    'file',
    'hidden',
    'radio',
    'range',
  ]);
  var SCROLLER = '.lt-bracket-scroll';
  var MOVERS = '.lt-bracket-scroll, .gv-step, .gv-jump';

  function nextDelay(failures, random, fast) {
    var base = DELAYS_MS[Math.min(failures, DELAYS_MS.length - 1)];
    var jitter = JITTER_MS;
    // A failing server is not asked faster.
    if (fast && !failures) {
      base = FAST_DELAY_MS;
      jitter = FAST_JITTER_MS;
    }
    return base + Math.round((random() * 2 - 1) * jitter);
  }

  function all(node, selector) {
    return Array.prototype.slice.call(node.querySelectorAll(selector));
  }

  function typeOf(control) {
    return String(control.type || '').toLowerCase();
  }

  function isTextEntry(element) {
    if (!element || !element.tagName) {
      return false;
    }
    var tag = element.tagName.toUpperCase();
    if (tag === 'TEXTAREA' || tag === 'SELECT' || element.isContentEditable) {
      return true;
    }
    return tag === 'INPUT' && NO_TEXT_TYPES.indexOf(typeOf(element)) < 0;
  }

  function defaultIndex(select) {
    for (var i = 0; i < select.options.length; i++) {
      if (select.options[i].defaultSelected) {
        return i;
      }
    }
    return -1;
  }

  function selectChanged(select, startIndexes) {
    if (select.multiple) {
      return Array.prototype.some.call(select.options, function (option) {
        return option.selected !== option.defaultSelected;
      });
    }
    var expected = startIndexes.has(select)
      ? startIndexes.get(select)
      : Math.max(defaultIndex(select), 0);
    return select.options.length > 0 && select.selectedIndex !== expected;
  }

  // Hidden by style, yet worth keeping: the site theme hides the view
  // select, and a closed `details` can be opened again.
  function isShown(control) {
    return (
      control.getClientRects().length > 0 ||
      control.matches('.view-select') ||
      Boolean(control.closest('details:not([open])'))
    );
  }

  function isChanged(control, startIndexes) {
    var type = typeOf(control);
    if (control.tagName.toUpperCase() === 'SELECT') {
      return selectChanged(control, startIndexes);
    }
    if (type === 'checkbox' || type === 'radio') {
      return control.checked !== control.defaultChecked;
    }
    return control.value !== control.defaultValue;
  }

  function isIgnored(control) {
    var type = typeOf(control);
    return (
      type === 'hidden' ||
      BUTTON_TYPES.indexOf(type) >= 0 ||
      control.disabled ||
      Boolean(control.closest('fieldset[disabled]')) ||
      Boolean(control.closest('[data-lt-live]'))
    );
  }

  // In document order, so that a moved input changes the result.
  function hiddenValues(main) {
    return JSON.stringify(
      all(main, 'input')
        .filter(function (input) {
          return typeOf(input) === 'hidden' && !input.closest('[data-lt-live]');
        })
        .map(function (input) {
          return input.value;
        })
    );
  }

  function scrollPositions(document) {
    var seen = {};
    var positions = {};
    all(document, SCROLLER).forEach(function (scroller) {
      var section = scroller.closest('.lt-bracket-section');
      var side = (section && section.getAttribute('data-bracket-view')) || '';
      seen[side] = (seen[side] || 0) + 1;
      positions[side + '#' + seen[side]] = scroller.scrollLeft;
    });
    return positions;
  }

  function hasSelection(document, main) {
    var selection = document.getSelection();
    // A double click on an empty place selects a blank: that is no use. A
    // range also holds hidden text, the text of the selection does not.
    if (!selection || selection.isCollapsed || !String(selection).trim()) {
      return false;
    }
    var content = document.createRange();
    content.selectNodeContents(main);
    for (var i = 0; i < selection.rangeCount; i++) {
      var range = selection.getRangeAt(i);
      if (!range.intersectsNode(main)) {
        continue;
      }
      // A copy: the visitor's selection stays as it is.
      var part = range.cloneRange();
      if (part.compareBoundaryPoints(part.START_TO_START, content) < 0) {
        part.setStart(content.startContainer, content.startOffset);
      }
      if (part.compareBoundaryPoints(part.END_TO_END, content) > 0) {
        part.setEnd(content.endContainer, content.endOffset);
      }
      if (part.toString().trim()) {
        return true;
      }
    }
    return false;
  }

  // Remembers the page as it was loaded and tells whether it is in use.
  function watch(document, root) {
    var main = document.querySelector('main') || document.body;
    var startIndexes;
    var startOpen;
    var startHidden;
    var beforeMove;

    function start() {
      startIndexes = new Map();
      startOpen = new Map();
      startHidden = hiddenValues(main);
      beforeMove = null;

      // Scripts may start a select of their own away from its first option.
      all(main, 'select').forEach(function (select) {
        if (defaultIndex(select) < 0 && select.selectedIndex > 0) {
          startIndexes.set(select, select.selectedIndex);
        }
      });
      all(document, 'details').forEach(function (details) {
        startOpen.set(details, details.open);
      });
    }
    start();

    // Delegated, so that it survives a new rendering of the bracket.
    function noteMove(event) {
      var target = event.target;
      if (!beforeMove && target && target.closest && target.closest(MOVERS)) {
        beforeMove = scrollPositions(document);
      }
    }
    ['pointerdown', 'wheel', 'touchstart', 'keydown'].forEach(function (type) {
      document.addEventListener(type, noteMove, {
        capture: true,
        passive: true,
      });
    });

    function bracketMoved() {
      if (!beforeMove) {
        return false;
      }
      var now = scrollPositions(document);
      return Object.keys(now).some(function (key) {
        return Math.abs(now[key] - (beforeMove[key] || 0)) >= 1;
      });
    }

    function controlChanged() {
      return all(main, 'input, select, textarea').some(function (control) {
        return (
          !isIgnored(control) &&
          isShown(control) &&
          isChanged(control, startIndexes)
        );
      });
    }

    function detailsChanged() {
      return all(document, 'details').some(function (details) {
        return details.open !== Boolean(startOpen.get(details));
      });
    }

    function isInUse() {
      return (
        root.getAttribute('data-held') !== null ||
        isTextEntry(document.activeElement) ||
        hasSelection(document, main) ||
        controlChanged() ||
        hiddenValues(main) !== startHidden ||
        detailsChanged() ||
        Boolean(
          document.querySelector(
            '[role="dialog"], dialog[open], .gv-tree.gv-maxed, ' +
              '.gv-follow[aria-pressed="true"]'
          )
        ) ||
        bracketMoved()
      );
    }

    return { isInUse: isInUse, restart: start };
  }

  function assetUrls(document) {
    return all(document, 'script[src], link[rel="stylesheet"]').map(
      function (asset) {
        return asset.getAttribute('src') || asset.getAttribute('href');
      }
    );
  }

  // Tells whether the scripts and styles of the page suit the new content.
  function canSwap(document, next) {
    var known = assetUrls(document);
    return (
      Boolean(document.querySelector('main') && next.querySelector('main')) &&
      all(document, 'script[src]').every(function (script) {
        return script.getAttribute('data-lt-swap') !== null;
      }) &&
      assetUrls(next).every(function (url) {
        return known.indexOf(url) >= 0;
      }) &&
      all(next.querySelector('main'), 'script').every(function (script) {
        return script.getAttribute('type') === 'application/json';
      })
    );
  }

  function imageKey(image) {
    return [
      image.getAttribute('src'),
      image.getAttribute('srcset'),
      image.getAttribute('class'),
      image.getAttribute('alt'),
    ].join('\n');
  }

  // A picture that is loaded already must not flicker.
  function keepImages(main, content) {
    var loaded = {};
    all(main, 'img').forEach(function (image) {
      var key = imageKey(image);
      (loaded[key] = loaded[key] || []).push(image);
    });
    all(content, 'img').forEach(function (image) {
      var old = (loaded[imageKey(image)] || []).shift();
      if (old) {
        image.replaceWith(old);
      }
    });
  }

  // All that tells what activating a link or button does.
  function identity(element) {
    var link = element.closest('a[href]');
    var form = element.form;
    var attributes = [
      'aria-label',
      'href',
      'type',
      'name',
      'value',
      'formaction',
    ].map(function (name) {
      return element.getAttribute(name);
    });
    var hidden =
      form &&
      Array.prototype.filter
        .call(form.elements, function (field) {
          return typeOf(field) === 'hidden';
        })
        .map(function (field) {
          return [field.getAttribute('name'), field.value];
        });
    return JSON.stringify([
      element.textContent,
      attributes,
      link && link.getAttribute('href'),
      form && form.getAttribute('action'),
      hidden,
    ]);
  }

  // Returns a function that finds the focused link or button again.
  function noteFocus(document, main) {
    var active = document.activeElement;
    if (!active || active === main || !main.contains(active)) {
      return function () {};
    }
    var tag = active.tagName;
    var isLink = active.getAttribute('href') !== null;
    var key = identity(active);

    return function () {
      if (document.activeElement && document.activeElement !== document.body) {
        return;
      }
      var same = all(main, tag).filter(function (element) {
        return identity(element) === key;
      });
      // Equal links share their target; other equal controls may not.
      var found = isLink || same.length === 1 ? same[0] : null;
      (found || main).focus({ preventScroll: true });
    };
  }

  function byKind(main) {
    var kinds = {};
    all(main, '*').forEach(function (element) {
      var kind = element.tagName + ' ' + element.getAttribute('class');
      (kinds[kind] = kinds[kind] || []).push(element);
    });
    return kinds;
  }

  // Returns a function that scrolls the areas inside the new content again.
  function noteScroll(main) {
    var old = byKind(main);
    var noted = [];
    // Reads only, so that the layout is computed once.
    Object.keys(old).forEach(function (kind) {
      old[kind].forEach(function (element, index) {
        var left = element.scrollLeft;
        var top = element.scrollTop;
        // The bracket script restores its own scrollers.
        if ((left || top) && !element.matches(SCROLLER)) {
          noted.push({ kind: kind, index: index, left: left, top: top });
        }
      });
    });

    return function () {
      if (!noted.length) {
        return;
      }
      var now = byKind(main);
      noted.forEach(function (area) {
        var same = now[area.kind] || [];
        if (same.length === old[area.kind].length) {
          same[area.index].scrollTo({
            left: area.left,
            top: area.top,
            behavior: 'instant',
          });
        }
      });
    };
  }

  // Resolves when the scripts have built the new content.
  function swap(window, next, asked) {
    var document = window.document;
    var main = document.querySelector('main');
    var content = document.importNode(next.querySelector('main'), true);
    var restoreFocus = noteFocus(document, main);
    var restoreScroll = noteScroll(main);
    var left = window.scrollX;
    var top = window.scrollY;

    keepImages(main, content);
    main.replaceChildren.apply(
      main,
      Array.prototype.slice.call(content.childNodes)
    );
    document.title = next.title;
    document.dispatchEvent(new window.CustomEvent('lt:swap'));

    // After the observers of the scripts, yet before the next picture.
    return Promise.resolve().then(function () {
      restoreFocus();
      // The pressed button is hidden: do not leave the focus there.
      var active = document.activeElement;
      var lost =
        !active || active === document.body || active.closest('[data-lt-live]');
      if (asked && lost) {
        main.focus({ preventScroll: true });
      }
      restoreScroll();
      window.scrollTo({ left: left, top: top, behavior: 'instant' });
    });
  }

  function sameOrigin(url, location) {
    if (!url) {
      return null;
    }
    try {
      var absolute = new URL(url, location.href);
      return absolute.origin === location.origin ? absolute.href : null;
    } catch (error) {
      return null;
    }
  }

  function isStop(response) {
    return (
      response.type === 'opaqueredirect' ||
      response.redirected ||
      (response.status >= 300 && response.status < 400) ||
      STOP_STATUSES.indexOf(response.status) >= 0
    );
  }

  // Resolves to `{stop}` or `{state}`; rejects on a failed check.
  function readAnswer(response) {
    if (isStop(response)) {
      return { stop: true };
    }
    var type = response.headers.get('Content-Type') || '';
    if (response.status !== 200 || type.indexOf('application/json') !== 0) {
      throw new Error('unusable answer');
    }
    return response.json().then(function (payload) {
      var state = payload && payload.state;
      if (typeof state !== 'string' || !STATE_PATTERN.test(state)) {
        throw new Error('unusable state');
      }
      return { state: state };
    });
  }

  // Resolves to `{reload}` or `{html}`; rejects on a failed request.
  function readPage(response) {
    if (isStop(response)) {
      return { reload: true };
    }
    var type = response.headers.get('Content-Type') || '';
    if (response.status !== 200 || type.indexOf('text/html') !== 0) {
      throw new Error('unusable page');
    }
    return response.text().then(function (html) {
      return { html: html };
    });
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
      addEventListener: function (type, listener) {
        window.addEventListener(type, listener);
      },
      random: Math.random,
      AbortController: window.AbortController,
      location: window.location,
      parse: function (html) {
        return new window.DOMParser().parseFromString(html, 'text/html');
      },
      swap: function (next, asked) {
        return swap(window, next, asked);
      },
      reload: function () {
        window.location.reload();
      },
      replace: function (url) {
        window.location.replace(url);
      },
    };
  }

  function init(document, env) {
    var root = document.querySelector('[data-lt-live]');
    if (!root) {
      return null;
    }
    env = env || browserEnv();

    var url = sameOrigin(root.getAttribute('data-url'), env.location);
    var pageState = root.getAttribute('data-state');
    if (!url || !STATE_PATTERN.test(pageState || '')) {
      return null;
    }
    var held = root.getAttribute('data-held') !== null;
    var button = root.querySelector('[data-lt-live-button]');
    var usage = watch(document, root);
    var home = root.parentElement;
    var timer = null;
    var request = null;
    var failures = 0;
    var suspended = false;
    var done = false;

    // A held page answers a form: a plain reload would send it again.
    function refresh() {
      if (!held) {
        button.disabled = true;
        fetchPage(true);
        return;
      }
      var pageUrl = root.getAttribute('data-page-url');
      env.replace(sameOrigin(pageUrl, env.location) || env.location.href);
    }

    function showNotice() {
      var tree = document.querySelector('.gv-tree');
      // Full screen shows the tree only.
      if (tree) {
        tree.appendChild(root);
      }
      root.classList.add('is-shown');
      var text = root.querySelector('[data-lt-live-text]');
      if (text) {
        text.textContent = text.getAttribute('data-text');
      }
      if (button) {
        button.hidden = false;
      }
    }

    function hideNotice() {
      if (root.parentElement !== home) {
        home.appendChild(root);
      }
      root.classList.remove('is-shown');
      var text = root.querySelector('[data-lt-live-text]');
      if (text) {
        text.textContent = '';
      }
      if (button) {
        button.hidden = true;
        button.disabled = false;
      }
    }

    function stopTimer() {
      if (timer !== null) {
        env.clearTimeout(timer);
        timer = null;
      }
    }

    function schedule() {
      stopTimer();
      timer = env.setTimeout(function () {
        timer = null;
        ask();
      }, nextDelay(
        failures,
        env.random,
        root.getAttribute('data-fast') !== null
      ));
    }

    function take(answer) {
      if (answer.stop) {
        done = true;
      } else if (answer.state === pageState) {
        failures = 0;
        schedule();
      } else {
        fetchPage(false);
      }
    }

    // `asked`: by the button, so the use of the page does not matter.
    function fetchPage(asked) {
      if (!asked && usage.isInUse()) {
        done = true;
        showNotice();
        return;
      }
      send(
        env.location.href.split('#')[0],
        'text/html',
        readPage,
        function (page) {
          show(page, asked);
        },
        function () {
          if (asked) {
            giveUp();
          } else {
            failures += 1;
            schedule();
          }
        }
      );
    }

    function show(page, asked) {
      var next = page.html && env.parse(page.html);
      if (!asked && usage.isInUse()) {
        done = true;
        showNotice();
        return;
      }
      if (!next || !canSwap(document, next)) {
        giveUp();
        return;
      }

      var nextRoot = next.querySelector('[data-lt-live]');
      var nextState = nextRoot && nextRoot.getAttribute('data-state');
      hideNotice();
      new Promise(function (resolve) {
        resolve(env.swap(next, asked));
      }).then(function () {
        usage.restart();
        failures = 0;
        // The check stays on the page; take over the pace of the new one.
        if (nextRoot && nextRoot.getAttribute('data-fast') !== null) {
          root.setAttribute('data-fast', '');
        } else if (root.getAttribute('data-fast') !== null) {
          root.removeAttribute('data-fast');
        }
        // A page without a check is final.
        done = !STATE_PATTERN.test(nextState || '');
        if (!done) {
          pageState = nextState;
          if (!suspended) {
            schedule();
          }
        }
      }, giveUp);
    }

    function giveUp() {
      done = true;
      env.reload();
    }

    function ask() {
      if (done || suspended || request || document.hidden) {
        return;
      }
      stopTimer();
      send(url, 'application/json', readAnswer, take, function () {
        failures += 1;
        schedule();
      });
    }

    function send(target, accept, read, onAnswer, onFailure) {
      var current = { controller: new env.AbortController() };
      request = current;
      current.limit = env.setTimeout(function () {
        current.controller.abort();
      }, TIMEOUT_MS);

      // A late answer to a dropped request changes nothing.
      function settle(handle) {
        return function (value) {
          if (request !== current) {
            return;
          }
          env.clearTimeout(current.limit);
          request = null;
          handle(value);
        };
      }

      new Promise(function (resolve) {
        resolve(
          env.fetch(target, {
            cache: 'no-store',
            credentials: 'same-origin',
            redirect: 'manual',
            headers: { Accept: accept },
            signal: current.controller.signal,
          })
        );
      })
        .then(read)
        .then(settle(onAnswer), settle(onFailure));
    }

    function suspend() {
      suspended = true;
      stopTimer();
      if (request) {
        env.clearTimeout(request.limit);
        request.controller.abort();
        request = null;
      }
      if (button) {
        button.disabled = false;
      }
    }

    if (button) {
      button.addEventListener('click', refresh);
    }
    document.addEventListener('visibilitychange', function () {
      if (!document.hidden) {
        ask();
      }
    });
    // On the window, after the handlers that may cancel the submit.
    env.addEventListener('submit', function (event) {
      if (!event.defaultPrevented) {
        suspend();
      }
    });
    env.addEventListener('pagehide', suspend);
    env.addEventListener('pageshow', function (event) {
      if (event.persisted) {
        suspended = false;
        ask();
      }
    });

    schedule();
    return root;
  }

  return {
    init: init,
    keepImages: keepImages,
    nextDelay: nextDelay,
    noteFocus: noteFocus,
    swap: swap,
  };
});
