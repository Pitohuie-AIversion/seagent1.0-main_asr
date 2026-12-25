// Worksheet controls only submit explicit choices through the normal chat path.
(function () {
  function element(tag, text) {
    const el = document.createElement(tag);
    if (text) el.textContent = text;
    return el;
  }

  function render(row, slot, lang, submit, compose) {
    const g = slot.guidance;
    const zh = lang === 'zh';
    const tr = (cn, en) => zh ? cn : en;
    const box = element('details');
    box.className = 'intake-field';
    const summary = element('summary', g.deferred ? tr('已暂缓 · 继续填写', 'Deferred · resume') : tr('填写', 'Fill in'));
    box.append(summary);
    const panel = element('div');
    panel.className = 'intake-panel';
    box.append(panel);
    const help = element('details');
    help.append(element('summary', tr('为什么要填？', 'Why is this needed?')), element('p', g.help[lang]));
    panel.append(help);
    const form = element('form');
    panel.append(form);
    function input(label, type, hint) {
      const wrap = element('label', label);
      const control = element('input');
      control.type = type;
      control.placeholder = hint || '';
      wrap.append(control);
      form.append(wrap);
      return control;
    }

    const actions = element('div');
    actions.className = 'intake-actions';
    const primary = element('button', tr('确认填写', 'Save detail'));
    primary.type = 'submit';
    let makeMessage;
    if (g.kind === 'enum') {
      const choice = element('select');
      choice.setAttribute('aria-label', zh ? g.term : slot.key);
      choice.required = true;
      choice.add(new Option(tr('请选择', 'Choose one'), ''));
      for (const option of slot.allowed_values) choice.add(new Option(option, option));
      form.append(choice);
      makeMessage = () => g.term + '改为' + choice.value;
    } else if (g.kind === 'window') {
      const start = input(tr('开始（北京时间）', 'Start (Beijing time)'), 'datetime-local');
      const end = input(tr('结束（北京时间）', 'End (Beijing time)'), 'datetime-local');
      start.required = end.required = true;
      makeMessage = () => '开始时间改为' + start.value + '，结束时间改为' + end.value;
    } else if (g.kind === 'conversation') {
      primary.textContent = tr('在对话中填写', 'Enter in chat');
    } else {
      const time = ['start', 'end'].includes(g.kind);
      const label = time ? tr('北京时间', 'Beijing time') : g.kind === 'depth' ? tr('水深（米）', 'Depth (m)') :
        (zh ? g.term : (slot.label?.en || slot.key));
      const value = input(label, time ? 'datetime-local' : g.kind === 'depth' ? 'number' : 'text', g.example[lang]);
      value.required = true;
      if (g.kind === 'depth') { value.min = '0'; value.step = 'any'; }
      if (g.kind === 'point') value.title = tr('按纬度、经度填写，例如 20.81, 115.73', 'Enter latitude, longitude, e.g. 20.81, 115.73');
      let duration;
      if (g.kind === 'start') {
        duration = input(tr('预计时长（小时，可选）', 'Duration (hours, optional)'), 'number', tr('例如 2', 'e.g. 2'));
        duration.min = '0.01';
        duration.step = 'any';
      }
      makeMessage = () => {
        const text = value.value.trim();
        if (!text) return '';
        if (time) return g.term + '改为' + text + (duration?.value ? '，持续' + duration.value + '小时' : '');
        if (g.kind === 'depth') return '把水深改为' + text + '米';
        return g.term + '改为' + (g.kind === 'point' ? '(' + text + ')' : text);
      };
    }
    actions.append(primary);
    if (!g.deferred) {
      const later = element('button', tr('稍后填写', 'Do this later'));
      later.type = 'button';
      later.onclick = () => submit('稍后填写' + g.term);
      actions.append(later);
    }
    form.append(actions);
    form.onsubmit = event => {
      event.preventDefault();
      if (makeMessage) {
        const message = makeMessage();
        if (message) submit(message);
      } else compose(slot);
    };
    row.classList.add('guided');
    row.append(box);
  }
  window.SEAgentIntakeFields = { render };
})();
