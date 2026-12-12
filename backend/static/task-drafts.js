document.querySelectorAll('[data-email-draft]').forEach(draft => {
  const subject = draft.querySelector('[data-draft-subject]');
  const body = draft.querySelector('[data-draft-body]');
  const open = draft.querySelector('[data-draft-open]');
  const recipientLink = open.getAttribute('href').split('?')[0];
  const copy = draft.querySelector('[data-draft-copy]');
  const status = draft.querySelector('[data-draft-status]');

  function updateLink() {
    const text = body.value.replace(/\r?\n/g, '\r\n');
    open.href = `${recipientLink}?subject=${encodeURIComponent(subject.value)}&body=${encodeURIComponent(text)}`;
  }

  subject.addEventListener('input', updateLink);
  body.addEventListener('input', updateLink);
  if (navigator.clipboard) {
    copy.hidden = false;
    copy.addEventListener('click', async () => {
      try {
        await navigator.clipboard.writeText(body.value);
        status.textContent = 'Message copied.';
      } catch {
        body.select();
        status.textContent = 'Select and copy the message manually.';
      }
    });
  }
});

const draftTools = document.querySelector('[data-draft-tools]');
if (draftTools) {
  const key = 'unbound.draft.' + draftTools.dataset.draftTools;
  const subject = draftTools.querySelector('[data-subject-template]');
  const intro = draftTools.querySelector('[data-draft-intro]');
  const status = draftTools.querySelector('[role="status"]');
  try {
    const saved = JSON.parse(localStorage.getItem(key));
    if (saved) [subject.value, intro.value] = saved;
  } catch { status.textContent = 'Browser storage unavailable.'; }

  draftTools.querySelector('[data-save-template]').onclick = () => {
    try {
      localStorage.setItem(key, JSON.stringify([subject.value, intro.value]));
      status.textContent = 'Template saved in this browser.';
    } catch { status.textContent = 'Template could not be saved.'; }
  };
  draftTools.querySelector('[data-clear-template]').onclick = () => {
    try {
      localStorage.removeItem(key);
      subject.value = intro.value = '';
      status.textContent = 'Saved template cleared.';
    } catch { status.textContent = 'Browser storage unavailable.'; }
  };
  draftTools.querySelector('[data-apply-template]').onclick = () => {
    document.querySelectorAll('[data-email-draft]').forEach(draft => {
      const personalize = text => text.trim().replaceAll('{name}', () => draft.dataset.recipient);
      const title = draft.querySelector('[data-draft-subject]');
      const body = draft.querySelector('[data-draft-body]');
      const previous = draft.dataset.lastIntro || '';
      const next = personalize(intro.value);
      const pos = body.value.indexOf('\n\n') + 2;
      const split = pos > 1 ? pos : 0;
      const rest = body.value.slice(split);
      const skip = previous && rest.startsWith(previous) ? previous.length : 0;
      draft.dataset.lastIntro = next ? next + '\n\n' : '';
      body.value = body.value.slice(0, split) + draft.dataset.lastIntro + rest.slice(skip);
      if (subject.value.trim()) title.value = personalize(subject.value);
      body.dispatchEvent(new Event('input'));
    });
    status.textContent = 'Drafts updated. Review before sending.';
  };
}
