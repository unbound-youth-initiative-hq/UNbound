'use strict';

(() => {
  const button = document.querySelector('[data-task-draft-action]');
  if (!button) return;
  const form = button.form;
  const actions = form.querySelector('.actions');
  const select = actions?.querySelector('select[name="action"]');
  const selectedAction = select?.querySelector('option[value="prepare_selected_task_drafts"]');
  const run = actions?.querySelector('button[name="index"]');
  if (!selectedAction || !run) return;

  // Use the Django action for selection and its built-in cross-page behavior.
  selectedAction.hidden = true;
  if (!Array.from(select.options).some(option => option.value && option !== selectedAction)) {
    select.closest('label').classList.add('hidden');
    run.classList.add('hidden');
  }

  function hasSelection() {
    return Boolean(form.querySelector('input.action-select:checked'));
  }

  function updateLabel() {
    const selected = hasSelection();
    const count = form.querySelectorAll('input.action-select:checked').length;
    const across = form.querySelector('input[name="select_across"]')?.value === '1';
    button.textContent = selected
      ? (across ? 'Prepare drafts for all matching registrations' : `Prepare drafts for ${count} selected`)
      : 'Prepare overdue drafts';
    const option = form.querySelector('[data-self-option]');
    if (option) option.hidden = selected;
    const scope = form.querySelector('[data-draft-scope]');
    if (scope) scope.textContent = selected
      ? 'Only incomplete selected work is included. Review before sending.'
      : 'Applies to all matching pages. Review in your mail app before sending.';
  }

  form.addEventListener('change', event => {
    if (event.target.matches('input.action-select')) updateLabel();
  });
  form.addEventListener('click', event => {
    if (event.target.closest('#action-toggle, .actions a')) queueMicrotask(updateLabel);
  });
  button.addEventListener('click', event => {
    if (hasSelection()) {
      event.preventDefault();
      select.value = selectedAction.value;
      run.click();
    }
  });
  window.addEventListener('pageshow', () => {
    if (select.value === selectedAction.value) select.value = '';
    updateLabel();
  });
  updateLabel();
})();
