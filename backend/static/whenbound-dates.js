'use strict';

document.addEventListener('DOMContentLoaded', () => {
  const dates = document.getElementById('id_selected_dates');
  if (!dates) return;

  const controls = document.createElement('p');
  const picker = document.createElement('input');
  picker.type = 'date';
  picker.setAttribute('aria-label', 'Pick a meeting date');
  const add = document.createElement('button');
  add.type = 'button';
  add.className = 'button';
  add.textContent = 'Add date';
  const status = document.createElement('span');
  status.setAttribute('role', 'status');
  controls.append(picker, ' ', add, ' ', status);
  const picks = document.createElement('p');
  picks.className = 'date-picks';
  dates.before(controls, picks);

  function preview() {
    picks.replaceChildren();
    for (const value of [...new Set(dates.value.split(/\s+/).filter(Boolean))].sort()) {
      const date = new Date(value + 'T12:00:00');
      if (Number.isNaN(date.getTime())) continue;
      const button = document.createElement('button');
      button.type = 'button';
      button.textContent = date.toLocaleDateString('en-US', {weekday: 'short', month: 'short', day: 'numeric'}) + ' ×';
      button.setAttribute('aria-label', 'Remove ' + value);
      button.addEventListener('click', () => {
        dates.value = dates.value.split(/\s+/).filter(day => day !== value).join('\n');
        dates.dispatchEvent(new Event('input', {bubbles: true}));
        status.textContent = 'Removed ' + value + '.';
        picker.focus();
      });
      picks.append(button);
    }
  }
  dates.addEventListener('input', preview);
  window.addEventListener('pageshow', preview);
  preview();

  add.addEventListener('click', () => {
    if (!picker.value) {
      status.textContent = 'Choose a date first.';
      picker.focus();
      return;
    }
    const selected = dates.value.trim() ? dates.value.trim().split(/\s+/) : [];
    if (selected.includes(picker.value)) {
      status.textContent = 'That date is already listed.';
      return;
    }
    selected.push(picker.value);
    dates.value = selected.sort().join('\n');
    dates.dispatchEvent(new Event('input', {bubbles: true}));
    status.textContent = `Added ${picker.value}.`;
    picker.value = '';
    picker.focus();
  });
});
