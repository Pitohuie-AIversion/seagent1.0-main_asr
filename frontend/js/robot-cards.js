/* Render only the catalogue rows returned for this draft. */
window.renderRobotCards = function (host, candidates, lang, onQuery, onChoose) {
  host.replaceChildren();
  host.hidden = !candidates;
  if (!candidates) return;
  const tr = (zh, en) => lang === 'en' ? en : zh;
  const element = (tag, text) => {
    const node = document.createElement(tag);
    node.textContent = text;
    return node;
  };
  function button(label, handler) {
    const node = element('button', label);
    node.type = 'button';
    node.addEventListener('click', handler);
    return node;
  }
  if (!candidates.expanded) {
    host.append(button(tr('查看匹配的机器人', 'View matching robots'), onQuery));
    return;
  }
  const rows = candidates.items;
  const title = element('h3', tr('匹配的机器人', 'Matching robots'));
  title.className = 'info-title';
  host.append(title);
  if (!rows.length) {
    host.append(element('p', candidates.status === 'unavailable'
      ? tr('设备目录暂时无法读取。', 'The equipment directory is unavailable.')
      : tr('当前任务和设备条件下没有匹配的登记机号。', 'No registered units match the current task and equipment filters.')),
      button(tr('重新查询', 'Retry lookup'), onQuery));
    return;
  }
  host.append(element('p', tr('设备占用待核实。选入本单后仍需校验作业条件。',
    'Booking status is unverified. Operating conditions are checked separately.')));
  const list = element('div', '');
  const capNames = {
    inspection: tr('巡检', 'inspection'), tree_operation: tr('采油树操作', 'tree operation'),
    cable_burial: tr('管缆埋设', 'cable burial')
  };
  function show(family) {
    list.replaceChildren();
    for (const row of rows.filter(r => !family || r.family === family)) {
      const card = element('article', '');
      card.className = 'robot-choice';
      card.append(element('strong', row.unit_id), element('span', row.model));
      if (row.brief) card.append(element('p', row.brief));
      if (row.required_capabilities.length) {
        const names = row.required_capabilities.map(c => capNames[c] || c);
        card.append(element('small', tr('匹配任务能力 · ', 'Matching capabilities · ') + names.join(' / ')));
      }
      const choose = button(tr('选入本单', 'Select for this task'), () => onChoose(row.unit_id));
      choose.setAttribute('aria-label', choose.textContent + ' ' + row.unit_id);
      card.append(choose);
      list.append(card);
    }
  }
  if (rows.length > 3) {
    const filter = document.createElement('select');
    filter.setAttribute('aria-label', tr('按机器人系列筛选', 'Filter by robot family'));
    filter.add(new Option(tr('查看全部系列', 'All families'), ''));
    for (const family of new Set(rows.map(row => row.family))) filter.add(new Option(family, family));
    filter.onchange = () => show(filter.value);
    host.append(filter);
  }
  host.append(list);
  show('');
};
