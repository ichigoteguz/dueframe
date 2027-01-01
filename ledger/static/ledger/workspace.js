// Keep a tab's working position through server-rendered saves, refreshes and
// nested Back/Cancel links. Never store field contents, bank responses or HTML.
(() => {
  const main = document.querySelector('main.main');
  if (!main) return;
  const storageKey = 'dueframe.workspace.v1';
  const pageKey = url => url.pathname + url.search + url.hash;
  const here = pageKey(location);
  const maxAge = 12 * 60 * 60 * 1000;
  const details = () => [...main.querySelectorAll('details[data-workspace-details], details[id]')]
    .filter(el => !el.matches('[data-totals-visibility]'));
  const detailKey = el => el.dataset.workspaceDetails || el.id;
  const tables = () => [...main.querySelectorAll('.table-scroll')];
  const anchors = () => [...main.querySelectorAll('[data-workspace-anchor]')];
  let skipSave = false;
  let submitted = false;
  let clickedAnchor = null;
  let userInteracted = false;

  const read = () => {
    try {
      const stored = JSON.parse(sessionStorage.getItem(storageKey) || '[]');
      return Array.isArray(stored) ? stored.filter(entry =>
        typeof entry.key === 'string' && Number.isFinite(entry.at) &&
        Date.now() - entry.at < maxAge) : [];
    } catch { return []; }
  };
  const write = entries => {
    try { sessionStorage.setItem(storageKey, JSON.stringify(entries.slice(0, 32))); }
    catch { /* Private browsing or blocked storage: normal navigation still works. */ }
  };
  const snapshot = (preferred) => {
    const visible = anchors().filter(el => {
      const rect = el.getBoundingClientRect();
      return rect.height && rect.bottom > 0 && rect.top < innerHeight;
    });
    const anchor = preferred && visible.includes(preferred) ? preferred
      : visible.sort((a, b) =>
        Math.abs(a.getBoundingClientRect().top) - Math.abs(b.getBoundingClientRect().top))[0];
    return {
      key: here, at: Date.now(), x: scrollX, y: scrollY,
      anchor: anchor?.dataset.workspaceAnchor,
      offset: anchor?.getBoundingClientRect().top,
      open: details().filter(el => el.open).map(detailKey),
      tables: tables().map(el => el.scrollLeft),
    };
  };
  const save = preferred => {
    if (skipSave) return;
    const state = snapshot(preferred);
    write([state, ...read().filter(entry => entry.key !== here)]);
    // Native back/forward should prefer the particular entry rather than the
    // latest visit to the same URL. Keep other history state intact.
    try { history.replaceState({...history.state, dueframeWorkspace: state}, ''); }
    catch { /* sessionStorage remains the fallback. */ }
  };
  const navigation = performance.getEntriesByType('navigation')[0]?.type;
  const entryState = navigation === 'back_forward' ? history.state?.dueframeWorkspace : null;
  const prior = entryState?.key === here ? entryState : read().find(entry => entry.key === here);

  // Explicit fragments have priority (e.g. links to setup guide sections).
  if ('scrollRestoration' in history && !location.hash) history.scrollRestoration = 'manual';
  const restore = () => {
    if (!prior || location.hash || userInteracted) return;
    for (const el of details()) {
      if (prior.open?.includes(detailKey(el))) el.open = true;
    }
    tables().forEach((el, index) => {
      if (Number.isFinite(prior.tables?.[index])) el.scrollLeft = prior.tables[index];
    });
    let y = prior.y;
    const anchor = anchors().find(el => el.dataset.workspaceAnchor === prior.anchor);
    if (anchor && Number.isFinite(prior.offset)) {
      const rect = anchor.getBoundingClientRect();
      if (rect.height) {
        // Keep at least part of the section visible if its contents shrank.
        const offset = Math.max(prior.offset, -Math.max(0, rect.height - 48));
        y = scrollY + rect.top - offset;
      }
    }
    if (Number.isFinite(y)) window.scrollTo({left: prior.x || 0, top: Math.max(0, y), behavior: 'instant'});
  };
  restore();
  window.addEventListener('pageshow', event => {
    // A bfcache restoration already retains the live DOM and viewport.
    if (!event.persisted) restore();
    submitted = false;
    skipSave = false;
  });
  for (const event of ['pointerdown', 'keydown', 'wheel', 'touchstart']) {
    window.addEventListener(event, () => { userInteracted = true; }, {passive: true});
  }
  document.addEventListener('submit', event => {
    if (event.defaultPrevented || !(event.target instanceof HTMLFormElement)) return;
    const form = event.target;
    const target = new URL(event.submitter?.getAttribute('formaction') || form.action, location.href);
    if (target.origin !== location.origin || (form.target && form.target !== '_self')) return;
    if (form.closest('.nav-footer') && form.method.toLowerCase() === 'post') {
      skipSave = true;
      try { sessionStorage.removeItem(storageKey); } catch { /* optional storage */ }
      return;
    }
    save(event.submitter?.closest('[data-workspace-anchor]'));
    submitted = true;
  });
  // Explicit primary navigation starts the selected section at the top; ordinary
  // in-workflow links, return links and reloads resume their exact saved URL.
  document.addEventListener('click', event => {
    if (event.defaultPrevented || event.button !== 0 || event.ctrlKey || event.metaKey || event.shiftKey || event.altKey) return;
    const link = event.target.closest('a[href]');
    if (!link || (link.target && link.target !== '_self')) return;
    const url = new URL(link.href);
    if (url.origin !== location.origin) return;
    if (!link.closest('#navigation, .brand')) {
      clickedAnchor = link.closest('[data-workspace-anchor]');
      return;
    }
    const key = pageKey(url);
    write(read().filter(entry => entry.key !== key));
    if (key === here) skipSave = true;
  });
  window.addEventListener('pagehide', () => {
    if (!submitted) save(clickedAnchor);
  });
})();
