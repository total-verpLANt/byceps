(function () {
  'use strict';

  function start() {
    document.querySelectorAll('[data-category-dropdown]').forEach(function (dropdown) {
      dropdown.addEventListener('keydown', function (event) {
        if (event.key === 'Escape' && dropdown.open) {
          dropdown.open = false;
          dropdown.querySelector('summary').focus();
        }
      });
    });
  }

  document.addEventListener('click', function (event) {
    document.querySelectorAll('[data-category-dropdown]').forEach(function (dropdown) {
      if (!dropdown.contains(event.target)) dropdown.open = false;
    });
  });
  // The live updates replace the content of the page.
  document.addEventListener('lt:swap', start);
  start();
})();
