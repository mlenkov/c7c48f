/* MAIS MCP cabinet: modals, filters, CRUD calls, copy, onboarding. */
(function () {
  'use strict';

  var $ = function (s, r) { return (r || document).querySelector(s); };
  var $$ = function (s, r) { return Array.prototype.slice.call((r || document).querySelectorAll(s)); };

  /* ---------- theme/profile ---------- */
  var profileBtn = document.getElementById('profile-menu-btn');
  var profileMenu = document.getElementById('profile-menu');
  if (profileBtn && profileMenu) {
    profileBtn.addEventListener('click', function (ev) {
      ev.stopPropagation();
      var open = profileMenu.classList.toggle('open');
      profileBtn.setAttribute('aria-expanded', open ? 'true' : 'false');
    });
    document.addEventListener('click', function (ev) {
      if (!profileMenu.contains(ev.target) && ev.target !== profileBtn) {
        profileMenu.classList.remove('open');
        profileBtn.setAttribute('aria-expanded', 'false');
      }
    });
  }

  /* ---------- onboarding ---------- */
  var onboarding = document.getElementById('onboarding');
  if (onboarding) {
    var collapsed = $('.onboarding-collapsed', onboarding);
    var expanded = $('.onboarding-expanded', onboarding);
    if (localStorage.getItem('mais-onboarding-hidden') === '1') { onboarding.hidden = true; }
    $$('[data-onboarding="toggle"]', onboarding).forEach(function (b) {
      b.addEventListener('click', function () {
        var show = expanded.hasAttribute('hidden');
        expanded.hidden = !show;
        collapsed.hidden = show;
      });
    });
    var hide = $('[data-onboarding="hide"]', onboarding);
    if (hide) {
      hide.addEventListener('change', function () {
        try { localStorage.setItem('mais-onboarding-hidden', hide.checked ? '1' : '0'); } catch (e) {}
        onboarding.hidden = hide.checked;
      });
    }
  }

  /* ---------- modals ---------- */
  function openModal(id) {
    var m = document.getElementById(id);
    if (!m) { return; }
    m.hidden = false;
    document.body.classList.add('modal-open');
    var f = m.querySelector('input,textarea,select,button');
    if (f) { setTimeout(function () { try { f.focus(); } catch (e) {} }, 30); }
  }
  function closeModal(el) {
    var m = el && el.closest ? el.closest('.modal') : null;
    if (m) { m.hidden = true; }
    else { $$('.modal').forEach(function (x) { x.hidden = true; }); }
    if (!$$('.modal').some(function (x) { return !x.hidden; })) {
      document.body.classList.remove('modal-open');
    }
  }
  document.addEventListener('click', function (ev) {
    var opener = ev.target.closest('[data-open-modal]');
    if (opener) { ev.preventDefault(); openModal(opener.getAttribute('data-open-modal')); return; }
    if (ev.target.closest('[data-close-modal]')) { ev.preventDefault(); closeModal(ev.target); return; }
    var m = ev.target.closest('.modal');
    if (m && ev.target === m) { closeModal(m); }
  });
  document.addEventListener('keydown', function (ev) {
    if (ev.key === 'Escape') { closeModal(null); }
  });

  /* ---------- cards / diagnostics / source picker ---------- */
  $$('[data-toggle-card]').forEach(function (btn) {
    btn.addEventListener('click', function () {
      var card = btn.closest('.integration-card');
      var body = $('.integration-body', card);
      var open = body.hidden;
      body.hidden = !open;
      btn.textContent = open ? 'Свернуть' : 'Развернуть';
    });
  });
  var diagBtn = document.getElementById('diagnostics-btn');
  if (diagBtn) {
    diagBtn.addEventListener('click', function () {
      var p = document.getElementById('diagnostics-panel');
      p.hidden = !p.hidden;
      diagBtn.classList.toggle('active', !p.hidden);
    });
  }
  $$('[data-source-pick]').forEach(function (btn) {
    btn.addEventListener('click', function () {
      var src = btn.getAttribute('data-source-pick');
      closeModal(btn);
      openModal('connect-source');
      $$('[data-source-form]').forEach(function (f) {
        f.hidden = f.getAttribute('data-source-form') !== src;
      });
    });
  });

  /* ---------- copy ---------- */
  function copy(text, btn) {
    var done = function () {
      var old = btn && btn.textContent;
      if (btn) {
        btn.textContent = 'Скопировано';
        setTimeout(function () { btn.textContent = old; }, 1500);
      }
    };
    if (navigator.clipboard && navigator.clipboard.writeText) {
      navigator.clipboard.writeText(text).then(done, function () { fallback(text, done); });
    } else { fallback(text, done); }
  }
  function fallback(text, done) {
    var ta = document.createElement('textarea');
    ta.value = text; ta.style.position = 'fixed'; ta.style.top = '-1000px';
    document.body.appendChild(ta); ta.select();
    try { document.execCommand('copy'); } catch (e) {}
    document.body.removeChild(ta); done();
  }
  document.addEventListener('click', function (ev) {
    var t = ev.target.closest('[data-copy-target]');
    if (t) {
      var node = document.getElementById(t.getAttribute('data-copy-target'));
      copy(node ? node.textContent : '', t);
    }
    var tx = ev.target.closest('[data-copy-text]');
    if (tx) { copy(tx.getAttribute('data-copy-text'), tx); }
  });

  /* ---------- counters ---------- */
  $$('[data-counter]').forEach(function (area) {
    var wrap = area.closest('.form-group') || area.parentNode;
    var counter = wrap.querySelector('.char-counter');
    if (!counter) { return; }
    var max = area.getAttribute('maxlength') || '50000';
    var update = function () { counter.textContent = area.value.length + ' / ' + Number(max).toLocaleString('ru-RU'); };
    area.addEventListener('input', update); update();
  });

  /* ---------- filters ---------- */
  function filterIntegration() {
    var text = ($('[data-filter="integration-text"]') || {}).value || '';
    var source = ($('[data-filter="integration-source"]') || {}).value || '';
    var status = ($('[data-filter="integration-status"]') || {}).value || '';
    $$('#integration-list .integration-card').forEach(function (card) {
      var okText = card.textContent.toLowerCase().indexOf(text.toLowerCase()) >= 0;
      var okSource = !source || card.getAttribute('data-source') === source;
      var warn = card.querySelector('[data-tone="warning"]');
      var okStatus = !status || (status === 'attention' ? !!warn : !warn);
      card.hidden = !(okText && okSource && okStatus);
    });
  }
  ['integration-text', 'integration-source', 'integration-status'].forEach(function (name) {
    var el = $('[data-filter="' + name + '"]');
    if (el) { el.addEventListener('input', filterIntegration); }
  });
  var srcText = $('[data-filter="source-text"]');
  var srcCategory = $('[data-filter="source-category"]');
  function filterSources() {
    var q = (srcText && srcText.value || '').toLowerCase();
    var category = srcCategory && srcCategory.value || '';
    $$('.source-option').forEach(function (o) {
      o.hidden = o.textContent.toLowerCase().indexOf(q) < 0 ||
                 (category && o.getAttribute('data-category') !== category);
    });
  }
  if (srcText) { srcText.addEventListener('input', filterSources); }
  if (srcCategory) { srcCategory.addEventListener('change', filterSources); }

  var tokenText = $('[data-filter="token-text"]');
  function filterTokens() {
    var q = (tokenText && tokenText.value || '').toLowerCase();
    $$('[data-token-row]').forEach(function (row) {
      row.hidden = (row.getAttribute('data-text') || '').toLowerCase().indexOf(q) < 0;
    });
  }
  if (tokenText) { tokenText.addEventListener('input', filterTokens); }

  var activityText = $('[data-filter="activity-text"]');
  var activityOutcome = $('[data-filter="activity-outcome"]');
  function filterActivity() {
    var q = (activityText && activityText.value || '').toLowerCase();
    var outcome = activityOutcome && activityOutcome.value || '';
    $$('[data-activity-row]').forEach(function (row) {
      var ok = (row.getAttribute('data-text') || '').toLowerCase().indexOf(q) >= 0 &&
               (!outcome || row.getAttribute('data-outcome') === outcome);
      row.hidden = !ok;
    });
  }
  if (activityText) { activityText.addEventListener('input', filterActivity); }
  if (activityOutcome) { activityOutcome.addEventListener('change', filterActivity); }
  var actText = $('[data-filter="action-text"]');
  var actSource = $('[data-filter="action-source"]');
  function filterActions() {
    var q = (actText && actText.value || '').toLowerCase();
    var src = actSource && actSource.value || '';
    var shown = 0;
    $$('[data-action-row]').forEach(function (row) {
      var ok = row.getAttribute('data-text').toLowerCase().indexOf(q) >= 0 &&
               (!src || row.getAttribute('data-source') === src);
      row.hidden = !ok; if (ok) { shown++; }
    });
    var c = document.getElementById('actions-count');
    if (c) { c.textContent = 'Показано действий: ' + shown; }
  }
  if (actText) { actText.addEventListener('input', filterActions); }
  if (actSource) { actSource.addEventListener('change', filterActions); }

  $$('[data-reset-filters]').forEach(function (b) {
    b.addEventListener('click', function () {
      $$('.filters input, .filters select, .filters-panel input, .filters-panel select').forEach(function (f) {
        if (f.tagName === 'SELECT') { f.selectedIndex = 0; } else { f.value = ''; }
      });
      filterIntegration(); filterActions(); filterSources(); filterTokens(); filterActivity();
    });
  });

  /* ---------- generic API calls ---------- */
  function readForm(form) {
    var data = {};
    $$('input,textarea,select', form).forEach(function (el) {
      if (!el.name || el.disabled) { return; }
      if (el.type === 'checkbox') {
        if (el.name === 'account_ids') {
          data.account_ids = data.account_ids || [];
          if (el.checked) { data.account_ids.push(el.value); }
        } else if (el.checked) { data[el.name] = true; }
        return;
      }
      if (el.type === 'radio') {
        if (el.checked) { data[el.name] = el.value; }
        return;
      }
      data[el.name] = el.value;
    });
    return data;
  }
  function call(method, url, body) {
    return fetch(url, {
      method: method,
      headers: { 'Content-Type': 'application/json', 'Accept': 'application/json',
                 'X-CSRFToken': (document.querySelector('meta[name=csrf-token]') || {}).content || '' },
      body: method === 'GET' ? undefined : JSON.stringify(body || {})
    }).then(function (r) {
      return r.json().catch(function () { return {}; }).then(function (j) {
        if (!r.ok) { throw new Error(j.error || ('HTTP ' + r.status)); }
        return j;
      });
    });
  }

  document.addEventListener('submit', function (ev) {
    var form = ev.target.closest('form[data-api]');
    if (!form) { return; }
    ev.preventDefault();
    var tokenCreate = form.hasAttribute('data-token-create');
    var btn = form.querySelector('[type=submit]');
    if (btn) { btn.disabled = true; }
    call(form.getAttribute('data-method') || 'POST', form.getAttribute('data-api'), readForm(form))
      .then(function (res) {
        if (tokenCreate) {
          closeModal(form);
          var full = res.token || '';
          var prompt = 'Добавь MCP-сервер MAIS MCP:\n- URL: ' + location.origin + '/mcp\n- Authorization: Bearer ' + full;
          var config = '[mcp_servers."mais-mcp"]\nurl = "' + location.origin + '/mcp"\nhttp_headers = { Authorization = "Bearer ' + full + '" }';
          var t = document.getElementById('created-token');
          if (t) { t.textContent = full; }
          var p = document.getElementById('created-prompt'); if (p) { p.textContent = prompt; }
          var c = document.getElementById('created-config'); if (c) { c.textContent = config; }
          openModal('token-created');
        } else {
          location.reload();
        }
      })
      .catch(function (err) {
        if (btn) { btn.disabled = false; }
        window.alert('Не удалось сохранить: ' + err.message);
      });
  });

  /* ---------- Callibri: verify → choose project ---------- */
  document.querySelectorAll('[data-callibri-form]').forEach(function (form) {
    form.addEventListener('submit', function (ev) { ev.preventDefault(); });
    var tokenRef = null;
    var verify = form.querySelector('[data-callibri-verify]');
    var step = form.querySelector('.callibri-step');
    var select = form.querySelector('[data-callibri-sites]');
    verify.addEventListener('click', function () {
      var email = (form.querySelector('[name=user_email]') || {}).value || '';
      var token = (form.querySelector('[name=token]') || {}).value || '';
      var label = (form.querySelector('[name=label]') || {}).value || 'Callibri';
      if (!email.trim() || !token.trim()) {
        window.alert('Укажите email и API-токен Callibri');
        return;
      }
      verify.disabled = true;
      verify.textContent = 'Проверяю доступ…';
      call('POST', '/api/callibri/verify', { email: email.trim(), token: token, label: label })
        .then(function (res) {
          tokenRef = res.token_ref;
          select.innerHTML = '';
          res.sites.forEach(function (s) {
            var option = document.createElement('option');
            option.value = s.site_id;
            option.textContent = s.sitename + ' — site_id ' + s.site_id +
              (s.domains ? ' · ' + s.domains : '') + (s.active ? '' : ' · inactive');
            select.appendChild(option);
          });
          step.hidden = false;
          verify.textContent = 'Доступ подтверждён: ' + res.sites.length + ' проектов';
        })
        .catch(function (err) {
          verify.disabled = false;
          verify.textContent = 'Проверить доступ и получить проекты';
          window.alert('Проверка не прошла: ' + err.message);
        });
    });
    form.querySelector('[data-callibri-connect]').addEventListener('click', function () {
      if (!tokenRef || !select.value) {
        window.alert('Сначала проверьте доступ и выберите проект');
        return;
      }
      call('POST', '/api/callibri/connect', { token_ref: tokenRef, site_id: Number(select.value) })
        .then(function () { location.reload(); })
        .catch(function (err) { window.alert('Не удалось подключить: ' + err.message); });
    });
  });

  /* ---------- edit connection ---------- */
  var editForm = document.getElementById('edit-connection-form');
  $$('[data-edit-connection]').forEach(function (btn) {
    btn.addEventListener('click', function () {
      var id = btn.getAttribute('data-edit-connection');
      // Контекст (20–50 КБ) не кладётся в HTML списка: читаем карточку точечно.
      btn.disabled = true;
      call('GET', '/api/integrations/' + encodeURIComponent(id))
        .then(function (res) {
          editForm.setAttribute('data-api', '/api/integrations/' + encodeURIComponent(id));
          editForm.querySelector('[name=connection_id]').value = id;
          editForm.querySelector('[name=name]').value = res.label || '';
          editForm.querySelector('[name=context_md]').value = res.context_md || '';
          editForm.querySelector('[name=shared_account_id]').value = res.shared_account_id || '';
          var v = document.getElementById('edit-validation');
          if (v) { v.textContent = res.validation_message || 'Доступ ещё не подтверждён проверкой.'; }
          openModal('edit-integration');
        })
        .catch(function (e) { window.alert('Не удалось открыть аккаунт: ' + e.message); })
        .then(function () { btn.disabled = false; });
    });
  });
  var verifyBtn = $('[data-verify-current]');
  if (verifyBtn && editForm) {
    verifyBtn.addEventListener('click', function () {
      var id = editForm.querySelector('[name=connection_id]').value;
      call('POST', '/api/integrations/' + encodeURIComponent(id) + '/verify', {})
        .then(function (res) {
          var v = document.getElementById('edit-validation');
          if (v) { v.textContent = res.message || 'Проверка выполнена.'; }
        }).catch(function (e) { window.alert(e.message); });
    });
  }
  var editDelete = document.getElementById('edit-delete');
  if (editDelete && editForm) {
    editDelete.addEventListener('click', function () {
      var id = editForm.querySelector('[name=connection_id]').value;
      if (!window.confirm('Удалить аккаунт? Подключение будет отключено.')) { return; }
      call('DELETE', '/api/integrations/' + encodeURIComponent(id), {})
        .then(function () { location.reload(); })
        .catch(function (e) { window.alert(e.message); });
    });
  }
  document.addEventListener('click', function (ev) {
    var d = ev.target.closest('[data-delete-connection]');
    if (d) {
      if (!window.confirm('Удалить аккаунт?')) { return; }
      call('DELETE', '/api/integrations/' + encodeURIComponent(d.getAttribute('data-delete-connection')), {})
        .then(function () { location.reload(); }).catch(function (e) { window.alert(e.message); });
    }
    var v = ev.target.closest('[data-verify-connection]');
    if (v) {
      call('POST', '/api/integrations/' + encodeURIComponent(v.getAttribute('data-verify-connection')) + '/verify', {})
        .then(function (res) { window.alert(res.message || 'Проверка выполнена.'); })
        .catch(function (e) { window.alert(e.message); });
    }
    var r = ev.target.closest('[data-revoke-token]');
    if (r) {
      if (!window.confirm('Отозвать токен? Агент потеряет доступ.')) { return; }
      call('DELETE', '/api/tokens/' + encodeURIComponent(r.getAttribute('data-revoke-token')), {})
        .then(function () { location.reload(); }).catch(function (e) { window.alert(e.message); });
    }
    var p = ev.target.closest('[data-delete-project]');
    if (p) {
      if (!window.confirm('Удалить проект?')) { return; }
      call('DELETE', '/api/projects/' + encodeURIComponent(p.getAttribute('data-delete-project')), {})
        .then(function () { location.reload(); }).catch(function (e) { window.alert(e.message); });
    }
  });

  /* ---------- token details ---------- */
  $$('[data-token-details]').forEach(function (btn) {
    btn.addEventListener('click', function () {
      var id = btn.getAttribute('data-token-details');
      document.getElementById('details-name').textContent = btn.getAttribute('data-name') || '';
      document.getElementById('details-prefix').textContent = btn.getAttribute('data-prefix') || '';
      document.getElementById('details-created').textContent = (btn.getAttribute('data-created') || '').replace('T', ' ').slice(0, 19);
      document.getElementById('details-expires').textContent = btn.getAttribute('data-expires') || '—';
      var scopeEl = document.getElementById('details-scope');
      if (scopeEl) { scopeEl.textContent = btn.getAttribute('data-scope') || '—'; }
      document.getElementById('details-last').textContent = '—';
      var rev = document.getElementById('details-revoke');
      rev.setAttribute('data-revoke-token', id);
      openModal('token-details');
    });
  });
  var revokeInDetails = document.getElementById('details-revoke');
  if (revokeInDetails) {
    revokeInDetails.addEventListener('click', function () {
      var id = revokeInDetails.getAttribute('data-revoke-token');
      if (!id || !window.confirm('Отозвать токен?')) { return; }
      call('DELETE', '/api/tokens/' + encodeURIComponent(id), {})
        .then(function () { location.reload(); }).catch(function (e) { window.alert(e.message); });
    });
  }


  /* ---------- expiry field ---------- */
  var exp = document.getElementById('token-expiry');
  if (exp) {
    exp.addEventListener('change', function () {
      var field = exp.closest('form').querySelector('.expiry-field');
      field.hidden = !exp.checked;
    });
  }
})();
