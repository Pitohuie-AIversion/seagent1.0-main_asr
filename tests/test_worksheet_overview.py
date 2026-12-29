"""Check the original editable worksheet at desktop size in headless Chrome."""
import json
import os
import re
import shutil
import subprocess
from html import escape, unescape
from pathlib import Path


def test_complete_worksheet_from_top_of_sidebar(tmp_path):
    frontend = Path(__file__).resolve().parents[1] / "frontend"
    html = (frontend / "index.html").read_text()
    # Exercise the shipped worksheet markup and snapshot renderer without a running service.
    html = html.replace("static/", frontend.as_uri() + "/")
    exercise = """
    const byId = id => document.getElementById(id);
    const slots = [
      ['task_type','任务类型','采油树控制面板插入'], ['equipment_class','机器人类别','工作级'],
      ['equipment_family','作业系列','通用工作级'], ['equipment_type','型号','250HP'],
      ['equipment_unit_id','机号','WROV-250-001'], ['start_time','开工','2027-01-12T15:00:00'],
      ['end_time','结束','2027-01-12T18:00:00'], ['water_depth','水深',500],
      ['oilfield_name','油田','陵水17-2'], ['oilfield_coordinates','油田坐标','北纬17.525度，东经110.15度'],
      ['wellhead_id','井口','1号井口'], ['payload','携带工具',null]
    ].map(([key,label,value]) => ({key, label:{zh:label}, value, status:value === null ? 'missing' : 'valid'}));
    slots[6].basis = {zh:'开工后 3 小时'};
    slots[11].guidance = {kind:'conversation', term:'携带工具', deferred:false};
    const ui = {task_type_key:'tree_panel_insertion',phase:'collecting',slots,actions:{can_modify:true}};
    const data = {session_id:'test', ui_state:ui};
    updateSidebar(data, 'reply');
    const rail = byId('sidebar').getBoundingClientRect();
    const rows = [...document.querySelectorAll('#collectedFields .field-row,#missingFields .field-row')];
    const fits = rows.length === slots.length && rows.every(row => {
      const rect = row.getBoundingClientRect();
      return rect.height > 0 && rect.top >= rail.top && rect.bottom <= rail.bottom;
    });
    const basis = document.querySelector('.field-basis');
    const row = basis.closest('.field-row');
    const toggle = row.querySelector('button[aria-controls="' + basis.id + '"]');
    const closed = toggle.getBoundingClientRect();
    toggle.click();
    const open = toggle.getBoundingClientRect();
    const explained = !basis.hidden && basis.innerText.includes('3 小时') &&
      toggle.getAttribute('aria-expanded') === 'true' && basis.getBoundingClientRect().top >= open.bottom;
    const pinned = Math.abs(closed.right - row.getBoundingClientRect().right) < 2 &&
      closed.left === open.left && closed.top === open.top;
    toggle.click();
    const collapsed = basis.hidden && toggle.getAttribute('aria-expanded') === 'false';
    const chat = document.querySelector('.chat-area').getBoundingClientRect();
    const share = chat.width / (chat.width + rail.width);
    const chatHasRoom = share >= 0.63 && share <= 0.70;
    const single = !byId('worksheetOverview') && !byId('openOverview');
    ui.slots[10] = {...slots[10],status:'conflict',candidate_value:'2号井口'};
    ui.constraint_state = {hard_violations:[{code:'C008',message:'禁入区'}]};
    updateSidebar(data, 'reply');
    const conflict = byId('collectedFields').querySelector('[data-slot-key="wellhead_id"]').innerText;
    const warning = byId('constraintsCard');
    const visibleWarning = warning.getBoundingClientRect().height > 0 &&
      warning.getBoundingClientRect().top < byId('collectedCard').getBoundingClientRect().top;
    const guidanceText = byId('missingFields').innerText;
    const noRedundantWhyPrompt = !guidanceText.includes('为什么要填') &&
      !guidanceText.includes('Why is this needed?') &&
      byId('missingFields .intake-panel')?.querySelector('form') !== null;
    parent.postMessage(JSON.stringify({fits, explained, pinned, collapsed, chatHasRoom, single, visibleWarning, noRedundantWhyPrompt,
      conflict:conflict.includes('1号井口') && conflict.includes('2号井口')}), '*');
    """
    html = html.replace('</body>', f'<script>window.addEventListener("load", () => {{ {exercise} }});</script></body>')
    page = tmp_path / "worksheet.html"
    # Chrome window chrome varies by platform. Size the actual app viewport explicitly.
    page.write_text('<body><script>onmessage=e=>document.body.dataset.result=e.data</script>'
                    f'<iframe width="1440" height="900" srcdoc="{escape(html, quote=True)}"></iframe></body>')
    chrome = os.getenv("CHROME_BIN") or shutil.which("google-chrome") or shutil.which("chromium")
    assert chrome, "Worksheet regression requires Chrome or Chromium (CHROME_BIN)."
    output = subprocess.run([chrome, "--headless", "--no-sandbox", "--disable-gpu",
                             f"--user-data-dir={tmp_path / 'profile'}", "--window-size=1440,900",
                             "--dump-dom", page.as_uri()], capture_output=True, text=True,
                            check=True, timeout=30).stdout
    match = re.search(r'<body[^>]* data-result="([^"]+)"', output)
    assert match, "The worksheet did not finish rendering."
    result = json.loads(unescape(match[1]))
    assert all(result.values()), result
