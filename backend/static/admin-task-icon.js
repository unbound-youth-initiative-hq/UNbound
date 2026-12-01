document.addEventListener('DOMContentLoaded', () => {
  for (const select of document.querySelectorAll('select[data-task-icon]')) {
    const preview = document.createElement('i');
    preview.setAttribute('aria-hidden', 'true');
    preview.style.marginInlineStart = '0.5rem';
    select.after(preview);

    const scope = select.form.elements.namedItem('target_mode') || select.form.elements.namedItem('scope');
    function updatePreview() {
      const fallback = scope
        ? (scope.value === 'team' || scope.value.endsWith('_team') ? 'fa-pen-to-square' : 'fa-check')
        : select.dataset.defaultIcon || 'fa-check';
      const icon = /^fa-[a-z0-9-]+$/.test(select.value) ? select.value : fallback;
      preview.className = `fa-solid ${icon}`;
    }

    select.addEventListener('change', updatePreview);
    scope?.addEventListener('change', updatePreview);
    updatePreview();
  }
});
