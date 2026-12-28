/*
 * Shows only the fields of the chosen mode in the projector screen form.
 *
 * Convenience only: fields are hidden, never cleared or disabled, so they
 * are still sent. The server decides which values count.
 */
(function () {
  'use strict';

  function update(root) {
    var mode = root.querySelector('input[name="mode"]:checked');
    var all = root.querySelector('[data-ltp-all]');

    root.querySelectorAll('[data-ltp-modes]').forEach(function (group) {
      var used =
        !mode || group.dataset.ltpModes.split(' ').indexOf(mode.value) !== -1;
      // An invalid value stays visible, or the refusal could not be fixed.
      var invalid = group.querySelector('input[type="number"]:invalid');
      group.hidden = !used && !invalid;
    });

    var selection = root.querySelector('[data-ltp-selection]');
    if (selection && all) selection.hidden = all.checked;
  }

  document.querySelectorAll('[data-ltp-form]').forEach(function (root) {
    root.addEventListener('change', function () {
      update(root);
    });
    update(root);
  });
})();
