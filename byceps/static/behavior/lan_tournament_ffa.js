/**
 * LAN Tournament – FFA Placement Ranking.
 *
 * Plain ES5 vanilla JS – no modules, no build step.
 */


/**
 * Initialise the FFA Placement Ranking drag-and-drop editor.
 *
 * Turns a container of contestant cards into a SortableJS-powered
 * drag list.  Position in list = placement.  Cards show: drag handle,
 * ordinal (1st, 2nd ...), medal icon (top 3), contestant name,
 * live point value from pointTable, and a11y arrow buttons.
 *
 * Hidden form fields (placement_<cid>) update on every reorder so
 * the existing set_ffa_placements_action endpoint works unchanged.
 *
 * Expects the container element to have [id="ffa-ranking-list"] and
 * child .ffa-ranking-card elements with [data-contestant-id].
 *
 * Texts come from the container:
 *   [data-ordinals]        – JSON list of the endings for th, st, nd, rd
 *   [data-label-points]    – unit after the points
 *   [data-label-up]        – aria-label of the arrow up
 *   [data-label-down]      – aria-label of the arrow down
 *   [data-label-mismatch]  – (optional) warning for a short point table
 *
 * Plain ES5 vanilla JS – no modules, no build step.
 *
 * @param {HTMLElement} container  – the sortable list wrapper
 * @param {number[]}    pointTable – point values by 0-based position
 */
function initFfaPlacementRanking(container, pointTable) {
  if (!container) return;
  if (!pointTable) pointTable = [];

  var ordinals = JSON.parse(container.getAttribute('data-ordinals'));
  var pointsLabel = container.getAttribute('data-label-points');
  var MEDALS = ['\uD83E\uDD47', '\uD83E\uDD48', '\uD83E\uDD49']; /* gold, silver, bronze */

  /* ------------------------------------------------------------------ */
  /*  Ordinal helper (1st, 2nd, 3rd, 4th ...)                           */
  /* ------------------------------------------------------------------ */

  function ordinal(n) {
    var v = n % 100;
    return n + (ordinals[(v - 20) % 10] || ordinals[v] || ordinals[0]);
  }

  /* ------------------------------------------------------------------ */
  /*  Update all rank-dependent displays                                 */
  /* ------------------------------------------------------------------ */

  function updateRankDisplay() {
    var cards = container.querySelectorAll('.ffa-ranking-card');
    for (var i = 0; i < cards.length; i++) {
      var card = cards[i];
      var rank = i + 1;

      /* data-rank for CSS medal borders */
      card.setAttribute('data-rank', String(rank));

      /* Ordinal badge */
      var ordEl = card.querySelector('.ffa-ranking-card__ordinal');
      if (ordEl) ordEl.textContent = ordinal(rank);

      /* Medal emoji (top 3) */
      var medalEl = card.querySelector('.ffa-ranking-card__medal');
      if (medalEl) medalEl.textContent = i < 3 ? MEDALS[i] : '';

      /* Points from pointTable, 0 when beyond table length */
      var pts = i < pointTable.length ? pointTable[i] : 0;
      var ptsEl = card.querySelector('.ffa-ranking-card__points');
      if (ptsEl) ptsEl.textContent = pts + ' ' + pointsLabel;

      /* Hidden input for form submission */
      var hidden = card.querySelector('input[type="hidden"]');
      if (hidden) hidden.value = String(rank);

      /* Disable/enable arrow buttons at edges */
      var upBtn = card.querySelector('.ffa-ranking-card__arrow-up');
      var downBtn = card.querySelector('.ffa-ranking-card__arrow-down');
      if (upBtn) upBtn.disabled = (i === 0);
      if (downBtn) downBtn.disabled = (i === cards.length - 1);
    }
  }

  /* ------------------------------------------------------------------ */
  /*  A11y arrow buttons                                                 */
  /* ------------------------------------------------------------------ */

  function moveCard(card, direction) {
    /* direction: -1 = up, +1 = down */
    var cards = container.querySelectorAll('.ffa-ranking-card');
    var idx = -1;
    for (var i = 0; i < cards.length; i++) {
      if (cards[i] === card) { idx = i; break; }
    }
    if (idx < 0) return;

    var targetIdx = idx + direction;
    if (targetIdx < 0 || targetIdx >= cards.length) return;

    if (direction === -1) {
      container.insertBefore(card, cards[targetIdx]);
    } else {
      /* Insert after: insert before the element that follows the target */
      var after = cards[targetIdx].nextElementSibling;
      if (after) {
        container.insertBefore(card, after);
      } else {
        container.appendChild(card);
      }
    }
    updateRankDisplay();

    /* Re-focus the same button on the moved card for keyboard flow */
    var btn = direction === -1
      ? card.querySelector('.ffa-ranking-card__arrow-up')
      : card.querySelector('.ffa-ranking-card__arrow-down');
    if (btn && !btn.disabled) btn.focus();
  }

  function createA11yArrows(card) {
    var wrapper = document.createElement('div');
    wrapper.className = 'ffa-ranking-card__a11y';

    var upBtn = document.createElement('button');
    upBtn.type = 'button';
    upBtn.className = 'ffa-ranking-card__arrow-up';
    upBtn.setAttribute('aria-label', container.getAttribute('data-label-up'));
    upBtn.textContent = '\u25B2';

    var downBtn = document.createElement('button');
    downBtn.type = 'button';
    downBtn.className = 'ffa-ranking-card__arrow-down';
    downBtn.setAttribute(
      'aria-label',
      container.getAttribute('data-label-down')
    );
    downBtn.textContent = '\u25BC';

    upBtn.addEventListener('click', function() { moveCard(card, -1); });
    downBtn.addEventListener('click', function() { moveCard(card, +1); });

    wrapper.appendChild(upBtn);
    wrapper.appendChild(downBtn);
    return wrapper;
  }

  /* ------------------------------------------------------------------ */
  /*  Inject a11y arrows into each card                                  */
  /* ------------------------------------------------------------------ */

  var allCards = container.querySelectorAll('.ffa-ranking-card');
  for (var c = 0; c < allCards.length; c++) {
    /* Only add arrows if not already present */
    if (!allCards[c].querySelector('.ffa-ranking-card__a11y')) {
      allCards[c].appendChild(createA11yArrows(allCards[c]));
    }
  }

  /* ------------------------------------------------------------------ */
  /*  Mismatch warning                                                   */
  /* ------------------------------------------------------------------ */

  var mismatch = container.getAttribute('data-label-mismatch');
  if (mismatch) {
    var warn = document.createElement('div');
    warn.className = 'ffa-mismatch-warning';
    warn.textContent = '\u26A0 ' + mismatch;
    container.parentNode.insertBefore(warn, container);
  }

  /* ------------------------------------------------------------------ */
  /*  SortableJS initialisation                                          */
  /* ------------------------------------------------------------------ */

  if (typeof Sortable !== 'undefined') {
    Sortable.create(container, {
      animation: 150,
      handle: '.ffa-ranking-card__handle',
      ghostClass: 'ffa-ranking-card--ghost',
      chosenClass: 'ffa-ranking-card--chosen',
      onEnd: function() {
        updateRankDisplay();
      }
    });
  }

  /* ------------------------------------------------------------------ */
  /*  Initial rank display                                               */
  /* ------------------------------------------------------------------ */

  updateRankDisplay();
}


/* ====================================================================
 *  Auto-init on DOM ready
 * ==================================================================== */
document.addEventListener('DOMContentLoaded', function() {
  /* FFA Placement Ranking (admin match view) */
  var rankingList = document.getElementById('ffa-ranking-list');
  if (rankingList) {
    var ptRaw = rankingList.getAttribute('data-point-table') || '[]';
    var pointTable;
    try { pointTable = JSON.parse(ptRaw); } catch (e) { pointTable = []; }
    initFfaPlacementRanking(rankingList, pointTable);
  }
});
