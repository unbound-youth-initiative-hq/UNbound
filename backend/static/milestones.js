(function (root, factory) {
  if (typeof module === 'object' && module.exports) module.exports = factory(require('./dashboard-utils.js'));
  else root.UNboundMilestones = factory(root.UNboundUI);
}(typeof globalThis !== 'undefined' ? globalThis : this, function (ui) {
  'use strict';
  const { escapeHtml, recordId, readJsonResponse, badgeLinkMarkup } = ui;

  function rankSummary(data) {
    const next = data.next_rank;
    const goal = next
      ? `${next.remaining} more badge${next.remaining === 1 ? '' : 's'} to reach ${next.title}.`
      : data.earned_count >= 12 ? 'You reached the highest rank!' : '';
    return `${data.xp_points} XP · ${data.earned_count} of ${data.total_count} badges. ${goal}`.trim();
  }

  function badgeDetails(b, code) {
    const id = recordId(b.id);
    const peer = b.rule === 'nomination';
    const pending = b.review_status === 'pending';
    const returned = b.review_status === 'returned';
    const evidence = b.rule === 'evidence';
    const parts = [];
    if (b.earned && b.earned_at) {
      const date = new Date(b.earned_at).toLocaleDateString('en-US', {
        month: 'short', day: 'numeric', year: 'numeric', timeZone: 'America/Monterrey',
      });
      parts.push(`<p class="milestone-hint">Earned ${escapeHtml(date)} · +${escapeHtml(b.xp_reward)} XP</p>`);
    } else if (!b.earned) {
      let hint = b.instructions;
      if (pending) hint = 'A coordinator is reviewing this milestone.';
      else if (returned && b.rule === 'approval') hint = 'Update your work, reopen the task and mark it complete again.';
      else if (returned && peer) hint = 'Ask the fellow you helped to submit a new nomination with the requested details.';
      else if (peer && !code) hint = 'Join an active cohort to exchange nominations with other projects.';
      else if (b.review_status === 'approved') hint = 'The team review is complete. Contact your coordinator about participation.';
      else if (['completion', 'approval'].includes(b.rule) && !b.related_task_id) hint = 'No matching assignment is available to you yet.';
      parts.push(`<p class="milestone-hint">${escapeHtml(hint)} · ${escapeHtml(b.xp_reward)} XP</p>`);
    }
    if (b.feedback) parts.push(`<p class="milestone-feedback"><strong>Coordinator feedback</strong> ${escapeHtml(b.feedback)}</p>`);
    const actions = [badgeLinkMarkup(b)];
    if (id && evidence && !pending && !b.earned) {
      actions.push(`<button type="button" class="btn btn-primary btn-sm" data-submit-badge="${id}">${returned ? 'Resubmit evidence' : 'Submit evidence'}</button>`);
    }
    if (id && peer && code) {
      actions.push(`<button type="button" class="btn btn-primary btn-sm" data-submit-badge="${id}">Nominate a fellow</button>`);
      actions.push(`<button type="button" class="btn btn-ghost btn-sm" data-code-toggle aria-expanded="false" aria-controls="code-${id}">My nomination code</button>`);
    }
    if (actions.some(Boolean)) parts.push(`<div class="milestone-actions">${actions.join('')}</div>`);
    if (id && peer && code) {
      parts.push(`<div id="code-${id}" class="nomination-code" hidden>
        <label>Share this code with a fellow you helped in another cohort. Valid for 30 days.
          <input readonly aria-label="My nomination code" value="${escapeHtml(code)}">
        </label><button type="button" class="btn btn-ghost btn-sm" data-copy-code>Copy code</button>
      </div>`);
    }
    return parts.join('');
  }

  function setup(csrf, reload) {
    const grid = document.getElementById('badgesGrid');
    const dialog = document.getElementById('milestoneDialog');
    const form = document.getElementById('milestoneForm');
    const notice = document.getElementById('awardNotice');
    const message = document.getElementById('milestoneMessage');
    const error = document.getElementById('milestoneError');
    const submit = form.querySelector('[type="submit"]');
    const post = (url, body) => fetch(url, {
      method: 'POST', headers: { 'X-CSRFToken': csrf, 'Content-Type': 'application/json' },
      body: JSON.stringify(body),
    }).then(readJsonResponse);
    let badges = [];
    let claiming = false;
    let active;
    let timer;

    notice.querySelector('button').addEventListener('click', () => { notice.hidden = true; });
    async function celebrate(hasNew) {
      if (!hasNew || claiming) return;
      claiming = true;
      try {
        const data = await post('/api/badges/celebrate/', {});
        if (!data.awards.length) return;
        const xp = data.awards.reduce((sum, item) => sum + item.xp, 0);
        notice.querySelector('strong').textContent = data.awards.length === 1
          ? 'Milestone unlocked' : `${data.awards.length} milestones unlocked`;
        notice.hidden = false;
        notice.querySelector('p').textContent = `${data.awards.map(item => item.name).join(' · ')}   +${xp} XP`;
        clearTimeout(timer);
        timer = setTimeout(() => { notice.hidden = true; }, 9000);
      } catch (_) {
        // A failed notice must never prevent the dashboard from loading.
      } finally { claiming = false; }
    }

    grid.addEventListener('click', async event => {
      const button = event.target.closest('button');
      if (!button) return;
      if (button.hasAttribute('data-code-toggle')) {
        const panel = document.getElementById(button.getAttribute('aria-controls'));
        panel.hidden = !panel.hidden;
        button.setAttribute('aria-expanded', String(!panel.hidden));
        return;
      }
      if (button.hasAttribute('data-copy-code')) {
        const input = button.closest('.nomination-code').querySelector('input');
        try { await navigator.clipboard.writeText(input.value); button.textContent = 'Copied'; }
        catch (_) { input.select(); button.textContent = 'Select and copy'; }
        return;
      }
      active = badges.find(b => b.id === recordId(button.dataset.submitBadge));
      if (!active) return;
      const peer = active.rule === 'nomination';
      form.reset();
      error.textContent = '';
      message.textContent = '';
      document.getElementById('milestoneTitle').textContent = active.name;
      document.getElementById('milestonePrompt').textContent = peer
        ? 'Ask the fellow who helped your project for their nomination code in Milestones.' : active.instructions;
      document.getElementById('nomineeLabel').hidden = !peer;
      form.elements.code.required = peer;
      form.elements.code.disabled = !peer;
      document.getElementById('milestoneNoteLabel').textContent = peer ? 'How did they help your project?' : 'What did you accomplish?';
      dialog.showModal();
      (peer ? form.elements.code : form.elements.note).focus();
    });
    document.getElementById('milestoneCancel').addEventListener('click', () => dialog.close());
    dialog.addEventListener('cancel', event => { if (submit.disabled) event.preventDefault(); });
    form.addEventListener('submit', async event => {
      event.preventDefault();
      if (submit.disabled || !active) return;
      const id = active.id;
      const peer = active.rule === 'nomination';
      error.textContent = '';
      submit.disabled = true;
      document.getElementById('milestoneCancel').disabled = true;
      try {
        await post(`/api/badges/${id}/submit/`, Object.fromEntries(new FormData(form)));
        dialog.close();
        message.textContent = peer ? 'Nomination sent for review.' : 'Evidence sent for review.';
        reload();
      } catch (err) {
        error.textContent = err.message;
      } finally {
        submit.disabled = false;
        document.getElementById('milestoneCancel').disabled = false;
      }
    });
    return { celebrate, update(data) { badges = data.badges; celebrate(data.new_awards); } };
  }
  return { rankSummary, badgeDetails, setup };
}));
