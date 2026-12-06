const updateSection = document.querySelector('[data-update-status]');

if (updateSection && (updateSection.dataset.updateQueued === 'yes' ||
    ['checking', 'installing', 'restarting'].includes(updateSection.dataset.updatePhase))) {
  const message = document.querySelector('#update-message');
  async function checkProgress() {
    try {
      const response = await fetch(updateSection.dataset.updateStatus, { cache: 'no-store' });
      if (response.redirected) {
        window.location.assign(response.url);
        return;
      }
      if (!response.ok) throw new Error();
      const status = await response.json();
      if (!status.queued && !['checking', 'installing', 'restarting'].includes(status.phase)) {
        window.location.reload();
        return;
      }
      if (status.message) message.textContent = status.message;
    } catch {
      message.textContent = 'Waiting for Dueframe to reconnect…';
    }
    window.setTimeout(checkProgress, 2500);
  }
  window.setTimeout(checkProgress, 2500);
}
