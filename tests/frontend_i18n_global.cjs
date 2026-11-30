'use strict';

const assert = require('assert');
const fs = require('fs');
const path = require('path');
const vm = require('vm');

const root = path.resolve(__dirname, '..');
const languagePrefSrc = fs.readFileSync(path.join(root, 'frontend/js/language-pref.js'), 'utf8');
const indexSrc = fs.readFileSync(path.join(root, 'frontend/js/index.js'), 'utf8');
const dashboardSrc = fs.readFileSync(path.join(root, 'frontend/ros2_dashboard.html'), 'utf8');

function extract(src, startMarker, endMarker) {
  const start = src.indexOf(startMarker);
  const end = src.indexOf(endMarker, start);
  assert(start !== -1, `Missing start marker: ${startMarker}`);
  assert(end !== -1, `Missing end marker: ${endMarker}`);
  return src.slice(start, end);
}

function makeMockElement(tagName = 'div', id = '') {
  const el = {
    tagName: String(tagName || 'div').toUpperCase(),
    id,
    className: '',
    _innerHTML: '',
    _textContent: '',
    value: '',
    disabled: false,
    title: '',
    style: {},
    dataset: {},
    attributes: {},
    children: [],
    parentNode: null,
    classList: {
      add(...cls) {
        const cur = new Set(String(el.className || '').split(/\s+/).filter(Boolean));
        cls.forEach((c) => cur.add(c));
        el.className = Array.from(cur).join(' ');
      },
      remove(...cls) {
        const cur = new Set(String(el.className || '').split(/\s+/).filter(Boolean));
        cls.forEach((c) => cur.delete(c));
        el.className = Array.from(cur).join(' ');
      },
      toggle(c, force) {
        const has = el.classList.contains(c);
        if (force === true || (force === undefined && !has)) {
          el.classList.add(c);
          return true;
        }
        el.classList.remove(c);
        return false;
      },
      contains(c) {
        return String(el.className || '').split(/\s+/).filter(Boolean).includes(c);
      },
    },
    setAttribute(k, v) {
      el.attributes[k] = String(v);
    },
    getAttribute(k) {
      return Object.prototype.hasOwnProperty.call(el.attributes, k) ? el.attributes[k] : null;
    },
    removeAttribute(k) {
      delete el.attributes[k];
    },
    remove() {
      if (el.parentNode && Array.isArray(el.parentNode.children)) {
        el.parentNode.children = el.parentNode.children.filter((c) => c !== el);
        el.parentNode = null;
      }
    },
    appendChild(child) {
      if (child && typeof child === 'object') {
        child.parentNode = el;
        el.children.push(child);
      }
      return child;
    },
    append(...nodes) {
      nodes.forEach((n) => el.appendChild(n));
    },
    replaceChildren(...nodes) {
      el._innerHTML = '';
      el._textContent = '';
      el.children = [];
      nodes.forEach((n) => el.appendChild(n));
    },
    insertBefore(child, ref) {
      if (child && typeof child === 'object') {
        child.parentNode = el;
        const idx = el.children.indexOf(ref);
        if (idx === -1) el.children.push(child);
        else el.children.splice(idx, 0, child);
      }
      return child;
    },
    listeners: {},
    addEventListener(ev, fn) {
      el.listeners[ev] = el.listeners[ev] || [];
      el.listeners[ev].push(fn);
    },
    click() {
      (el.listeners.click || []).forEach((fn) => fn({ stopPropagation() {} }));
    },
    querySelector(sel) {
      if (!sel) return null;
      if (sel.startsWith('.')) {
        const cls = sel.slice(1);
        for (const child of el.children) {
          if (child.classList && child.classList.contains(cls)) return child;
          const nested = child.querySelector ? child.querySelector(sel) : null;
          if (nested) return nested;
        }
      }
      return null;
    },
    querySelectorAll(sel) {
      const out = [];
      if (!sel || !sel.startsWith('.')) return out;
      const cls = sel.slice(1);
      for (const child of el.children) {
        if (child.classList && child.classList.contains(cls)) out.push(child);
        if (child.querySelectorAll) out.push(...child.querySelectorAll(sel));
      }
      return out;
    },
  };
  Object.defineProperty(el, 'innerHTML', {
    get() {
      if (el._innerHTML) return el._innerHTML;
      return el.children.map((c) => c.innerHTML || c.textContent || '').join('');
    },
    set(v) {
      el._innerHTML = String(v ?? '');
      if (!v) el.children = [];
    },
  });
  Object.defineProperty(el, 'textContent', {
    get() {
      if (el._textContent) return el._textContent;
      if (el._innerHTML) return el._innerHTML.replace(/<[^>]+>/g, '');
      return el.children.map((c) => c.textContent || '').join('');
    },
    set(v) {
      el._textContent = String(v ?? '');
    },
  });
  return el;
}

function testLanguagePref() {
  const store = {};
  let setItemCalls = 0;
  const listeners = {};
  const loggedErrors = [];
  const localStorageMock = {
    getItem(k) {
      return Object.prototype.hasOwnProperty.call(store, k) ? store[k] : null;
    },
    setItem(k, v) {
      setItemCalls += 1;
      store[k] = String(v);
    },
    removeItem(k) {
      delete store[k];
    },
  };
  const doc = { documentElement: { lang: '' } };
  const win = {
    localStorage: localStorageMock,
    addEventListener(ev, fn) {
      listeners[ev] = listeners[ev] || [];
      listeners[ev].push(fn);
    },
  };
  const ctx = vm.createContext({
    window: win,
    document: doc,
    localStorage: localStorageMock,
    console: {
      error: (...args) => loggedErrors.push(args.map(String).join(' ')),
      warn: () => {},
      log: () => {},
    },
  });
  vm.runInContext(languagePrefSrc, ctx);

  const api = ctx.window.SEAgentLanguage;
  assert(api, 'SEAgentLanguage should be attached to window');
  assert.strictEqual(api.get(), 'zh');
  assert.strictEqual(api.normalize('fr'), 'zh');
  assert.strictEqual(api.normalize(null), 'zh');
  assert.strictEqual(api.normalize('en'), 'en');

  const eventsA = [];
  const eventsB = [];
  api.subscribe((next) => {
    eventsA.push(next);
  });

  setItemCalls = 0;
  assert.strictEqual(api.set('en'), 'en');
  assert.strictEqual(store.seagent_lang, 'en');
  assert.strictEqual(doc.documentElement.lang, 'en');
  assert.strictEqual(setItemCalls, 1);
  assert.deepStrictEqual(eventsA, ['en']);

  // Setting same value should not notify subscribers again.
  api.set('en');
  assert.strictEqual(eventsA.length, 1);

  // Subscriber error must not stop other subscribers.
  api.subscribe(() => {
    throw new Error('boom-subscriber');
  });
  api.subscribe((next) => {
    eventsB.push(next);
  });

  setItemCalls = 0;
  // Cross-tab storage event should update without persisting back to localStorage.
  assert(Array.isArray(listeners.storage) && listeners.storage.length > 0, 'storage listener should register');
  for (const fn of listeners.storage) {
    fn({ key: 'seagent_lang', newValue: 'zh' });
  }
  assert.strictEqual(api.get(), 'zh');
  assert.strictEqual(doc.documentElement.lang, 'zh-CN');
  assert.strictEqual(setItemCalls, 0, 'storage sync must not write back to localStorage');
  assert.deepStrictEqual(eventsB, ['zh']);
  assert(loggedErrors.some((msg) => msg.includes('boom-subscriber')));

  // Clearing the saved choice returns to the first supported browser locale.
  ctx.navigator = { languages: ['fr-FR', 'en-GB', 'zh-CN'] };
  listeners.storage.forEach(fn => fn({ key: 'seagent_lang', newValue: null }));
  assert.strictEqual(api.get(), 'en');
  ctx.navigator.languages = ['fr-FR'];
  listeners.storage.forEach(fn => fn({ key: null, newValue: null }));
  assert.strictEqual(api.get(), 'zh');
  assert.strictEqual(setItemCalls, 0);
}

function testIndexI18nHelpers() {
  const fieldsAndValues = extract(indexSrc, '    const FIELDS = {', '    const langSelectEl =');
  const coordHelpers = extract(indexSrc, '    function formatCoordDisplay(', '    function renderDispatchStatus(');
  const slotHelpers = extract(indexSrc, '      function formatUiStateValue(', '      function renderStandardSlot(');
  const toolTraceFn = extract(indexSrc, '    function renderToolTracesInBubble(', '    function renderDecisionCardInBubble(');

  const ctx = vm.createContext({
    window: {},
    document: {
      createElement: (tag) => makeMockElement(tag),
    },
    escapeHtml: (s) => String(s ?? '').replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;'),
    console,
  });

  vm.runInContext(
    `
    let currentLang = 'en';
    function __setLang(l) { currentLang = l; }
    ${fieldsAndValues}
    function translateValue(key, rawValue) {
      const s = String(rawValue ?? '').trim();
      const map = VALUES && VALUES[key];
      if (!map) return s;
      const entry = map[s];
      if (!entry) return s;
      return entry[currentLang] || entry.zh || s;
    }
    ${coordHelpers}
    ${slotHelpers}
    ${toolTraceFn}
    `,
    ctx,
  );

  ctx.__setLang('en');
  assert.strictEqual(
    ctx.getSlotLabel({ key: 'task_type', label: { zh: '任务类型', en: '任务类型' } }),
    'Task Type',
  );
  assert.strictEqual(
    ctx.getSlotLabel({ key: 'payload', label: { zh: '携带工具' } }),
    'Payload',
  );
  assert.strictEqual(
    ctx.formatUiStateValue({ key: 'cable_type', value: '海底油气管道' }),
    'Subsea Oil/Gas Pipeline',
  );
  assert.strictEqual(
    ctx.formatUiStateValue({ key: 'payload', value: ['高清水下摄像机', '前视声呐'] }),
    'HD Underwater Camera / Forward-Looking Sonar',
  );
  assert.strictEqual(
    ctx.formatUiStateValue({ key: 'water_depth', value: 300, display_value: '300 米' }),
    '300 m',
  );
  assert.strictEqual(
    ctx.formatUiStateValue({ key: 'start_point', value: { lat: 20.1, lon: 115.2 } }),
    '20.1°N, 115.2°E',
  );
  assert.strictEqual(
    ctx.parseAndFormatCoord('北纬 20.1 度，东经 115.2 度'),
    '20.1°N, 115.2°E',
  );

  ctx.__setLang('zh');
  assert.strictEqual(
    ctx.parseAndFormatCoord('20.1°N, 115.2°E'),
    '北纬 20.1 度，东经 115.2 度',
  );
  assert.strictEqual(
    ctx.formatUiStateValue({ key: 'water_depth', value: 300, display_value: '300 米' }),
    '300 米',
  );
  assert.strictEqual(
    ctx.formatUiStateValue({ key: 'is_urgent', value: false }),
    '否',
  );

  // Test renderToolTracesInBubble in English
  ctx.__setLang('en');
  const botMsgDiv = makeMockElement('div');
  const wrapper = makeMockElement('div');
  wrapper.classList.add('bubble-wrapper');
  botMsgDiv.appendChild(wrapper);

  const traces = [
    {
      round: 1,
      name: 'query_robot_spec',
      tool_name: 'query_robot_spec',
      arguments: { unit: 'CRAWLER-1600-001' },
      result: { max_operating_depth_m: 500 },
      status: 'ok',
    },
  ];
  ctx.renderToolTracesInBubble(botMsgDiv, traces);
  assert.strictEqual(botMsgDiv._toolTraces, traces);

  const card = botMsgDiv.querySelector('.tool-trace-card');
  assert(card, 'Expected .tool-trace-card in botMsgDiv');
  const renderedText = card.innerHTML + ' ' + card.textContent;
  assert(!renderedText.includes('模型已调用'), `Unexpected Chinese label in en trace card: ${renderedText}`);
  assert(renderedText.includes('Round 1'), `Missing Round 1 in trace card: ${renderedText}`);
  assert(renderedText.includes('Arguments:'), `Missing Arguments: in trace card: ${renderedText}`);
  assert(renderedText.includes('Computed Facts:'), `Missing Computed Facts: in trace card: ${renderedText}`);
}

function testDashboardSliceEn() {
  const snippet = extract(dashboardSrc, '    const taskTypeNames', '    const dashboardApi');
  const elements = {};
  const doc = {
    getElementById(id) {
      if (!elements[id]) {
        elements[id] = makeMockElement('div', id);
      }
      return elements[id];
    },
    createElement(tag) {
      return makeMockElement(tag);
    },
  };
  const win = {
    SEAgentLanguage: { get: () => 'en' },
    setInterval() {
      return 1;
    },
    clearInterval() {},
  };
  const ctx = vm.createContext({
    window: win,
    document: doc,
    refreshStatus: () => {},
    console,
    Date,
    Math,
    JSON,
    Object,
    Array,
    String,
    Number,
    Boolean,
    Promise,
  });
  vm.runInContext(snippet, ctx);

  ctx.renderStatus({
    mcp_connected: true,
    telemetry_fresh: true,
    host: '127.0.0.1',
    port: 9090,
    snapshot: {
      last_update: '2026-11-27T00:00:00Z',
      active_tasks: [
        {
          task_id: 'TASK-EN-001',
          intent_id: 'INT-001',
          task_type: 'pipeline_inspection',
          dispatch_state: 'SENT',
          status: 'ONGOING',
          observed_in_latest: true,
          observation_precedes_control: false,
        },
      ],
      task_history: [],
      dynamic_subscriptions: [],
    },
  });

  const combinedText = Object.values(elements)
    .map((el) => `${el.innerHTML} ${el.textContent}`)
    .join('\n');
  assert(combinedText.includes('SENT · Written to transport'), `Missing English dispatch status in: ${combinedText}`);
  assert(combinedText.includes('ONGOING · Ongoing'), `Missing English execution status in: ${combinedText}`);
  assert(combinedText.includes('Connected'), `Missing English Connected in: ${combinedText}`);
  assert(combinedText.includes('Valid telemetry'), `Missing English Valid telemetry in: ${combinedText}`);
}

function testOptionChipsAndDashboardParity() {
  const fieldsAndValues = extract(indexSrc, '    const FIELDS = {', '    const langSelectEl =');
  const payloadSlice = extract(indexSrc, '    function buildPayloadSections(', '    async function updateSimulatedTime(');

  const root = makeMockElement('div', 'messages');
  const sent = [];
  const doc = {
    createElement: (tag) => makeMockElement(tag),
    getElementById: (id) => (id === 'seagent-option-chips-bar' ? root.querySelector('#seagent-option-chips-bar') : null),
  };
  const ctx = vm.createContext({
    document: doc,
    globalThis: {},
    sent,
    Set,
    Map,
    Array,
    String,
    Boolean,
    Promise,
    console,
  });
  vm.runInContext(
    `
    const currentLang = 'en';
    let isSending = false;
    let lastResponseData = null;
    const messageInput = { value: '', focus() {} };
    const messageContainer = {
      appendChild() {},
      scrollTop: 0,
      scrollHeight: 0,
    };
    ${fieldsAndValues}
    function getSlotUiLabel(slot) { return slot.key === 'payload' ? 'Payload' : slot.key; }
    async function sendMessage(text) { sent.push(text); }
    ${payloadSlice}
    globalThis.__run = function(state) {
      lastResponseData = { ui_state: state };
      const bar = document.createElement('div');
      bar.id = 'seagent-option-chips-bar';
      renderPayloadSelector({ ...state.slots[0], editing: true }, bar);
      return bar;
    };
    `,
    ctx,
  );

  const bar = ctx.globalThis.__run({
    phase: 'collecting',
    read_only: false,
    task_type_key: 'pipeline_inspection',
    editing_slot: 'payload',
    slots: [
      {
        key: 'payload',
        label: { zh: '携带工具' },
        schema_type: 'list',
        status: 'valid',
        value: ['多波束声呐系统'],
        allowed_values: ['高清水下摄像机', '多波束声呐系统'],
        payload_groups: {
          Visual_sensor: ['高清水下摄像机'],
          Acoustic_sensor: ['多波束声呐系统'],
        },
        onboard_payload_groups: { Visual_sensor: ['云台摄像机'] },
      },
    ],
  });

  function collectButtons(node, out = []) {
    if (node.tagName === 'BUTTON') out.push(node);
    (node.children || []).forEach((c) => collectButtons(c, out));
    return out;
  }
  const buttons = collectButtons(bar);
  const hdCamBtn = buttons.find((b) => b.textContent === 'HD Underwater Camera');
  assert(hdCamBtn, 'Payload selector button should display English label in en mode');
  hdCamBtn.click();
  const confirmBtn = buttons.find((b) => b.className === 'payload-selector-confirm');
  assert(confirmBtn, 'Expected payload confirm button');
  confirmBtn.click();
  assert.strictEqual(sent.length, 1);
  assert(sent[0].includes('高清水下摄像机'), `Submitted value must preserve canonical Chinese token: ${sent[0]}`);
  assert(!sent[0].includes('HD Underwater Camera'), `Submitted value must not translate payload item: ${sent[0]}`);

  // Verify DASH_I18N zh/en key parity and coverage of data-i18n / data-aria-i18n attributes
  const dashDictCode = extract(dashboardSrc, '    const DASH_I18N = {', '    function applyDashboardLanguage(');
  const dashCtx = vm.createContext({ result: null });
  vm.runInContext(`${dashDictCode}\nresult = DASH_I18N;`, dashCtx);
  const { zh, en } = dashCtx.result;
  assert.deepStrictEqual(Object.keys(zh).sort(), Object.keys(en).sort(), 'DASH_I18N zh and en keys must match');
  for (const m of dashboardSrc.matchAll(/data-i18n="([^"]+)"/g)) {
    assert(Object.prototype.hasOwnProperty.call(en, m[1]), `Missing DASH_I18N.en key for data-i18n=${m[1]}`);
  }
  for (const m of dashboardSrc.matchAll(/data-aria-i18n="([^"]+)"/g)) {
    assert(Object.prototype.hasOwnProperty.call(en, m[1]), `Missing DASH_I18N.en key for data-aria-i18n=${m[1]}`);
  }
}

async function testEnglishStreamStepsAndPreTranslatedReply() {
  const { TextDecoder, TextEncoder } = require('util');
  const sendSlice = extract(indexSrc, '    async function sendMessage(', '    async function restoreSessionFromStorage(');

  const requests = [];
  const createdBots = [];
  const stepTexts = [];
  const messageContainer = { innerHTML: '', scrollTop: 0, scrollHeight: 0 };
  const messageInput = { value: '' };
  const translateCalls = [];

  const ctx = vm.createContext({
    window: { ReadableStream: true },
    TextDecoder,
    TextEncoder,
    AbortController,
    console,
    setTimeout,
    clearTimeout,
    Promise,
    JSON,
    String,
    Array,
    localStorage: { setItem() {} },
    document: { createElement: (tag) => makeMockElement(tag) },
  });

  vm.runInContext(
    `
    const API_BASE = '';
    const currentLang = 'en';
    const I18N = { en: { transOriginal: 'Show original', transTranslate: 'Translate', networkError: 'Network error' } };
    let sessionId = 'en-sid', isSending = false, isDone = false, currentRequestSeq = 0;
    let sessionGeneration = 0, currentAbortController = null, lastResponseData = null;
    let currentActions = { can_send: true }, currentReadOnly = false;
    let activeTypewriter = null;
    const messageInput = { value: '', focus() {} };
    const messageContainer = { innerHTML: '', scrollTop: 0, scrollHeight: 0 };
    function applyInteractionState() {}
    function updateSidebar(data) { lastResponseData = data; }
    function renderDecisionCardInBubble() {}
    function renderToolTracesInBubble() {}
    function appendRecoveryAction() {}
    function autoTranslateMessage(div) { translateCalls.push(div); }
    function hasChinese(t) { return /[\\u3400-\\u4dbf\\u4e00-\\u9fff]/.test(t); }
    function renderMessageContent(t) { return String(t); }
    function escapeHtml(t) { return String(t); }
    function addMessage(role, content, opts = {}) {
      if (opts.kind === 'streaming-status') stepTexts.push(String(content));
      const div = makeMockEl('div');
      div.dataset = {};
      if (opts.kind) div.dataset.messageKind = opts.kind;
      const bubble = makeMockEl('div');
      bubble.className = 'bubble';
      bubble.textContent = String(content);
      bubble.innerHTML = String(content);
      const btn = makeMockEl('button');
      btn.className = 'msg-translate-bar';
      div.appendChild(bubble);
      div.appendChild(btn);
      div.attributes['data-original'] = String(content);
      if (role === 'bot') createdBots.push(div);
      return div;
    }
    ${sendSlice}
    __sendMessage = sendMessage;
    `,
    Object.assign(ctx, {
      __sendMessage: null,
      makeMockEl: (tag) => makeMockElement(tag),
      createdBots,
      stepTexts,
      translateCalls,
      fetch(url, options) {
        requests.push({ url, options });
        const events = [
          { step: 'slot_filling', message: '正在抽取并归一化作业参数...' },
          { delta: 'Received, ' },
          {
            code: 200,
            session_id: 'en-sid',
            reply: 'Received, Pipeline Inspection confirmed.',
            ui_state: { phase: 'collecting', slots: [] },
          },
        ];
        const bodyText = events.map((ev) => `data: ${JSON.stringify(ev)}\n\n`).join('');
        let readCount = 0;
        return Promise.resolve({
          ok: true,
          status: 200,
          headers: { get: () => 'text/event-stream' },
          body: {
            getReader: () => ({
              read() {
                if (readCount++ === 0) {
                  return Promise.resolve({ done: false, value: new TextEncoder().encode(bodyText) });
                }
                return Promise.resolve({ done: true });
              },
              cancel() { return Promise.resolve(); },
            }),
          },
        });
      },
    }),
  );

  await ctx.__sendMessage('pipeline inspection');
  assert.strictEqual(requests.length, 1);
  assert.strictEqual(requests[0].url, '/api/chat/stream');
  const reqBody = JSON.parse(requests[0].options.body);
  assert.strictEqual(reqBody.lang, 'en');
  assert.deepStrictEqual(stepTexts, ['⚡ Extracting and normalizing task parameters...']);
  assert.strictEqual(translateCalls.length, 0, 'Direct English reply must not call /api/translate');
  assert.strictEqual(createdBots.length, 1);
  const bot = createdBots[0];
  assert.strictEqual(bot.querySelector('.bubble').innerHTML, 'Received, Pipeline Inspection confirmed.');
  assert.strictEqual(bot.getAttribute('data-original'), 'Received, Pipeline Inspection confirmed.');
  const tBtn = bot.querySelector('.msg-translate-bar');
  assert.strictEqual(tBtn.innerText, 'Translate');
  assert.strictEqual(tBtn.getAttribute('data-translated'), 'false');
}

function testC032RiskCardLiveBilingualToggle() {
  const indexSrc = fs.readFileSync(path.resolve(__dirname, '..', 'frontend/js/index.js'), 'utf8');
  const start = indexSrc.indexOf('    function appendFieldMetadata(');
  const end = indexSrc.indexOf('    /**\n     * updateSidebar');
  assert(start > 0 && end > start, 'Could not slice constraint card helpers from index.js');
  const slice = indexSrc.slice(start, end);

  const container = makeMockElement('div');
  const sandbox = vm.createContext({
    currentLang: 'en',
    sessionGeneration: 1,
    lastResponseData: null,
    isSending: false,
    currentReadOnly: false,
    currentActions: { can_send: true, can_modify: true, can_ignore_soft_warning: false },
    messageInput: makeMockElement('textarea'),
    document: {
      createElement: (tag) => makeMockElement(tag),
      querySelectorAll: () => [],
    },
    getFieldLabel: (k) => (k === 'start_time' ? 'Task Start Time' : k),
  });
  vm.runInContext(`${slice}\n globalThis.__render = renderConstraintCards; globalThis.__setLang = (l) => { currentLang = l; };`, sandbox);

  const uiState = {
    phase: 'collecting',
    read_only: false,
    actions: { can_send: true, can_modify: true, can_ignore_soft_warning: false },
    slots: [{ key: 'start_time', label: { zh: '任务开始时间', en: 'Task Start Time' } }],
    constraint_state: {
      source: 'validation_result',
      validated_at: '2026-11-27T17:15:16+08:00',
      hard_violations: [],
      ignored_soft_warnings: [],
      soft_warnings: [
        {
          constraint_id: 'C032',
          code: 'C032',
          check_type: 'future_task_runtime_notice',
          observed_value: '2026-11-27T20:00:00+08:00',
          related_fields: ['start_time'],
          constraint_name: '未来任务环境与遥测延后校验提示',
          message: '任务计划开始时间为 2026-11-27 20:00:00，已识别为未来排期任务。',
          constraint_name_localized: {
            zh: '未来任务环境与遥测延后校验提示',
            en: 'Deferred Runtime Environment & Telemetry Check for Future Task',
          },
          message_localized: {
            zh: '任务计划开始时间为 2026-11-27 20:00:00，已识别为未来排期任务。',
            en: 'Planned task start time is 2026-11-27 20:00:00 (future-scheduled task). Real-time checks are deferred until the execution window.',
          },
        },
      ],
    },
  };
  sandbox.lastResponseData = { ui_state: uiState };

  sandbox.__render(container, uiState, (s) => (sandbox.currentLang === 'en' ? s.label.en : s.label.zh));
  const enCard = container.children[0].children[1];
  assert.strictEqual(container.children[0].children[0].textContent, 'Risk to review');
  assert.strictEqual(enCard.children[0].textContent, 'Deferred Runtime Environment & Telemetry Check for Future Task');
  assert(enCard.children[1].textContent.includes('future-scheduled task'));
  assert(!/[\u4e00-\u9fff]/.test(enCard.children[0].textContent));
  assert(!/[\u4e00-\u9fff]/.test(enCard.children[1].textContent));

  // Toggle EN -> ZH without network roundtrip
  sandbox.__setLang('zh');
  sandbox.__render(container, uiState, (s) => s.label.zh);
  const zhCard = container.children[0].children[1];
  assert.strictEqual(container.children[0].children[0].textContent, '待确认风险');
  assert.strictEqual(zhCard.children[0].textContent, '未来任务环境与遥测延后校验提示');
  assert(zhCard.children[1].textContent.includes('未来排期任务'));

  // Legacy snapshot fallback (no *_localized fields) still renders English C032 cleanly
  const legacyUi = JSON.parse(JSON.stringify(uiState));
  delete legacyUi.constraint_state.soft_warnings[0].constraint_name_localized;
  delete legacyUi.constraint_state.soft_warnings[0].message_localized;
  sandbox.__setLang('en');
  sandbox.__render(container, legacyUi, (s) => s.label.en);
  const legacyCard = container.children[0].children[1];
  assert(!/[\u4e00-\u9fff]/.test(legacyCard.children[0].textContent));
  assert(!/[\u4e00-\u9fff]/.test(legacyCard.children[1].textContent));

  // Constraint check error object toggles ZH <-> EN cleanly without [object Object]
  const errUiState = {
    phase: 'collecting',
    read_only: false,
    actions: { can_send: true, can_modify: true },
    slots: [],
    constraint_state: {
      source: 'validation_result',
      hard_violations: [],
      soft_warnings: [],
      ignored_soft_warnings: [],
      error: {
        code: 'INVALID_WATER_DEPTH',
        message: '水深必须为大于 0 的正数。',
        message_zh: '水深必须为大于 0 的正数。',
        message_en: 'Water depth must be a positive number greater than 0.',
      },
    },
  };
  sandbox.lastResponseData = { ui_state: errUiState };
  sandbox.__setLang('zh');
  sandbox.__render(container, errUiState, () => '');
  const errNodeZh = container.children.find((c) => c.className === 'constraint-check-error');
  assert(errNodeZh && errNodeZh.textContent.includes('水深必须为大于 0 的正数'));
  assert(!errNodeZh.textContent.includes('[object Object]'));

  sandbox.__setLang('en');
  sandbox.__render(container, errUiState, () => '');
  const errNodeEn = container.children.find((c) => c.className === 'constraint-check-error');
  assert(errNodeEn && errNodeEn.textContent.includes('Water depth must be a positive number greater than 0.'));
  assert(!/[\u4e00-\u9fff]/.test(errNodeEn.textContent));
  assert(!errNodeEn.textContent.includes('[object Object]'));
}

async function testDemoDashboardFixesAndHistoryError() {
  const indexSrc = fs.readFileSync(path.resolve(__dirname, '..', 'frontend/js/index.js'), 'utf8');
  const dashboardSrc = fs.readFileSync(path.resolve(__dirname, '..', 'frontend/ros2_dashboard.html'), 'utf8');

  // 1. loadHistoryList displays visible error on HTTP 500 instead of silently returning
  const loadHistSlice = extract(indexSrc, '    async function loadHistoryList()', '    async function restoreHistory(');
  const histEl = makeMockElement('div');
  histEl.style.display = 'none';
  const histCtx = vm.createContext({
    API_BASE: '',
    currentLang: 'en',
    lastHistoryRecords: [],
    console: { error() {} },
    escapeHtml: (s) => String(s),
    renderHistoryList() {},
    document: { getElementById: (id) => (id === 'historyList' ? histEl : null) },
    fetch: () => Promise.resolve({
      ok: false,
      status: 500,
      json: () => Promise.resolve({ code: 500, msg: 'history db offline' }),
    }),
  });
  vm.runInContext(`${loadHistSlice}\n__loadHistory = loadHistoryList;`, histCtx);
  await histCtx.__loadHistory();
  assert.strictEqual(histEl.style.display, 'block');
  assert(histEl.innerHTML.includes('Failed to load history: history db offline'));

  // 2. Dashboard subpath helper, valve fault lookup in Array nodes, and world-model lat/lon snapshot
  const devPrefixCode = extract(dashboardSrc, '    const devApiPrefix = (() => {', '    async function refreshStatus(');
  const faultSlice = extract(dashboardSrc, '      const findFaultTargetNodeId = (graph) => {', '      btnDecompose?.addEventListener');
  const dashCtx = vm.createContext({
    dashboardApi: { status: '/proxy/8890/api/bridge/status' },
  });
  vm.runInContext(`${devPrefixCode}\n${faultSlice}\n__devUrl = devUrl; __findFault = findFaultTargetNodeId;`, dashCtx);
  assert.strictEqual(dashCtx.__devUrl('/api/dev/world-model/snapshot'), '/proxy/8890/api/dev/world-model/snapshot');
  assert.strictEqual(
    dashCtx.__findFault({
      nodes: [
        { node_id: 'TI_MISSION_VALVE_approach', task_type: 'visual_inspection' },
        { node_id: 'TI_MISSION_VALVE_turn_valve', task_type: 'valve_control' },
      ],
    }),
    'TI_MISSION_VALVE_turn_valve',
  );

  const wmSlice = extract(dashboardSrc, '    function initWorldModelUI() {', '      btnRefresh?.addEventListener');
  const snapContent = makeMockElement('div');
  const wmStat = makeMockElement('div');
  const wmElements = {
    btnRefreshWorldModel: makeMockElement('button'),
    worldModelSnapshotContent: snapContent,
    statWmAssetsCount: wmStat,
    statWmGeofencesCount: makeMockElement('div'),
    statWmObstaclesCount: makeMockElement('div'),
  };
  wmElements.btnRefreshWorldModel.addEventListener = () => {};
  const wmInitCtx = vm.createContext({
    dashLang: 'en',
    tr: (_zh, en) => en,
    devUrl: dashCtx.__devUrl,
    document: {
      getElementById: (id) => wmElements[id] || null,
    },
    fetch: (url) => {
      assert.strictEqual(url, '/proxy/8890/api/dev/world-model/snapshot');
      return Promise.resolve({
        ok: true,
        status: 200,
        json: () => Promise.resolve({
          ok: true,
          world_model: {
            assets_count: 1,
            geofences_count: 0,
            obstacles_count: 0,
            assets: [{
              asset_id: 'AST-01',
              name: 'LH11-1 Manifold',
              asset_type: 'manifold',
              bounding_radius_m: 15,
              geodetic: { lat: 20.815, lon: 115.735, depth_m: 305 },
            }],
            geofences: [],
            dynamic_obstacles: [],
          },
        }),
      });
    },
  });
  vm.runInContext(`${wmSlice}\n      return loadSnapshot;\n    }\n    __loadSnap = initWorldModelUI();`, wmInitCtx);
  await wmInitCtx.__loadSnap();
  assert(snapContent.textContent.includes('20.8150, 115.7350'), `Expected formatted lat/lon, got: ${snapContent.textContent}`);
  assert.strictEqual(String(wmStat.textContent), '1');
}

(async () => {
  testLanguagePref();
  testIndexI18nHelpers();
  testDashboardSliceEn();
  testOptionChipsAndDashboardParity();
  testC032RiskCardLiveBilingualToggle();
  await testEnglishStreamStepsAndPreTranslatedReply();
  await testDemoDashboardFixesAndHistoryError();
  console.log('frontend_i18n_global.cjs OK');
})().catch((err) => {
  console.error(err);
  process.exit(1);
});
