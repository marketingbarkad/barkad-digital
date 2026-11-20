const toggle = document.querySelector('#site-menu-toggle');
const menu = document.querySelector('#site-menu');
const compact = matchMedia('(max-width: 640px)');

function setOpen(open) {
  toggle.setAttribute('aria-expanded', String(open));
  menu.hidden = compact.matches && !open;
}

function applyLayout() {
  if (compact.matches) {
    toggle.hidden = false;
    if (menu.contains(document.activeElement)) toggle.focus();
    setOpen(false);
  } else {
    setOpen(true);
    if (document.activeElement === toggle) menu.querySelector('a').focus();
    toggle.hidden = true;
  }
}

toggle.addEventListener('click', () => setOpen(menu.hidden));
toggle.closest('header').addEventListener('keydown', (event) => {
  if (event.key !== 'Escape' || !compact.matches || menu.hidden) return;
  event.preventDefault();
  setOpen(false);
  toggle.focus();
});
menu.addEventListener('click', (event) => {
  const link = event.target.closest('a[href]');
  if (!compact.matches || !link || event.ctrlKey || event.metaKey || link.target === '_blank') return;
  const url = new URL(link.href);
  if (url.origin !== location.origin || url.pathname !== location.pathname ||
      url.search !== location.search || !url.hash) return;
  const target = document.getElementById(url.hash.slice(1));
  if (!target || menu.contains(target)) return;
  setOpen(false);
  if (!target.hasAttribute('tabindex')) target.setAttribute('tabindex', '-1');
  target.focus();
});
compact.addEventListener('change', applyLayout);
applyLayout();
