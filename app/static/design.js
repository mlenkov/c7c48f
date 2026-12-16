/* Component demo: modal open/close. Tabs/theme/copy live in ui.js. */
(function () {
  'use strict';
  function openModal(id) {
    var modal = document.getElementById(id);
    if (!modal) { return; }
    modal.hidden = false;
    document.body.classList.add('modal-open');
  }
  function closeModal(el) {
    var modal = el && el.closest ? el.closest('.modal') : null;
    if (modal) { modal.hidden = true; }
    else {
      document.querySelectorAll('.modal').forEach(function (m) { m.hidden = true; });
    }
    var open = Array.prototype.some.call(document.querySelectorAll('.modal'), function (m) {
      return !m.hidden;
    });
    if (!open) { document.body.classList.remove('modal-open'); }
  }
  document.addEventListener('click', function (ev) {
    var opener = ev.target.closest('[data-open-modal]');
    if (opener) { ev.preventDefault(); openModal(opener.getAttribute('data-open-modal')); return; }
    if (ev.target.closest('[data-close-modal]')) { ev.preventDefault(); closeModal(ev.target); return; }
    var modal = ev.target.closest('.modal');
    if (modal && ev.target === modal) { closeModal(modal); }
  });
  document.addEventListener('keydown', function (ev) {
    if (ev.key === 'Escape') { closeModal(null); }
  });
})();
