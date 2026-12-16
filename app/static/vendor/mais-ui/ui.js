export async function copyText(text) {
  try { await navigator.clipboard.writeText(text); return true; } catch {}
  try {
    const ta = document.createElement('textarea'); ta.value = text; ta.style.position='fixed'; ta.style.opacity='0';
    document.body.appendChild(ta); ta.select(); document.execCommand('copy'); ta.remove(); return true;
  } catch { return false; }
}

function fmtBytes(n) {
  if (!Number.isFinite(n) || n < 0) return '';
  if (n < 1024) return n + ' B';
  if (n < 1024 * 1024) return Math.ceil(n / 1024) + ' KB';
  return (n / (1024 * 1024)).toFixed(1) + ' MB';
}

function bindUpload(zone) {
  if (zone.dataset.maisUploadBound) return;
  zone.dataset.maisUploadBound = '1';
  const input = zone.querySelector('input[type="file"]');
  const meta = zone.querySelector('[data-mais-upload-meta], .mais-upload-meta');
  const setMeta = () => {
    if (!meta || !input) return;
    const files = Array.from(input.files || []);
    meta.textContent = files.length ? files.map(f => `${f.name} (${fmtBytes(f.size)})`).join(', ') : (meta.dataset.empty || 'Файл не выбран');
  };
  if (input) input.addEventListener('change', setMeta);
  ['dragenter', 'dragover'].forEach(evt => zone.addEventListener(evt, (e) => { e.preventDefault(); zone.classList.add('is-dragover'); }));
  ['dragleave', 'drop'].forEach(evt => zone.addEventListener(evt, (e) => { e.preventDefault(); zone.classList.remove('is-dragover'); }));
  zone.addEventListener('drop', (e) => {
    if (!input) return;
    const files = e.dataTransfer && e.dataTransfer.files;
    if (files && files.length) { input.files = files; input.dispatchEvent(new Event('change', { bubbles: true })); }
  });
  setMeta();
}

export function initUI(root = document) {
  // Upload zones
  root.querySelectorAll?.('[data-mais-upload], .mais-upload').forEach(bindUpload);

  // Secret toggle
  root.addEventListener("click", (e) => {
    const toggle = e.target.closest('[data-mais-secret-toggle]');
    if (toggle) {
      const id = toggle.getAttribute('data-mais-secret-toggle');
      const input = id ? root.querySelector('#' + CSS.escape(id)) : toggle.closest('.mais-secret, .mais-token-value')?.querySelector('input');
      if (input) {
        const show = input.type === 'password';
        input.type = show ? 'text' : 'password';
        toggle.textContent = show ? 'Скрыть' : 'Показать';
        toggle.setAttribute('aria-pressed', show ? 'true' : 'false');
      }
      return;
    }
  });

  // Tabs
  root.addEventListener("click", (e) => {
    const tab = e.target.closest("[data-mais-tab]");
    if (tab) {
      const group = tab.closest("[data-mais-tabs]");
      if (!group) return;
      const name = tab.getAttribute("data-mais-tab");
      group.querySelectorAll("[data-mais-tab]").forEach(t => {
        const on = t.getAttribute("data-mais-tab") === name;
        t.setAttribute("aria-selected", on ? "true" : "false");
        t.tabIndex = on ? 0 : -1;
      });
      const scope = group.parentElement || root;
      scope.querySelectorAll("[data-mais-tabpanel]").forEach(p => {
        p.hidden = p.getAttribute("data-mais-tabpanel") !== name;
      });
      return;
    }

    // Modal
    const open = e.target.closest("[data-mais-modal-open]");
    if (open) {
      const id = open.getAttribute("data-mais-modal-open");
      const dlg = root.getElementById(id);
      if (dlg && typeof dlg.showModal === "function") dlg.showModal();
      return;
    }
    const close = e.target.closest("[data-mais-modal-close]");
    if (close) {
      const dlg = close.closest("dialog");
      if (dlg) dlg.close();
    }

    // Copy
    const copy = e.target.closest("[data-mais-copy]");
    if (copy) {
      const target = copy.getAttribute("data-mais-copy");
      let text = target;
      if (target && target.startsWith("#")) {
        const el = root.querySelector(target);
        text = el ? el.textContent : "";
      } else if (!target) {
        const block = copy.closest(".mais-codeblock");
        text = block ? block.querySelector("pre")?.textContent || "" : "";
      }
      copyText(text || "").then(ok => {
        const old = copy.textContent;
        const okText = copy.getAttribute("data-mais-copy-success") || "Скопировано";
        const errText = copy.getAttribute("data-mais-copy-error") || "Ошибка";
        copy.textContent = ok ? okText : errText;
        setTimeout(() => { copy.textContent = old; }, 1200);
      });
    }
  });

  // Close dialog on backdrop click
  root.addEventListener("click", (e) => {
    const dlg = e.target;
    if (dlg instanceof HTMLDialogElement && dlg.matches(".mais-modal")) {
      const r = dlg.getBoundingClientRect();
      const inside = e.clientX >= r.left && e.clientX <= r.right && e.clientY >= r.top && e.clientY <= r.bottom;
      if (!inside) dlg.close();
    }
  });
}
