const menu = document.querySelector('.menu-toggle');
if (menu) {
  menu.hidden = false;
  menu.addEventListener('click', () => {
    menu.setAttribute('aria-expanded', String(menu.getAttribute('aria-expanded') !== 'true'));
  });
}

// Native popovers escape clipped panels and provide Escape, light dismissal and
// focus return. Keep them near the question, including at high zoom.
for (const trigger of document.querySelectorAll('.help-trigger')) {
  const panel = document.getElementById(trigger.getAttribute('popovertarget'));
  const position = () => {
    const box = trigger.getBoundingClientRect();
    const edge = 12;
    const right = document.documentElement.clientWidth - panel.offsetWidth - edge;
    const bottom = window.innerHeight - panel.offsetHeight - edge;
    const top = box.bottom + 6 <= bottom ? box.bottom + 6 : box.top - panel.offsetHeight - 6;
    panel.style.left = Math.max(edge, Math.min(box.left - 12, right)) + 'px';
    panel.style.top = Math.max(edge, Math.min(top, bottom)) + 'px';
  };
  const setOpen = open => {
    trigger.setAttribute('aria-expanded', String(open));
    if (open) {
      position();
      window.addEventListener('resize', position);
      window.addEventListener('scroll', position, true);
    } else {
      window.removeEventListener('resize', position);
      window.removeEventListener('scroll', position, true);
    }
  };
  if ('showPopover' in panel) {
    panel.addEventListener('toggle', event => setOpen(event.newState === 'open'));
  } else {
    panel.hidden = true;
    const toggle = open => {
      panel.hidden = !open;
      setOpen(open);
    };
    trigger.addEventListener('click', () => toggle(panel.hidden));
    panel.querySelector('.help-close').addEventListener('click', () => { toggle(false); trigger.focus(); });
    document.addEventListener('click', event => {
      if (!panel.hidden && !panel.contains(event.target) && !trigger.contains(event.target)) toggle(false);
    });
    document.addEventListener('keydown', event => {
      if (!panel.hidden && event.key === 'Escape') { toggle(false); trigger.focus(); }
    });
  }
}

const preview = document.querySelector('.guide-preview');
if (preview) {
  const openTask = () => {
    const task = document.getElementById(location.hash.slice(1));
    if (task?.matches('.guide-entry')) {
      task.open = true;
      task.scrollIntoView();
    }
  };
  openTask();
  window.addEventListener('hashchange', openTask);
}
if (preview && typeof preview.showModal === 'function') {
  const photo = preview.querySelector('img');
  const zoom = preview.querySelector('[data-zoom]');
  zoom.addEventListener('click', () => {
    const enlarged = photo.classList.toggle('full-size');
    zoom.textContent = enlarged ? 'Fit to window' : 'Zoom in';
  });
  for (const link of document.querySelectorAll('.guide-image')) {
    link.addEventListener('click', event => {
      if (event.ctrlKey || event.metaKey || event.shiftKey || event.altKey) return;
      event.preventDefault();
      photo.src = link.href;
      photo.alt = link.querySelector('img').alt;
      photo.classList.remove('full-size');
      zoom.textContent = 'Zoom in';
      preview.querySelector('a').href = link.href;
      preview.querySelector('h2').textContent = link.dataset.title;
      preview.showModal();
    });
  }
  preview.addEventListener('click', event => {
    if (event.target === preview) preview.close();
  });
}

const totalsVisibility = document.querySelector('[data-totals-visibility]');
if (totalsVisibility) {
  const storageKey = `dueframe.totals.${totalsVisibility.dataset.totalsVisibility}`;
  const options = [...totalsVisibility.querySelectorAll('input[type="checkbox"]')];
  const totals = document.querySelectorAll('[data-total-display]');
  let saved = '';
  try {
    saved = window.localStorage.getItem(storageKey) || '';
  } catch {
    // The controls still work when browser storage is unavailable.
  }

  const hiddenTotals = new Set(saved.split(','));
  for (const option of options) option.checked = !hiddenTotals.has(option.value);
  const applyVisibility = () => {
    const hidden = new Set(options.filter(option => !option.checked).map(option => option.value));
    for (const total of totals) total.hidden = hidden.has(total.dataset.totalDisplay);
    return hidden;
  };
  applyVisibility();
  totalsVisibility.hidden = false;

  totalsVisibility.addEventListener('change', () => {
    const hidden = applyVisibility();
    try {
      window.localStorage.setItem(storageKey, [...hidden].join(','));
    } catch {
      // Keep the selection active on this page.
    }
  });
  document.addEventListener('click', event => {
    if (totalsVisibility.open && !totalsVisibility.contains(event.target)) totalsVisibility.open = false;
  });
  totalsVisibility.addEventListener('keydown', event => {
    if (totalsVisibility.open && event.key === 'Escape') {
      totalsVisibility.open = false;
      totalsVisibility.querySelector('summary').focus();
    }
  });
}

const accountKind = document.querySelector('[data-account-kind]');
if (accountKind) {
  const accountFields = accountKind.form.querySelectorAll('[data-account-kinds]');
  const newKindBase = accountKind.form.querySelector('[data-account-kind-base]');
  const updateAccountFields = () => {
    const selection = accountKind.value;
    const baseKind = selection === 'new' ? newKindBase.value : selection.split(':')[0];
    for (const field of accountFields) {
      const allowedKinds = field.dataset.accountKinds.split(' ');
      const applies = allowedKinds.includes(selection) || allowedKinds.includes(baseKind);
      field.toggleAttribute('data-account-hidden', !applies);
      field.disabled = !applies;
    }
  };
  accountKind.addEventListener('change', updateAccountFields);
  newKindBase.addEventListener('change', updateAccountFields);
  updateAccountFields();
}

const recurrenceFrequency = document.querySelector('[data-recurrence-frequency]');
if (recurrenceFrequency) {
  const recurrenceFields = recurrenceFrequency.form.querySelectorAll('[data-recurrence-frequencies]');
  const updateRecurrenceFields = () => {
    for (const field of recurrenceFields) {
      const applies = field.dataset.recurrenceFrequencies.split(' ').includes(recurrenceFrequency.value);
      field.toggleAttribute('data-recurrence-hidden', !applies);
      field.disabled = !applies;
    }
  };
  recurrenceFrequency.addEventListener('change', updateRecurrenceFields);
  updateRecurrenceFields();
}

const promoBalanceSource = document.querySelector('[data-promotion-balance-source]');
if (promoBalanceSource) {
  const form = promoBalanceSource.form;
  const definition = form.querySelector('[data-promotion-definition]');
  const kind = form.querySelector('[data-promotion-kind]');
  const updatePromotionFields = () => {
    const intro = kind.value === 'zero_apr';
    const visibility = {
      use_account_balance: intro,
      balance: !intro || !promoBalanceSource.checked,
      installment: kind.value === 'equal_pay',
      monthly_due_day: !definition.value,
    };
    for (const field of form.querySelectorAll('[data-promotion-field]')) {
      const hidden = !visibility[field.dataset.promotionField];
      field.toggleAttribute('data-promotion-hidden', hidden);
      field.disabled = hidden;
    }
  };
  for (const control of [kind, promoBalanceSource, definition]) {
    control.addEventListener('change', updatePromotionFields);
  }
  updatePromotionFields();
}

for (const control of document.querySelectorAll('[data-confirm]')) {
  control.addEventListener('click', (event) => {
    if (!window.confirm(control.dataset.confirm)) event.preventDefault();
  });
}

const addAllocation = document.querySelector('[data-add-allocation]');
if (addAllocation) {
  const total = document.querySelector('#id_allocation-TOTAL_FORMS');
  const maximum = document.querySelector('#id_allocation-MAX_NUM_FORMS');
  const rows = document.querySelector('[data-allocation-rows]');
  const template = document.querySelector('#allocation-template');
  const refresh = () => { addAllocation.hidden = Number(total.value) >= Number(maximum.value); };
  refresh();
  addAllocation.addEventListener('click', () => {
    rows.insertAdjacentHTML('beforeend', template.innerHTML.replaceAll('__prefix__', total.value));
    total.value = Number(total.value) + 1;
    refresh();
    rows.lastElementChild.querySelector('select').focus();
  });
}

const split = document.querySelector('[data-obligation-split]');
if (split) {
  const fields = [...split.querySelectorAll('input[name^="amount_"]')];
  const allocated = split.querySelector('[data-split-allocated]');
  const remainder = split.querySelector('[data-split-remainder]');
  if (allocated && remainder) {
    const total = Number(split.dataset.totalCents);
    const money = new Intl.NumberFormat('en-US', { style: 'currency', currency: 'USD' });
    const updateSplit = () => {
      const used = fields.reduce((sum, field) => sum + Math.round((field.valueAsNumber || 0) * 100), 0);
      allocated.textContent = money.format(used / 100);
      remainder.textContent = used > total ? money.format((used - total) / 100) + ' over total' : money.format((total - used) / 100);
    };
    split.addEventListener('input', updateSplit);
    updateSplit();
  }
}

const typeDialog = document.querySelector('[data-type-dialog]');
if (typeDialog && typeof typeDialog.showModal === 'function') {
  const form = typeDialog.querySelector('form');
  const parent = form.elements['new-type-parent_choice'];
  const behavior = form.elements['new-type-kind'];
  const errors = typeDialog.querySelector('[data-type-errors]');
  const save = form.querySelector('button[type="submit"]');
  const selects = [...document.querySelectorAll('select[data-transaction-type]')];
  const addType = '__add_transaction_type__';
  let target;

  function insertAddOption(select) {
    select.add(new Option('Add a type or subtype…', addType));
    select.dataset.savedValue = select.value;
  }

  parent.addEventListener('change', () => { behavior.disabled = Boolean(parent.value); });
  typeDialog.querySelector('[data-type-cancel]').addEventListener('click', () => typeDialog.close());
  for (const select of selects) {
    insertAddOption(select);
    select.addEventListener('change', () => {
      if (select.value !== addType) {
        select.dataset.savedValue = select.value;
        return;
      }
      select.value = select.dataset.savedValue;
      target = select;
      form.reset();
      parent.value = select.dataset.fixedKind || '';
      behavior.disabled = Boolean(parent.value);
      errors.hidden = true;
      typeDialog.showModal();
    });
  }

  form.addEventListener('submit', async (event) => {
    event.preventDefault();
    errors.hidden = true;
    save.disabled = true;
    try {
      const response = await fetch(form.action, {
        method: 'POST', headers: {Accept: 'application/json'}, body: new FormData(form),
      });
      const payload = await response.json();
      if (!response.ok) throw new Error(payload.errors?.join(' ') || 'Unable to save the type.');
      for (const select of selects) {
        const original = select.value;
        const priorOption = select.selectedOptions[0];
        const blank = Array.from(select.options).find((option) => option.value === '');
        const fixed = select.dataset.fixedKind;
        const options = payload.options.filter((item) => !fixed || item.kind === fixed);
        select.replaceChildren(...(blank ? [blank] : []), ...options.map((item) => new Option(item.label, item.value)));
        if (original && !options.some((item) => item.value === original) && priorOption) select.add(priorOption);
        select.value = select === target && options.some((item) => item.value === payload.value) ? payload.value : original;
        insertAddOption(select);
      }
      parent.replaceChildren(...payload.parents.map(([value, label]) => new Option(label, value)));
      typeDialog.close();
    } catch (error) {
      errors.textContent = error instanceof SyntaxError ? 'Unable to save the type. Try again.' : error.message;
      errors.hidden = false;
    } finally {
      save.disabled = false;
    }
  });
}

const inlineAccountDialog = document.querySelector('[data-inline-account-dialog]');
if (inlineAccountDialog && typeof inlineAccountDialog.showModal === 'function') {
  const form = inlineAccountDialog.querySelector('form');
  const errors = form.querySelector('[data-inline-account-errors]');
  const cancel = form.querySelector('[data-account-cancel]');
  const save = form.querySelector('button[type="submit"]');
  const kind = form.elements['new-account-kind'];
  const defaultKind = kind.value;
  const buttons = [...document.querySelectorAll('[data-add-account]')];
  const selects = buttons.map(button => document.getElementById(button.dataset.addAccount));
  let target;

  for (const button of buttons) {
    button.hidden = false;
    button.addEventListener('click', () => {
      target = document.getElementById(button.dataset.addAccount);
      form.reset();
      kind.dispatchEvent(new Event('change'));
      errors.hidden = true;
      inlineAccountDialog.showModal();
    });
  }
  cancel.addEventListener('click', () => inlineAccountDialog.close());
  inlineAccountDialog.addEventListener('cancel', event => {
    if (save.disabled) event.preventDefault();
  });
  form.addEventListener('submit', async event => {
    event.preventDefault();
    if (save.disabled) return;
    errors.hidden = true;
    save.disabled = cancel.disabled = true;
    try {
      const response = await fetch(form.action, {
        method: 'POST', headers: {Accept: 'application/json'}, body: new FormData(form),
      });
      const payload = await response.json();
      if (!response.ok) {
        const problems = Object.entries(payload.errors || {}).map(([field, messages]) =>
          (field === '__all__' ? '' : (form.elements['new-account-' + field]?.labels?.[0]?.textContent || field) + ': ')
          + messages.join(' '));
        throw new Error(problems.join(' ') || 'Unable to save the account.');
      }
      if (!payload.value || !payload.label) throw new Error('Account save could not be verified.');
      for (const select of [...selects, form.elements['new-account-default_funding']]) {
        if (![...select.options].some(option => option.value === payload.value)) {
          const option = new Option(payload.label, payload.value);
          const next = [...select.options].find(option => option.value && option.text.localeCompare(payload.label) > 0);
          select.add(option, next || null);
        }
      }
      const institution = form.elements['new-account-institution'];
      institution.replaceChildren(...payload.institutions.map(([value, label]) => new Option(label, value)));
      kind.replaceChildren(...payload.kinds.map(([value, label]) => new Option(label, value, value === defaultKind)));
      target.value = payload.value;
      target.dispatchEvent(new Event('change', {bubbles: true}));
      inlineAccountDialog.close();
      target.focus();
    } catch (error) {
      errors.textContent = error instanceof SyntaxError ? 'Unable to verify the save. Check Accounts before retrying.' : error.message;
      errors.hidden = false;
    } finally {
      save.disabled = cancel.disabled = false;
    }
  });
}

if (document.querySelector('[data-bank-refresh-pending]')) {
  window.setTimeout(() => window.location.reload(), 5000);
}

// Refresh the persistent review notice without reloading or disturbing an open form.
const bankReviewNotice = document.querySelector('[data-bank-review-notice]');
if (bankReviewNotice) {
  const message = bankReviewNotice.querySelector('[data-bank-review-message]');
  let checking = false;
  async function checkBankReviewNotice() {
    if (checking || document.visibilityState !== 'visible') return;
    checking = true;
    try {
      const response = await fetch(bankReviewNotice.dataset.bankReviewNotice, {
        headers: {Accept: 'application/json'}, cache: 'no-store',
      });
      if (!response.ok || response.redirected) return;
      const {count} = await response.json();
      if (!Number.isSafeInteger(count) || count < 0) return;
      const label = count + ' bank transaction' + (count === 1 ? '' : 's') + ' awaiting review.';
      if (message.textContent !== label) message.textContent = label;
      bankReviewNotice.hidden = count === 0;
    } catch {
      // Keep the last verified notice if the network is temporarily unavailable.
    } finally {
      checking = false;
    }
  }
  window.setInterval(checkBankReviewNotice, 60000);
  document.addEventListener('visibilitychange', checkBankReviewNotice);
}

if ('serviceWorker' in navigator && window.isSecureContext) {
  navigator.serviceWorker.register('/sw.js').catch(() => {
    // Payment tracking stays available when the browser disables service workers.
  });
}
