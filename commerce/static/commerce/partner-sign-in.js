const password = document.getElementById('partner-password');
const toggle = document.getElementById('partner-password-toggle');

toggle.hidden = false;
toggle.addEventListener('click', () => {
  const visible = password.type === 'text';
  password.type = visible ? 'password' : 'text';
  toggle.textContent = visible ? 'Показать пароль' : 'Скрыть пароль';
});
