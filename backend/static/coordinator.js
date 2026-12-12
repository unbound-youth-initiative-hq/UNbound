'use strict';

(() => {
  const byId = id => document.getElementById(id);
  const field = name => byId('id_' + name);

  function onUpdate(form, update) {
    form.addEventListener('input', update);
    form.addEventListener('change', update);
    // Django's calendar shortcuts set the value and return focus to the date field.
    form.addEventListener('focusin', event => {
      if (event.target.matches('.vDateField')) update();
    });
    window.addEventListener('pageshow', update);
    update();
  }

  function toggleField(input, visible, row = input.closest('.form-row')) {
    row.hidden = !visible;
    input.disabled = !visible;
    input.required = visible;
  }

  function invitationForm(summary) {
    const audience = field('audience');
    const cohort = field('cohort');
    onUpdate(audience.form, () => {
      const targeted = audience.value === 'cohort';
      toggleField(cohort, targeted, byId('invite-cohort-row'));
      if (!targeted) cohort.value = '';
      const quantity = Number(field('count').value || 1);
      const uses = Number(field('max_uses').value || 1);
      const destination = targeted ? cohort.selectedOptions[0]?.text : 'Unassigned';
      summary.textContent = audience.value && (!targeted || cohort.value)
        ? [destination, field('role').selectedOptions[0].text, quantity + (quantity === 1 ? ' code' : ' codes'),
           uses === 1 ? 'Single use' : uses + ' uses each'].join(' · ')
        : 'Choose who should receive these invitations.';
    });
  }

  function pollForm(counts) {
    const audience = field('audience');
    const cohort = field('cohort');
    const summary = document.createElement('p');
    summary.className = 'coordinator-note';
    summary.setAttribute('role', 'status');
    audience.form.querySelector('.submit-row').before(summary);
    onUpdate(audience.form, () => {
      const targeted = audience.value === 'cohort';
      toggleField(cohort, targeted);
      if (!targeted) cohort.value = '';
      const dates = [...new Set(field('selected_dates').value.trim().split(/\s+/).filter(Boolean))].sort();
      const range = field('start_date').closest('.form-row');
      range.hidden = dates.length > 0 && !range.querySelector('.errorlist');
      field('start_date').disabled = field('end_date').disabled = range.hidden;
      const start = dates[0] || field('start_date').value;
      const end = field('end_date').value;
      const days = dates.length || (Date.parse(end) - Date.parse(start)) / 86400000 + 1;
      const due = field('deadline').value || start;
      const n = targeted ? counts.cohorts[cohort.value] || 0 : counts.total;
      const ready = audience.value && (!targeted || cohort.value);
      const save = audience.form.querySelector('input[name="_save"]');
      if (save && field('is_active').checked && ready && document.body.classList.contains('change-form')) {
        save.value = 'Save active poll for ' + n + (n === 1 ? ' fellow' : ' fellows');
      } else if (save) {
        save.value = field('is_active').checked ? 'Save' : 'Save inactive poll';
      }
      summary.textContent = [
        field('is_active').checked ? 'Active on save' : 'Inactive on save',
        ready ? (targeted ? cohort.selectedOptions[0].text : 'All fellows, including unassigned') : 'Choose recipients',
        ready ? n + (n === 1 ? ' eligible fellow' : ' eligible fellows') : '',
        days > 0 ? days + (days === 1 ? ' date' : ' dates') : 'Choose dates',
        due ? 'Responses due ' + due + ' (Monterrey)' : '',
      ].filter(Boolean).join(' · ');
    });
  }

  function rosterActions(toolbar) {
    const form = toolbar.closest('form');
    const select = form.querySelector('.actions select[name="action"]');
    const run = form.querySelector('.actions button[name="index"]');
    if (!select || !run) return;
    let available = false;
    for (const button of toolbar.querySelectorAll('button[data-action]')) {
      const option = [...select.options].find(item => item.value === button.dataset.action);
      button.hidden = !option;
      if (!option) continue;
      available = true;
      option.hidden = true;
      button.addEventListener('click', () => {
        select.value = option.value;
        run.click();
      });
    }
    if (![...select.options].some(option => option.value && !option.hidden)) {
      select.closest('label').hidden = run.hidden = true;
    }
    function update() {
      toolbar.hidden = !available || !form.querySelector('input.action-select:checked');
    }
    form.addEventListener('change', update);
    form.addEventListener('click', () => queueMicrotask(update));
    window.addEventListener('pageshow', () => {
      if (select.selectedOptions[0]?.hidden) select.value = '';
      update();
    });
    update();
  }

  function shortcuts(pin, home) {
    const key = 'unbound.admin.views.' + (pin?.dataset.pinUser || home.dataset.savedUser);
    function read() {
      try {
        const views = JSON.parse(localStorage.getItem(key) || '[]');
        return views.filter(item => typeof item?.path === 'string' && typeof item.name === 'string');
      } catch {
        return [];
      }
    }
    if (pin) {
      const input = pin.querySelector('input');
      const status = pin.querySelector('[role="status"]');
      pin.querySelector('button').addEventListener('click', () => {
        const name = input.value.trim();
        if (!name) {
          status.textContent = 'Name your shortcut.';
          return input.focus();
        }
        const path = location.pathname + location.search;
        const views = read().filter(view => view.path !== path);
        try {
          localStorage.setItem(key, JSON.stringify([...views, {name, path}]));
          status.textContent = 'Saved to Home.';
        } catch {
          status.textContent = 'Browser storage is unavailable.';
        }
      });
    }
    if (!home) return;
    const allowed = [...home.querySelectorAll('[data-allowed]')].map(item => item.dataset.allowed);
    for (const {path, name} of read()) {
      let url;
      try { url = new URL(path, location.origin); } catch { continue; }
      if (url.origin !== location.origin || !allowed.some(base =>
        url.pathname === base || (base.endsWith('/task/') && url.pathname.startsWith(base)
          && /^registrations\/(?:(bulk|poll|matching|single)\/\d+\/)?$/.test(url.pathname.slice(base.length)))
      )) continue;
      if (url.pathname.endsWith('/invitecode/') && url.searchParams.has('q')) continue;
      const row = document.createElement('li');
      const link = document.createElement('a');
      link.href = url.href;
      link.textContent = name;
      const remove = document.createElement('button');
      remove.type = 'button';
      remove.textContent = 'Unpin';
      remove.setAttribute('aria-label', 'Unpin ' + name);
      remove.addEventListener('click', () => {
        try {
          localStorage.setItem(key, JSON.stringify(read().filter(view => view.path !== path)));
          row.remove();
          home.hidden = !home.querySelector('a');
        } catch { remove.textContent = 'Storage unavailable'; }
      });
      row.append(link, remove);
      home.querySelector('ul').append(row);
      home.hidden = false;
    }
  }

  document.addEventListener('DOMContentLoaded', () => {
    for (const details of document.querySelectorAll('details')) {
      if (details.querySelector('.errorlist')) details.open = true;
    }
    for (const input of document.querySelectorAll('input[type=checkbox][id^="id_confirm_"], input[name$="-confirm_duplicate"]')) {
      const row = input.closest('.form-row');
      if (row && !input.checked && !row.querySelector('.errorlist')) row.hidden = true;
    }
    const invite = byId('invite-summary');
    const poll = byId('poll-counts');
    const audience = field('audience');
    if (invite) invitationForm(invite);
    else if (poll && audience) pollForm(JSON.parse(poll.textContent));
    else if (audience && document.querySelector('.field-cohorts')) {
      onUpdate(audience.form, () => {
        document.querySelector('.field-cohorts').hidden = audience.value !== 'selected';
      });
    } else if (audience && document.querySelector('[name="confirm_future_recipients"]')) {
      onUpdate(audience.form, () => {
        const cohort = field('cohort');
        toggleField(cohort, audience.value === 'cohort_individual', cohort.closest('p'));
      });
    }
    const time = field('due_time');
    const timeBox = time?.closest('.fieldBox.field-due_time');
    if (timeBox && field('due_date')) {
      onUpdate(time.form, () => {
        const show = Boolean(field('due_date').value || time.value);
        timeBox.hidden = !show;
        time.disabled = !show;
      });
    }
    const trigger = field('trigger_type');
    if (trigger) {
      onUpdate(trigger.form, () => {
        const count = field('required_task_count');
        count.min = '1';
        toggleField(count, trigger.value === 'task_count');
        toggleField(field('required_phase'), trigger.value === 'project_phase');
      });
    }
    const color = field('color');
    if (color && color.matches('input[type=text]')) {
      const swatch = document.createElement('input');
      swatch.type = 'color';
      swatch.setAttribute('aria-label', 'Choose a color');
      color.after(swatch);
      const preview = () => { if (/^#[0-9a-f]{6}$/i.test(color.value)) swatch.value = color.value; };
      preview();
      color.addEventListener('input', preview);
      swatch.addEventListener('input', () => { color.value = swatch.value; });
    }
    for (const button of document.querySelectorAll('[data-copy]')) {
      button.addEventListener('click', async () => {
        const textarea = byId(button.dataset.copy);
        try {
          await navigator.clipboard.writeText(textarea.value);
          button.nextElementSibling.textContent = 'Copied.';
        } catch {
          textarea.select();
          button.nextElementSibling.textContent = 'Press ⌘C or Ctrl+C to copy.';
        }
      });
    }
    const toolbar = document.querySelector('[data-selection-tools]');
    if (toolbar) rosterActions(toolbar);
    const pin = document.querySelector('[data-pin-user]');
    const home = document.querySelector('[data-saved-user]');
    if (pin || home) shortcuts(pin, home);
  });
})();
