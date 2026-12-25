// Keep only the relevant calculation inputs visible. The server validates and calculates the plan.
(() => {
    const form = document.querySelector('[data-schedule-calculator]');
    if (!form) return;
    const frequency = form.elements.frequency;
    const method = form.elements.method;
    const setVisible = (name, visible) => {
        const field = form.elements[name];
        if (!field) return;
        const wrapper = field.closest('.field');
        if (wrapper) wrapper.hidden = !visible;
        field.disabled = !visible;
    };
    const sync = () => {
        const active = Boolean(frequency.value);
        setVisible('first_on', active);
        setVisible('method', active);
        setVisible('installment', active && method.value !== 'timeframe');
        setVisible('final_on', active && method.value === 'timeframe');
        setVisible('basis', active);
    };
    frequency.addEventListener('change', sync);
    method.addEventListener('change', sync);
    sync();
})();
