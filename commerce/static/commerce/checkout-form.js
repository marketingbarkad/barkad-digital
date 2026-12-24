function describe(field, id, enabled) {
  const links = new Set((field.getAttribute('aria-describedby') || '').split(/\s+/).filter(Boolean));
  if (enabled) links.add(id);
  else links.delete(id);
  if (links.size) field.setAttribute('aria-describedby', [...links].join(' '));
  else field.removeAttribute('aria-describedby');
}

export function fieldError(field, message) {
  const hint = field && document.getElementById(field.id + '-error');
  if (!hint || field.disabled || field.closest('[hidden]')) return false;
  hint.textContent = message;
  hint.hidden = false;
  field.setAttribute('aria-invalid', 'true');
  describe(field, hint.id, true);
  field.focus();
  return true;
}

export function clearFieldError(field) {
  if (!field.hasAttribute('aria-invalid')) return;
  const hint = document.getElementById(field.id + '-error');
  hint.hidden = true;
  hint.textContent = '';
  field.removeAttribute('aria-invalid');
  describe(field, hint.id, false);
}

export function trackOrderDraft(form, address, cartKey, translate) {
  const key = 'barkad.checkout.address.v1:' + cartKey;
  const submissionKey = 'barkad.checkout.submission.v1:' + cartKey;
  const note = document.querySelector('#address-draft');
  const otherFields = [...form.querySelectorAll('input, select')].filter((field) => field !== address);
  let baseline = new Map(otherFields.map((field) => [field, field.value]));
  let addressAtRisk = false;
  let orderPending = false;

  function warn(event) {
    event.preventDefault();
    event.returnValue = '';
  }

  function updateWarning() {
    if (orderPending || addressAtRisk || otherFields.some((field) => baseline.get(field) !== field.value)) {
      window.addEventListener('beforeunload', warn);
    } else {
      window.removeEventListener('beforeunload', warn);
    }
  }

  function showNote(text) {
    note.textContent = text;
    note.hidden = !text;
    describe(address, note.id, Boolean(text));
  }

  const saved = translate('Черновик адреса сохранён в этой вкладке.');
  try {
    const stored = sessionStorage.getItem(key);
    if (stored?.trim() && stored.length <= address.maxLength) {
      address.value = stored;
      showNote(saved);
    }
  } catch {
    // Some browser privacy settings disable session storage.
  }

  form.addEventListener('input', (event) => {
    if (event.target === address) {
      const entered = address.value.trim() !== '';
      try {
        if (entered) sessionStorage.setItem(key, address.value);
        else sessionStorage.removeItem(key);
        addressAtRisk = false;
        showNote(entered ? saved : '');
      } catch {
        addressAtRisk = entered;
        showNote(entered ? translate('Адрес введён. Черновик не удалось сохранить.') : '');
      }
    }
    updateWarning();
  });

  return {
    restoreSubmission() {
      try {
        const raw = sessionStorage.getItem(submissionKey);
        if (!raw || raw.length > 160000) return;
        const pending = JSON.parse(raw);
        const data = pending?.data;
        if (typeof pending?.key !== 'string' || !/^[a-f0-9-]{36}$/.test(pending.key)
            || typeof data?.address !== 'string' || data.address.length > address.maxLength
            || typeof data.contact !== 'string' || typeof data.quote !== 'string'
            || !['cash_on_delivery', 'gopay'].includes(data.payment_method)
            || (pending.savedCart !== null && typeof pending.savedCart !== 'string')) return;
        return pending;
      } catch {
        // The current tab may have storage disabled.
      }
    },
    setPending(submission) {
      orderPending = Boolean(submission);
      try {
        if (submission) sessionStorage.setItem(submissionKey, JSON.stringify(submission));
        else sessionStorage.removeItem(submissionKey);
      } catch {
        // Retry remains available while the page stays open.
      }
      updateWarning();
    },
    complete() {
      orderPending = false;
      addressAtRisk = false;
      baseline = new Map(otherFields.map((field) => [field, field.value]));
      try {
        sessionStorage.removeItem(submissionKey);
        sessionStorage.removeItem(key);
      } catch {
        // The submitted order already retains the delivery address.
      }
      showNote('');
      updateWarning();
    },
  };
}
