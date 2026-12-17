/* MAIS MCP shared UI: theme (system/light/dark) + copy buttons. */
(function () {
  var root = document.documentElement;
  var THEMES = ['system', 'light', 'dark'];
  var BG = { light: '#fbfbfb', dark: '#0c0c0c' };
  var media = window.matchMedia ? window.matchMedia('(prefers-color-scheme: dark)') : null;

  function stored() {
    try {
      var value = localStorage.getItem('mais-theme');
      return THEMES.indexOf(value) >= 0 ? value : 'system';
    } catch (e) { return 'system'; }
  }

  function resolved(theme) {
    if (theme === 'light' || theme === 'dark') { return theme; }
    return media && media.matches ? 'dark' : 'light';
  }

  function sync(theme) {
    var mode = resolved(theme);
    root.setAttribute('data-theme', theme);
    root.setAttribute('data-resolved-theme', mode);
    var metas = document.querySelectorAll('meta[name="theme-color"]');
    for (var i = 0; i < metas.length; i++) { metas[i].setAttribute('content', BG[mode]); }
    var buttons = document.querySelectorAll('.theme-toggle');
    var label = theme === 'system' ? 'Тема: системная' : (theme === 'light' ? 'Тема: светлая' : 'Тема: тёмная');
    for (var j = 0; j < buttons.length; j++) {
      buttons[j].setAttribute('aria-label', label);
      buttons[j].setAttribute('title', label);
      buttons[j].setAttribute('aria-pressed', mode === 'light' ? 'true' : 'false');
    }
  }

  function setTheme(theme) {
    try { localStorage.setItem('mais-theme', theme); } catch (e) { /* private mode */ }
    sync(theme);
  }

  sync(stored());
  var toggles = document.querySelectorAll('.theme-toggle');
  for (var i = 0; i < toggles.length; i++) {
    toggles[i].addEventListener('click', function () {
      var next = THEMES[(THEMES.indexOf(stored()) + 1) % THEMES.length];
      setTheme(next);
    });
  }
  if (media && media.addEventListener) {
    media.addEventListener('change', function () { sync(stored()); });
  }

  /* chart interactions: series cards, hover legend, time cursor */
  var chartTip = null;
  function ensureChartTip() {
    if (chartTip) { return chartTip; }
    chartTip = document.createElement('div');
    chartTip.className = 'chart-tooltip';
    document.body.appendChild(chartTip);
    return chartTip;
  }
  function hideChartTip() { if (chartTip) { chartTip.classList.remove('on'); } }
  function moveChartTip(ev) {
    if (!chartTip || !ev) { return; }
    chartTip.style.left = Math.min(ev.clientX + 14, window.innerWidth - 250) + 'px';
    chartTip.style.top = Math.min(ev.clientY + 14, window.innerHeight - 160) + 'px';
  }
  function placeChartTip(x, y) {
    if (!chartTip) { return; }
    chartTip.style.left = Math.min(x + 14, window.innerWidth - 250) + 'px';
    chartTip.style.top = Math.min(y + 14, window.innerHeight - 160) + 'px';
  }
  function buildChartTip(kind, title, total, rows, activeCode) {
    var tip = ensureChartTip();
    tip.textContent = '';
    var head = document.createElement('div');
    head.className = 'chart-tip-head';
    var label = document.createElement('b');
    label.textContent = title || kind || '';
    var sum = document.createElement('span');
    sum.textContent = total || '';
    head.appendChild(label);
    head.appendChild(sum);
    tip.appendChild(head);
    rows.forEach(function (item) {
      var row = document.createElement('div');
      row.className = 'chart-tip-row' + (item.code === activeCode ? ' is-active' : '');
      var swatch = document.createElement('i');
      swatch.style.background = item.color || 'currentColor';
      var name = document.createElement('span');
      name.textContent = item.label || item.code || '';
      var value = document.createElement('b');
      value.textContent = item.value || '';
      row.appendChild(swatch);
      row.appendChild(name);
      row.appendChild(value);
      tip.appendChild(row);
    });
    tip.classList.add('on');
  }

  document.querySelectorAll('[data-chart-scope]').forEach(function (scope) {
    var bars = Array.prototype.slice.call(scope.querySelectorAll('.chart-bar'));
    var segs = Array.prototype.slice.call(scope.querySelectorAll('.chart-seg'));
    var cards = Array.prototype.slice.call(scope.querySelectorAll('[data-chart-card]'));
    var cursor = scope.querySelector('.chart-cursor');
    var line = scope.querySelector('.chart-cursor-line');
    var chart = scope.querySelector('.data-chart') || scope;
    var pinned = null;

    function cardMap() {
      var map = {};
      cards.forEach(function (card) {
        var dot = card.querySelector('.chart-card-dot');
        map[card.getAttribute('data-chart-card')] = {
          label: (card.querySelector('.chart-card-name') || {}).textContent || '',
          total: (card.querySelector('.chart-card-total') || {}).textContent || '',
          share: (card.querySelector('.chart-card-share') || {}).textContent || '',
          color: dot ? getComputedStyle(dot).backgroundColor : ''
        };
      });
      return map;
    }

    function apply(code) {
      var active = code || pinned;
      segs.forEach(function (seg) {
        var on = !!active && seg.getAttribute('data-code') === active;
        seg.classList.toggle('is-dim', !!active && !on);
        seg.classList.toggle('is-active', on);
      });
      cards.forEach(function (card) {
        var on = !!active && card.getAttribute('data-chart-card') === active;
        card.classList.toggle('is-active', on);
        card.setAttribute('aria-pressed', on ? 'true' : 'false');
      });
    }

    function clearColumn() {
      scope.classList.remove('chart-column-active');
      bars.forEach(function (bar) { bar.classList.remove('is-column-hover'); });
    }
    function setColumn(bar) {
      scope.classList.add('chart-column-active');
      bars.forEach(function (b) { b.classList.toggle('is-column-hover', b === bar); });
    }

    function seriesTip(card, ev) {
      var code = card.getAttribute('data-chart-card');
      var map = cardMap();
      var rows = cards.map(function (c) {
        var key = c.getAttribute('data-chart-card');
        return {label: map[key].label, value: map[key].total + ' · ' + map[key].share,
                color: map[key].color, code: key};
      });
      buildChartTip('Серия', map[code].label, map[code].total, rows, code);
      if (ev && ev.clientX) { moveChartTip(ev); }
      else { var box = card.getBoundingClientRect(); placeChartTip(box.left, box.bottom + 8); }
    }

    function barTip(bar, code, ev) {
      var map = cardMap();
      var rows = Array.prototype.slice.call(bar.querySelectorAll('.chart-seg')).map(function (seg) {
        var key = seg.getAttribute('data-code');
        return {label: (map[key] && map[key].label) || key,
                value: seg.getAttribute('data-value') || '',
                color: seg.getAttribute('fill') || '', code: key};
      });
      buildChartTip('Дата', bar.getAttribute('data-date-label') || bar.getAttribute('data-date') || '',
                    bar.getAttribute('data-total') || '', rows, code);
      if (ev && ev.clientX) { moveChartTip(ev); }
    }

    function showCursor(bar) {
      if (!cursor || !line) { return; }
      var box = chart.getBoundingClientRect();
      var rect = bar.getBoundingClientRect();
      var left = rect.left + rect.width / 2 - box.left;
      cursor.style.left = left + 'px';
      cursor.querySelector('b').textContent = bar.getAttribute('data-total') || '';
      cursor.querySelector('span').textContent = bar.getAttribute('data-date-label') || bar.getAttribute('data-date') || '';
      cursor.hidden = false;
      line.style.left = left + 'px';
      line.hidden = false;
      scope.classList.add('chart-hover');
    }
    function hideCursor() {
      if (cursor) { cursor.hidden = true; }
      if (line) { line.hidden = true; }
      scope.classList.remove('chart-hover');
    }

    cards.forEach(function (card) {
      var code = card.getAttribute('data-chart-card');
      card.addEventListener('mouseenter', function (ev) { clearColumn(); apply(code); seriesTip(card, ev); });
      card.addEventListener('mousemove', moveChartTip);
      card.addEventListener('mouseleave', function () { apply(null); hideChartTip(); });
      card.addEventListener('focus', function () { clearColumn(); apply(code); seriesTip(card, null); });
      card.addEventListener('blur', function () { apply(null); hideChartTip(); });
      card.addEventListener('click', function () {
        pinned = pinned === code ? null : code;
        apply(pinned);
        if (!pinned) { hideChartTip(); }
      });
    });

    bars.forEach(function (bar) {
      bar.addEventListener('mouseenter', function (ev) {
        var seg = ev.target && ev.target.closest ? ev.target.closest('.chart-seg') : null;
        var code = seg ? seg.getAttribute('data-code') : null;
        bar.classList.toggle('is-segment-hover', !!seg);
        if (seg) { clearColumn(); } else { setColumn(bar); }
        apply(code);
        barTip(bar, code, ev);
        showCursor(bar);
      });
      bar.addEventListener('mousemove', function (ev) {
        var overSeg = ev.target && ev.target.closest ? ev.target.closest('.chart-seg') : null;
        var wasSegment = bar.classList.contains('is-segment-hover');
        bar.classList.toggle('is-segment-hover', !!overSeg);
        if (overSeg) {
          clearColumn();
        } else {
          setColumn(bar);
        }
        if (wasSegment && !overSeg) {
          apply(null);
          barTip(bar, null, ev);
        }
        moveChartTip(ev);
      });
      bar.addEventListener('mouseleave', function () {
        bar.classList.remove('is-segment-hover');
        clearColumn();
        apply(null);
        hideChartTip();
        hideCursor();
      });
      bar.querySelectorAll('.chart-seg').forEach(function (seg) {
        seg.addEventListener('mouseenter', function (ev) {
          bar.classList.add('is-segment-hover');
          clearColumn();
          apply(seg.getAttribute('data-code'));
          barTip(bar, seg.getAttribute('data-code'), ev);
        });
      });
    });
  });

  /* generic tabs: [data-tabs] + [data-tab] + [data-panel] */
  document.querySelectorAll('[data-tabs]').forEach(function (tabs) {
    var scope = tabs.closest('[data-tabs-scope]') || tabs.closest('.data-block') || document;
    var buttons = tabs.querySelectorAll('[data-tab]');
    buttons.forEach(function (btn) {
      btn.addEventListener('click', function () {
        buttons.forEach(function (b) { b.classList.toggle('active', b === btn); });
        scope.querySelectorAll('[data-panel]').forEach(function (panel) {
          panel.hidden = panel.getAttribute('data-panel') !== btn.getAttribute('data-tab');
        });
        var chartScope = tabs.closest('[data-chart-scope]');
        if (chartScope) {
          chartScope.querySelectorAll('.chart-seg').forEach(function (seg) {
            seg.classList.remove('is-dim', 'is-active');
          });
          chartScope.querySelectorAll('.chart-cursor,.chart-cursor-line').forEach(function (el) {
            el.hidden = true;
          });
          chartScope.classList.remove('chart-hover');
          chartScope.querySelectorAll('[data-chart-card]').forEach(function (card) {
            card.classList.remove('is-active');
            card.setAttribute('aria-pressed', 'false');
          });
          chartScope.classList.remove('chart-column-active');
          chartScope.querySelectorAll('.chart-bar').forEach(function (bar) {
            bar.classList.remove('is-segment-hover', 'is-column-hover');
          });
        }
      });
    });
  });

  function copyFallback(text, done) {
    var ta = document.createElement('textarea');
    ta.value = text;
    ta.setAttribute('readonly', '');
    ta.style.position = 'fixed';
    ta.style.top = '-1000px';
    ta.style.opacity = '0';
    document.body.appendChild(ta);
    ta.select();
    try { document.execCommand('copy'); } catch (e) { /* ignore */ }
    document.body.removeChild(ta);
    done();
  }

  var copyButtons = document.querySelectorAll('[data-copy]');
  for (var j = 0; j < copyButtons.length; j++) {
    copyButtons[j].addEventListener('click', function () {
      var target = document.querySelector(this.getAttribute('data-copy'));
      if (!target) { return; }
      var text = target.textContent || '';
      var btn = this;
      var label = btn.textContent;
      function done() {
        btn.textContent = 'Скопировано';
        btn.classList.add('copied');
        setTimeout(function () {
          btn.textContent = label;
          btn.classList.remove('copied');
        }, 1500);
      }
      if (navigator.clipboard && navigator.clipboard.writeText) {
        navigator.clipboard.writeText(text).then(done, function () { copyFallback(text, done); });
      } else {
        copyFallback(text, done);
      }
    });
  }

  document.addEventListener('click', function (e) {
    var t = e.target;
    if (!t || !t.closest) { return; }
    var open = t.closest('#setup-modal-open');
    if (open) {
      var m = document.getElementById('setup-modal');
      if (m) { m.hidden = false; }
      return;
    }
    var close = t.closest('#setup-modal-close');
    if (close) {
      var m2 = document.getElementById('setup-modal');
      if (m2) { m2.hidden = true; }
      return;
    }
    var reload = t.closest('[data-action="reload-page"]');
    if (reload) { location.reload(); }
  });
})();
