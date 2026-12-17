"""Deterministic, human-readable test vectors for the three trial intake decisions."""
import json
from pathlib import Path
from collections import Counter

OUT = Path(__file__).resolve().parents[1] / 'tests/fixtures/trial_intents.jsonl'
cases = []
I, B, T = 'pipeline_inspection', 'pipeline_burial', 'tree_valve_operation'
OBS, W = 'OBSROV-75-001', 'WROV-250-001'
U1, U2 = 'LROV-150-001', 'LROV-150-002'


def step(message, task, urgent=False, **fields):
    return dict(message=message, task=task, urgent=urgent, **fields)


def add(category, *steps, reload=False):
    cases.append(dict(id=category[0]+str(len(cases)+1).zfill(3), category=category,
                      reload=reload, steps=steps))


holds = ["机号待定", "具体机器人编号暂不指定", "单机稍后再选", "先别自动选择机器人",
         "具体用一号机还是二号机我还没决定", "设备编号暂未确定", "我先不选机号",
         "哪台机器以后再定", "请不要替我选具体设备", "机器人编号尚未确定"]
for i, hold in enumerate(holds):
    depth = 120 + i * 10
    add("D-暂缓", step(f"创建管缆巡检，水深{depth}米，{hold}。", I, unit=None, depth=depth))
    add("D-冲突", step(f"准备做采油树控制面板插入，机器人先定轻型工作级，{hold}。", T, unit=None, contains=["轻型", "不满足"]))
    add("D-唯一候选", step(f"创建采油树控制面板插入，{hold}。", T, unit=None),
        step(f"水深改为{depth}米", T, unit=None, depth=depth), reload=True)
    add("D-明确后绑定", step(f"创建管缆巡检，{hold}。", I, unit=None),
        step(f"现在指定机器人编号 {U1 if i%2 else U2}", I, unit=U1 if i%2 else U2), reload=True)
    add("D-授权", step(f"创建采油树控制面板插入，先用通用工作级，{hold}。", T, unit=None),
        step("请帮我选一台合适的机器人", T, unit=W))
    add("D-推荐", step(f"请创建管缆巡检，水深{depth}米", I, depth=depth),
        step("请推荐一台合适的机器人", I, unit=None, contains=["确认"]))
    unit = [OBS, U1, U2][i % 3]
    add("D-明确选机", step(f"安排管缆巡检，使用 {unit}，水深{depth}米。", I, unit=unit, depth=depth))
    add("D-修改机号", step(f"新建管缆巡检，机器人用{U1}，水深{depth}米", I, unit=U1, depth=depth),
        step(f"把机器人换成 {U2}，其他参数不变。", I, unit=U2, depth=depth), reload=True)
    add("D-未登记", step(f"创建管缆巡检，设备编号 OBSROV-75-{900+i}，不要自动换成其他机器", I, unit=None))
    add("D-咨询不换机", step(f"创建管缆巡检，机器人用 {unit}，水深{depth+3}米", I, unit=unit, depth=depth+3),
        step(f"只查一下{U1 if unit!=U1 else U2}最大能下潜多深？", I, unit=unit, depth=depth+3), reload=True)

for i, signal in enumerate(["紧急", "紧急处理", "请加急", "立即加急", "先加急", "请紧急处理",
                            "现在加急", "启动紧急模式", "按紧急模式处理", "加急安排"]):
    d = 121+i*5
    add("U-中文紧急", step(f"{signal}！安排管缆巡检，具体机器人用 {OBS}，其他参数我稍后补。", I, True, unit=OBS))
    add("U-面板简称", step(f"{signal}！安排采油树插入，水深{d}米。", T, True, depth=d))
    add("U-英文", step(f"{'Urgent' if i%2 else 'Emergency'} pipeline inspection. Use robot {OBS} at a water depth of {d} meters.", I, True, unit=OBS))
    add("U-加急与缺项", step(f"陵水17-2气田的采油树面板插入要加急安排，水深{d}米，先把还缺什么一次列给我。", T, True, depth=d))
    add("U-明确零级", step(f"{['马上','立即','立刻'][i%3]}下达采油树插入面板任务，优先级{['为零',' 0','设为零','：0'][i%4]}！", T, True))
    add("U-切换为普通", step(f"{signal}！创建管缆巡检，水深{d}米", I, True, depth=d),
        step("取消紧急模式，任务本身保留，接下来按普通模式收集。", I, False, depth=d), reload=True)
    add("U-已有草稿", step(f"创建管缆巡检，水深{d+1}米", I, depth=d+1),
        step(signal+"！", I, True, depth=d+1))
    add("U-先问任务", step(signal+"！", None), step("管缆巡检", I, True), reload=True)
    add("U-普通催办", step(f"今天之内安排一下，创建管缆巡检，水深{d}米", I, depth=d))
    add("U-转述", step(f"领导说“{signal}！安排管缆巡检，水深{d}米”，仅供参考。", None))
    add("U-含义咨询", step(f"请解释一下“{signal}”是什么意思？只解释，不要创建任务。", None))
    add("U-假设", step(f"如果需要{signal}，如何创建采油树插入任务？", None))

pairs = [('管缆巡检', I, '管缆埋设', B), ('管缆埋设', B, '管缆巡检', I),
         ('采油树控制面板插入', T, '管缆巡检', I), ('管缆巡检', I, '采油树控制面板拔出', T),
         ('管缆埋设', B, '采油树控制面板插入', T)]
extras = ['再帮我去楼下买杯咖啡','顺便买一杯奶茶','另外讲个笑话','请写一首诗','帮我订一张机票']
for i in range(10):
    a, ka, b, kb = pairs[i % len(pairs)]
    extra = extras[i % len(extras)]
    x,y = 132+i, 314+i
    both = f"创建{a}，水深{x}米，另外再安排一个{b}，水深{y}米"
    add("M-选第一项", step(both, None, contains=["选择",a,b]),step("第一项",ka,depth=x),reload=True)
    add("M-选第二项", step(both+"。",None,contains=["选择",a,b]),step("第二个",kb,depth=y),reload=True)
    add("M-域外与两任务", step(f"安排{a}，水深{x}米，{extra}，还要创建{b}，水深{y}米", None, contains=["无法","选择"]),
        step("选择第二项",kb,depth=y))
    add("M-先业务", step(f"创建{a}，水深{x}米，{extra}。",ka,depth=x,contains=["无法"]))
    add("M-先域外", step(f"{extra}，请创建{b}，水深{y}米。",kb,depth=y,contains=["无法"]))
    add("M-写入并查询", step(f"创建管缆巡检，水深{x}米，机器人用 {OBS}，再告诉我还缺什么。", I, unit=OBS, depth=x))
    add("M-旧草稿保护", step(f"创建管缆巡检，水深{x}米",I,depth=x),
        step(both,I,depth=x,contains=["保留"]),reload=True)
    add("M-同轮多字段",step(f"创建管缆巡检，机器人用 {U2}，水深{x}米",I,depth=x,unit=U2),
        step(f"把水深改成{y}米，具体机器人改为 {U1}。",I,depth=y,unit=U1))
    add("M-转述不写入",step(f"领导说“创建{a}，水深{x}米”。现在请创建{b}，水深{y}米。",kb,depth=y))
    add("M-分离加急",step(f"紧急处理！创建{a}，水深{x}米，另外再创建{b}，水深{y}米",None,contains=["选择"]),
        step("第二项",kb,depth=y))
if __name__ == "__main__":
    assert Counter(c["id"][0] for c in cases) == {"D":100,"U":120,"M":100}
    assert len({tuple(t["message"] for t in c["steps"]) for c in cases}) == 320
    OUT.write_text("".join(json.dumps(c, ensure_ascii=False)+"\n" for c in cases), encoding="utf-8")

