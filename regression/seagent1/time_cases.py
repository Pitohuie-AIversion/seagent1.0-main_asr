"""Frozen business-clock cases. Expected values use datetime arithmetic, not the application parser."""

from datetime import datetime, timedelta
from pathlib import Path
import json

DATA = Path(__file__).with_name("time_cases.jsonl")
BASE = datetime(2026, 12, 18, 8)
DAY = timedelta(days=1)
H = timedelta(hours=1)
M = timedelta(minutes=1)
CREATE = "帮我创建管缆巡检任务，"


def iso(dt):
    return dt and dt.isoformat(timespec="seconds")


def window(a, b):
    return f"开始时间{iso(a)}，结束时间{iso(b)}"


def complete(a, b, depth):
    return (
        CREATE + window(a, b) + "，管缆类型海底油气管道，起点(17.60,111.00)，终点(17.70,111.10)，"
        f"具体机器人编号OBSROV-75-001，携带工具为多波束声呐系统，水深{depth}米。"
    )


def step(text, a=None, b=None, *, review=False):
    return dict(input=text, start_time=iso(a), end_time=iso(b), review=review)


def draft(a, b):
    return step(CREATE + window(a, b), a, b)


def samples():
    for i in range(35):
        a = BASE + (i + 1) * DAY + (i % 9) * H + (i * 7 % 60) * M
        b = a + (i % 4 + 1) * H
        text = (
            window(a, b),
            f"从{iso(a)}到{iso(b)}",
            f"结束时间为{iso(b)}，开始时间为{iso(a)}",
            f"开始时间{a:%Y-%m-%d %H:%M}，结束时间{b:%Y-%m-%d %H:%M}",
            f"作业时段为{iso(a)}至{iso(b)}",
        )[i % 5]
        yield "明确日期", [step(CREATE + text, a, b)], {}
    for i in range(35):
        d = (i // 5) % 3 + 1
        day = ("明天", "后天", "大后天")[d - 1]
        k = i // 5 + 1
        label = ("一", "二", "三", "四", "五", "六", "七")[k - 1]
        a = BASE.replace(hour=12 + k) + d * DAY
        b = a + 2 * H
        if i % 5 == 0:
            text = f"{day}下午{label}点开始，下午{k + 2}点结束"
        elif i % 5 == 1:
            a += 30 * M
            text = f"{day}下午{k}点半开始，持续90分钟"
        elif i % 5 == 2:
            a += 15 * M
            b += 15 * M
            text = f"开始时间为{day}下午{label}点一刻，持续两小时"
        elif i % 5 == 3:
            a += (k * 3) * M
            b += (k * 3) * M
            text = f"{day}{a:%H:%M}开始，{b:%H:%M}收工"
        else:
            a = BASE.replace(hour=k + 3) + d * DAY
            b = a + H
            text = f"开始时间{day}上午{k + 3}点，持续一个小时"
        yield "中文相对时间", [step(CREATE + text, a, b)], {}
    for i in range(30):
        a = BASE + (i + 1) * M
        t, length = (
            ("半小时", 30),
            ("一个半小时", 90),
            ("2.5小时", 150),
            ("两小时30分", 150),
            ("90分钟", 90),
            ("三个小时", 180),
        )[i % 6]
        b = a + length * M
        text = f"结束时间{iso(b)}，持续{t}" if (i // 6) % 2 else f"开始时间{iso(a)}，持续{t}"
        yield "时长推算", [step(CREATE + text, a, b)], {}
    for i in range(40):
        a = BASE + (i + 1) * M
        b = a + 4 * H
        text, x, y = (
            ("整体推迟半小时", a + 30 * M, b + 30 * M),
            ("整体提前15分钟", a - 15 * M, b - 15 * M),
            ("结束时间延后30分钟", a, b + 30 * M),
            ("作业时长缩短一小时", a, b - H),
            ("把开始时间改成" + iso(a + H), a + H, b + H),
            ("开始时间改为" + iso(a + H) + "，结束时间不变", a + H, b),
            ("把结束时间改为" + iso(b + 2 * H), a, b + 2 * H),
            ("作业时长改为两小时", a, a + 2 * H),
            ("时间调整为" + window(a + H, b + 2 * H), a + H, b + 2 * H),
            ("将任务推迟45分钟", a + 45 * M, b + 45 * M),
        )[i % 10]
        yield "已有草稿修改", [draft(a, b), step(text, x, y)], {}
    for i in range(30):
        a = BASE + (i + 1) * M
        b = a + 3 * H
        first, last = (
            (step(CREATE + "开始时间" + iso(a), a), "结束时间" + iso(b)),
            (step(CREATE + "结束时间" + iso(b), None, b), "开始时间" + iso(a)),
            (step(CREATE + "持续3小时", review=True), "开始时间" + iso(a)),
            (step(CREATE + "开始时间" + iso(a), a), "持续3小时"),
            (draft(a - H, b - H), "补充参数，" + window(a, b)),
        )[i % 5]
        yield "多轮与继承", [first, step(last, a, b)], {"reload": True}
    for i in range(30):
        a = BASE + (i + 1) * M
        b = a + 3 * H
        text = (
            window(a + H, b) + "，持续五小时",
            "开始时间2026-02-30T09:00:00，结束时间" + iso(b),
            "开始时间改为明天上午9点或者10点",
            "开始时间" + iso(a + H) + "，结束时间待定",
            "开始时间改为" + iso(b + H) + "，结束时间不变",
            "改成" + window(b, a),
        )[i % 6]
        yield "冲突与非法", [draft(a, b), step(text, a, b, review=True)], {}
    for i in range(30):
        a = BASE + (i + 1) * M
        b = a + 3 * H
        text = (
            "如果改成明天上午10点开始会怎么样？",
            "不要把开始时间改为" + iso(a + H),
            "查询现在的作业开始时间和结束时间",
            "假设作业时间为" + window(a + H, b + H) + "，可以吗？",
            "先别改结束时间，下午3点只是参考",
            "开始时间改为" + iso(a + H) + "，不对，改为" + iso(a + 2 * H),
        )[i % 6]
        correct = i % 6 == 5
        yield (
            "否定假设与纠正",
            [draft(a, b), step(text, a + 2 * H if correct else a, b + 2 * H if correct else b)],
            {},
        )
    for i in range(20):
        a = (
            datetime.fromisoformat(
                ("2026-12-31", "2027-01-31", "2028-02-29", "2027-04-30", "2027-05-01")[i % 5] + "T23:00:00"
            )
            + i * M
        )
        b = a + 3 * H
        text = (
            f"开始时间{iso(a)}，结束时间次日凌晨2点",
            f"开始时间{iso(a)}，持续3小时",
            f"开始时间{iso(a)}+08:00，结束时间{iso(b - 8 * H)}Z",
            f"开始时间{iso(a)}，结束时间{b:%H:%M}",
            f"开始时间{iso(a - 8 * H)}Z，结束时间{iso(b)}+08:00",
        )[i % 5]
        if i % 5 == 0:
            b = b.replace(minute=0)
        yield "跨日与时区", [step(CREATE + text, a, b)], {}
    for i in range(30):
        a = BASE + (i + 1) * M
        b = a + 3 * H
        fault = ("omit", "wrong", "partial", "duration", "conflict")[i % 5]
        yield (
            "模型故障注入",
            [draft(a - H, b - 2 * H), step("修改时间，" + window(a, b), a, b)],
            {"fault": fault},
        )
    for i in range(20):
        future = i % 4 == 3
        a = BASE + (125 if future else 5) * M + i * M
        b = a + 3 * H
        flow = ("restore", "publish", "surge", "schedule")[i % 4]
        yield "跨模块联动", [step(complete(a, b, 310 + i), a, b)], {"flow": flow, "reload": True}


def generate():
    for n, (name, steps, options) in enumerate(samples(), 1):
        yield dict(
            id=f"T{n:03}",
            category=name,
            clock=iso(BASE),
            holdout=(n - 1) % 5 == ((n - 1) // 5) % 5,
            steps=steps,
            **options,
        )


if __name__ == "__main__":
    DATA.write_text("".join(json.dumps(c, ensure_ascii=False) + "\n" for c in generate()))
