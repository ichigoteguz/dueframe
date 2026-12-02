const menu = document.querySelector('.menu-toggle');
if (menu) {
  menu.hidden = false;
  menu.addEventListener('click', () => {
    menu.setAttribute('aria-expanded', String(menu.getAttribute('aria-expanded') !== 'true'));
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

if (document.querySelector('[data-bank-refresh-pending]')) {
  window.setTimeout(() => window.location.reload(), 5000);
}

if ('serviceWorker' in navigator && window.isSecureContext) {
  navigator.serviceWorker.register('/sw.js').catch(() => {
    // Payment tracking stays available when the browser disables service workers.
  });
}
