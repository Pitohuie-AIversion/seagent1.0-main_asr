// The server binds each finite menu to one reply and draft revision.
window.renderWorksheetChoices = function (chat, menu, lang, onChoose) {
  chat.querySelector('.worksheet-choices')?.remove();
  chat.querySelectorAll('.worksheet-choice-list').forEach(list => list.classList.remove('worksheet-choice-list'));
  const messages = chat.querySelectorAll('.message');
  const message = messages[messages.length - 1];
  if (!message?.classList.contains('bot') || !menu?.id || !menu.items?.length) return;
  const wrapper = message.querySelector('.bubble-wrapper');
  if (!wrapper) return;
  const group = document.createElement('div');
  group.className = 'worksheet-choices';
  group.setAttribute('role', 'group');
  group.setAttribute('aria-label', lang === 'en' ? 'Available choices' : '可选项');
  for (const value of menu.items) {
    const button = document.createElement('button');
    button.type = 'button';
    button.className = 'option-chip-btn';
    button.textContent = value;
    button.addEventListener('click', () => { if (button.isConnected) onChoose(value); });
    group.append(button);
  }
  // Keep the original transcript readable after the menu is retired.
  for (const list of wrapper.querySelectorAll('.bubble ol')) {
    const rows = Array.from(list.children, item => item.textContent.trim());
    if (rows.length === menu.items.length && rows.every((value, i) => value === menu.items[i])) {
      list.classList.add('worksheet-choice-list');
    }
  }
  wrapper.querySelector('.bubble').after(group);
};
