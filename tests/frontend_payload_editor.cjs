const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const source = fs.readFileSync('frontend/js/index.js', 'utf8');
const first = source.indexOf('    function buildPayloadSections(');
const last = source.indexOf('    async function updateSimulatedTime(', first);

class Element {
  constructor(tag) { this.tag = tag; this.children = []; this.style = {}; this.listeners = {}; this.className = ''; this.textContent = ''; }
  get childElementCount() { return this.children.length; }
  appendChild(child) { child.parent = this; this.children.push(child); return child; }
  addEventListener(name, fn) { this.listeners[name] = fn; }
  click() { return this.listeners.click?.({stopPropagation() {}}); }
  remove() { this.parent.children = this.parent.children.filter(x => x !== this); }
  get classList() {
    const toggle = (name, enabled) => {
      const classes = new Set(this.className.split(' ').filter(Boolean));
      if (enabled) classes.add(name); else classes.delete(name);
      this.className = [...classes].join(' ');
    };
    return {toggle, add: name => toggle(name, true)};
  }
}
function descendants(node) { return [node, ...node.children.flatMap(descendants)]; }
function harness() {
  const root = new Element('div');
  const context = vm.createContext({Element, root, assert});
  vm.runInContext(`
    const currentLang='zh'; let isSending=false;
    let lastResponseData=null;
    const messageInput={value:''}; const messageContainer=root; const sent=[]; const sidebarPatches=[];
    let finishRequest;
    const document={createElement: tag=>new Element(tag),getElementById: id=>all(root).find(e=>e.id===id)};
    function all(node) {return [node,...node.children.flatMap(all)];}
    function getSlotUiLabel(slot) {return slot.label.zh;}
    function sendMessage(text) {sent.push(text); return new Promise(resolve=>{finishRequest=resolve;});}
    function patchSidebarSlot(slot) {sidebarPatches.push(slot);}
    ${source.slice(first,last)}
    globalThis.app={sent, sidebarPatches, finish() {finishRequest();}, render(state) {lastResponseData={ui_state:state};renderOptionChips(state);}, sections: buildPayloadSections};
  `, context);
  return {root, app:context.app};
}

async function verifyCardManifest(slot, clicked, expected) {
  const {root,app} = harness();
  app.render({phase:'collecting',task_type_key:'pipeline_inspection',slots:[{
    key:'payload',label:{zh:'携带工具'},schema_type:'list',status:'missing',...slot,
  }]});
  const nodes = descendants(root);
  for (const label of clicked) {
    const chip = nodes.find(e => e.tag === 'button' && e.textContent === label);
    assert(chip, `Expected selectable payload ${label}`);
    chip.click();
  }
  const confirm = nodes.find(e => e.className === 'payload-selector-confirm');
  assert(confirm, 'Expected a confirmation button');
  assert.equal(confirm.textContent, `确认配置 (${expected.length})`);
  const submission = confirm.click();
  assert.deepEqual([...app.sent], [`确认选择载荷：${expected.join('、')}`]);
  app.finish();
  await submission;
}

async function main() {
const observation = {
  allowed_values:['高清水下摄像机','侧扫声呐系统'],
  payload_groups:{Visual_sensor:['高清水下摄像机'],Acoustic_sensor:['前视声呐系统','侧扫声呐系统']},
  onboard_payload_groups:{
    Visual_sensor:['单目水下成像系统','云台摄像机'],Acoustic_sensor:['前视声呐系统'],
    Navigation_sensor:['INS惯性导航系统','深度计'],
  },
};
const defaults = ['单目水下成像系统','云台摄像机','前视声呐系统'];
await verifyCardManifest(observation, [], defaults);
await verifyCardManifest({...observation,allowed_values:[]}, [], defaults);
await verifyCardManifest(observation, ['高清水下摄像机','侧扫声呐系统'],
  ['高清水下摄像机','云台摄像机','前视声呐系统','侧扫声呐系统']);
const workRobot = {
  allowed_values:['腐蚀检测探头','阀门扭矩工具'],
  payload_groups:{End_effector:['腐蚀检测探头','阀门扭矩工具']},
  onboard_payload_groups:{Mechanical_arm:['多功能液压机械臂'],End_effector:['机械臂末端夹爪 / 夹具']},
};
await verifyCardManifest(workRobot, ['腐蚀检测探头'],
  ['多功能液压机械臂','腐蚀检测探头','机械臂末端夹爪 / 夹具']);
await verifyCardManifest(workRobot, ['阀门扭矩工具'], ['多功能液压机械臂','阀门扭矩工具']);
await verifyCardManifest({allowed_values:['机械扫描声呐']}, ['机械扫描声呐'], ['机械扫描声呐']);
const slot = {
  key:'payload',label:{zh:'携带工具'},schema_type:'list',status:'valid',value:['多波束声呐系统'],
  allowed_values:['高清水下摄像机','浑水水下成像系统','多波束声呐系统','机械扫描声呐','云台摄像机'],
  payload_groups:{Visual_sensor:['高清水下摄像机','浑水水下成像系统','云台摄像机'],Acoustic_sensor:['多波束声呐系统','机械扫描声呐']},
  onboard_payload_groups:{Visual_sensor:['单目水下成像系统','云台摄像机']},
};
const state={phase:'collecting',read_only:false,task_type_key:'pipeline_inspection',editing_slot:'payload',slots:[
  ...['start_time','end_time','start_point'].map(key=>({key,status:'missing',schema_type:'string'})),slot,
]};
const {root,app}=harness();
app.render(state);
let nodes=descendants(root);
assert(nodes.some(e=>e.className==='payload-selector-panel'),'Explicit editor must appear ahead of the three missing time/coordinate slots');
const camera=nodes.find(e=>e.tag==='button' && e.textContent==='高清水下摄像机');
assert(camera,'Supported HD camera must not be inferred to be permanent onboard hardware');
const sonar=nodes.find(e=>e.tag==='button' && e.textContent==='✓ 多波束声呐系统');
assert(sonar,'Committed sonar must be preselected');
camera.click(); sonar.click();
assert.equal(app.sent.length,0,'Option clicks must only change the unsaved local selection');
assert.deepEqual(slot.value,['多波束声呐系统'],'Option clicks must not mutate committed UI slot');
const confirm=nodes.find(e=>e.className==='payload-selector-confirm');
const submission=confirm.click();
assert.equal(app.sent.length,1);
assert(app.sent[0].includes('高清水下摄像机'));
assert(!app.sent[0].includes('多波束声呐系统'),'Confirmation is the complete newly selected list');
assert.equal(app.sidebarPatches.length,0,'An unsaved card selection must not update the authoritative sidebar');
assert.equal(confirm.disabled,true,'Submission must lock its button until the request settles');
// A handled network/server error settles sendMessage without a new UI state.
app.finish();
await submission;
assert.equal(confirm.disabled,false,'Failed submission must allow a deliberate retry');
assert(confirm.textContent.startsWith('确认配置'),'Failed submission must stop displaying syncing');
assert.deepEqual(slot.value,['多波束声呐系统'],'Failed submission must preserve the saved selection');
app.render(state);
nodes=descendants(root);
assert(nodes.some(e=>e.tag==='button' && e.textContent==='✓ 多波束声呐系统'),'Reload restores committed selection, not an unsubmitted choice');
const cancel=nodes.find(e=>e.className==='payload-selector-cancel');
assert(cancel,'An explicit editor must allow cancellation');
cancel.click();
assert.equal(app.sent.at(-1),'取消载荷修改');
app.render({...state,editing_slot:null});
assert(!descendants(root).some(e=>e.className==='payload-selector-panel'),'Valid payload should stop editing after cancellation or submission');
app.render({...state,read_only:true});
assert(!descendants(root).some(e=>e.className==='payload-selector-panel'),'Read-only task cannot be edited');
console.log('Payload editor DOM regressions passed');
}
main().catch(error=>{console.error(error);process.exitCode=1;});
