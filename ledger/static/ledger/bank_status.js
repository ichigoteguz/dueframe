// Poll only the status card so bank forms (including unsaved inputs) stay untouched.
const bankStatus = document.querySelector('[data-bank-refresh-live]');
if (bankStatus && bankStatus.querySelector('[data-refresh-active]')) {
  const error = bankStatus.querySelector('[data-bank-refresh-connection-error]');
  const refreshButton = document.querySelector('form[data-bank-refresh-form] button[type="submit"]');
  const pollBankRefresh = async () => {
    try {
      const response = await fetch(bankStatus.dataset.statusUrl, {cache: 'no-store', credentials: 'same-origin'});
      if (!response.ok || response.redirected) throw new Error('Status unavailable');
      const doc = new DOMParser().parseFromString(await response.text(), 'text/html');
      const next = doc.querySelector('[data-bank-refresh-card]');
      if (!next) throw new Error('Status unavailable');
      const card = bankStatus.querySelector('[data-bank-refresh-card]');
      if (card.outerHTML !== next.outerHTML) card.replaceWith(next);
      error.hidden = true;
      const active = next.hasAttribute('data-refresh-active');
      if (refreshButton) refreshButton.disabled = active;
      if (active) window.setTimeout(pollBankRefresh, 5000);
    } catch (problem) {
      error.hidden = false;
      window.setTimeout(pollBankRefresh, 5000);
    }
  };
  window.setTimeout(pollBankRefresh, 5000);
}
