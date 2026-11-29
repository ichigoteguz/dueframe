(() => {
  const storageKey = 'dueframe.appearance';
  const system = window.matchMedia('(prefers-color-scheme: dark)');
  const root = document.documentElement;
  const themeColor = document.querySelector('meta[name="theme-color"]');

  const normalize = (value) => value === 'dark' || value === 'light' ? value : 'system';
  let preference = 'system';
  try {
    preference = normalize(window.localStorage.getItem(storageKey));
  } catch {
    // The system theme still works when the browser disallows local storage.
  }

  function applyTheme() {
    const dark = preference === 'dark' || preference === 'system' && system.matches;
    root.dataset.theme = dark ? 'dark' : 'light';
    if (themeColor) themeColor.content = dark ? '#0c1613' : '#142b27';
  }

  applyTheme();
  system.addEventListener('change', applyTheme);

  document.addEventListener('DOMContentLoaded', () => {
    const choice = document.querySelector('[data-theme-choice]');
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
    window.addEventListener('storage', (event) => {
      if (event.key !== storageKey && event.key !== null) return;
      preference = normalize(event.newValue);
      choice.value = preference;
      applyTheme();
    });
  });
})();
