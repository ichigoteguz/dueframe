(() => {
  const storageKey = 'dueframe.appearance';
  const system = window.matchMedia('(prefers-color-scheme: dark)');
  const root = document.documentElement;
  const themeColor = document.querySelector('meta[name="theme-color"]');

  const normalize = (value) => ['dark', 'light', 'clara'].includes(value) ? value : 'system';
  let preference = 'system';
  try {
    preference = normalize(window.localStorage.getItem(storageKey));
  } catch {
    // The system theme still works when the browser disallows local storage.
  }

  function applyTheme() {
    const clara = preference === 'clara';
    const dark = clara || preference === 'dark' || preference === 'system' && system.matches;
    root.dataset.theme = dark ? 'dark' : 'light';
    if (clara) root.dataset.appearance = 'clara';
    else delete root.dataset.appearance;
    if (themeColor) themeColor.content = clara ? '#102420' : dark ? '#0c1613' : '#142b27';
  }

  applyTheme();
  system.addEventListener('change', applyTheme);

  document.addEventListener('DOMContentLoaded', () => {
    // Let the form or records reclaim the illustration's space if it fails to load.
    for (const art of document.querySelectorAll('.clara-welcome img, .clara-scene img')) {
      const collapse = () => { art.parentElement.hidden = true; };
      art.addEventListener('error', collapse, { once: true });
      if (art.complete && !art.naturalWidth) collapse();
    }
    const choice = document.querySelector('[data-theme-choice]');
    window.addEventListener('storage', (event) => {
      if (event.key !== storageKey && event.key !== null) return;
      preference = normalize(event.newValue);
      if (choice) choice.value = preference;
      applyTheme();
    });
    if (!choice) return;
    choice.value = preference;
    choice.closest('label').hidden = false;
    choice.addEventListener('change', () => {
      preference = normalize(choice.value);
      applyTheme();
      try {
        window.localStorage.setItem(storageKey, preference);
      } catch {
        // Apply the choice to this page even when it cannot be saved.
      }
    });
  });
})();
