// Calibration probe: summarises each participant tile instead of dumping its (huge, obfuscated) HTML.
// For every tile: the visible text and aria-labels inside it, and which elements/attributes/classes changed
// since the last sample. Talking toggles the active-speaker indicator, so it shows up as a change.
(() => {
  if (window.__mivaProbe) return;
  const TILE = '[data-participant-id]';
  const changes = new Map(); // tile id -> Map(descriptor -> count)

  const desc = (el, tile) => {
    if (el === tile) return 'TILE';
    let s = el.tagName.toLowerCase();
    const jsname = el.getAttribute('jsname');
    if (jsname) s += `[jsname="${jsname}"]`;
    return s;
  };
  const bump = (tile, key) => {
    const id = tile.getAttribute('data-participant-id');
    if (!changes.has(id)) changes.set(id, new Map());
    const m = changes.get(id);
    m.set(key, (m.get(key) || 0) + 1);
  };
  const short = (v) => (v == null ? '∅' : String(v).slice(0, 60));

  new MutationObserver((records) => {
    for (const r of records) {
      const el = r.target.nodeType === 1 ? r.target : r.target.parentElement;
      const tile = el && el.closest(TILE);
      if (!tile) continue;
      const d = desc(el, tile);
      if (r.type === 'attributes' && r.attributeName === 'class') {
        const before = new Set((r.oldValue || '').split(/\s+/).filter(Boolean));
        const after = new Set(el.classList);
        for (const c of after) if (!before.has(c)) bump(tile, `${d} +class ${c}`);
        for (const c of before) if (!after.has(c)) bump(tile, `${d} -class ${c}`);
      } else if (r.type === 'attributes') {
        if (r.attributeName === 'style') { bump(tile, `${d} style changed`); continue; }
        bump(tile, `${d} @${r.attributeName}: ${short(r.oldValue)} -> ${short(el.getAttribute(r.attributeName))}`);
      } else if (r.type === 'childList') {
        for (const n of r.addedNodes) if (n.nodeType === 1) bump(tile, `${d} +child ${desc(n, tile)}`);
        for (const n of r.removedNodes) if (n.nodeType === 1) bump(tile, `${d} -child ${desc(n, tile)}`);
      }
    }
  }).observe(document.documentElement, { subtree: true, childList: true, attributes: true, attributeOldValue: true });

  window.__mivaProbe = () => {
    const out = [...document.querySelectorAll(TILE)].map((tile) => {
      const id = tile.getAttribute('data-participant-id');
      const texts = [], labels = [];
      for (const el of [tile, ...tile.querySelectorAll('*')]) {
        if (['SCRIPT', 'STYLE', 'SVG', 'PATH'].includes(el.tagName.toUpperCase())) continue;
        const own = [...el.childNodes].filter((n) => n.nodeType === 3).map((n) => n.textContent.trim()).join(' ').trim();
        if (own && texts.length < 20) texts.push({ el: desc(el, tile), cls: el.className.toString().slice(0, 40), text: own.slice(0, 60) });
        const aria = el.getAttribute('aria-label') || el.getAttribute('data-tooltip');
        if (aria && labels.length < 20) labels.push({ el: desc(el, tile), label: aria.slice(0, 80) });
      }
      const m = changes.get(id) || new Map();
      const changed = [...m.entries()].sort((a, b) => b[1] - a[1]).slice(0, 25).map(([k, n]) => ({ change: k, count: n }));
      return { id, texts, labels, changed };
    });
    changes.clear();
    return out;
  };
})();
