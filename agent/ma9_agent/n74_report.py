"""A local, human-readable view of the checkpoint. Never used for control."""

from datetime import datetime

STATUS = {
    "scanned": "已读取条件",
    "rescanned": "已复核",
    "preview": "预演完成",
    "receipt": "已结算，等待复核条件",
    "settled": "已结算",
    "skipped": "已跳过",
    "advance": "转入下一阶段",
    "limit": "已达到场数上限",
    "tickets": "余票不足",
    "locked": "前置条件不足",
    "waiting": "等待自然回油",
    "end": "已检查可用阶段",
    "backfill_exhausted": "第一章暂无可回补项目",
}


def progress_text(data, *, stop=None):
    """Only the overview supplies a confirmed total. Never add projected rewards."""
    rows = [
        "N VISION 74 · 称霸巅峰赛",
        f"最近章节页 {data['done']}/{data['total']}  ·  {STATUS.get(data['status'],data['status'])}",
    ]
    if stop:
        rows.append(f"已安全停止 · {stop}")
    elif data.get("waiting_for"):
        plan = data["waiting_for"]
        due = datetime.fromtimestamp(plan["until"]).strftime("%m-%d %H:%M")
        rows.append(f"本次等待至本机 {due} 左右复查阶段 {plan['stage']} · 不买油，不买票")
    gate = data.get("gate")
    if data.get("status") == "locked" and data.get("required"):
        gate = data["resume"], data["required"]
    if gate and gate[1]:
        rows.append(f"阶段 {gate[0]} 需要 {gate[1]} 个条件 · 按章节页还差 {max(0,gate[1]-data['done'])} 个")
    if data.get("resume"):
        rows.append(f"下次复核阶段 {data['resume']} · 启动时重新查验票、油和地图")
    if "refills_used" in data:
        cost = data.get("refill_tokens")
        rows.append(
            f"本次核销活动票补满 {data['refills_used']} 次"
            + (f" · {cost} 蓝币" if cost is not None else "")
        )
    rows.append("排名赛 1、6、11、16 始终跳过。以下为上次读取的单人条件。")
    for level in range(2, 21):
        if level % 5 == 1:
            continue
        item = data["history"].get(str(level), {})
        goals = item.get("goals")
        if not goals:
            continue
        done = sum(a for a, b in goals.values())
        total = sum(b for a, b in goals.values())
        reason = item.get("reason")
        rows.extend(
            [
                "",
                f"第 {(level-1)//5+1} 章 · 阶段 {level} · {item.get('car') or '车型待核实'} · {done}/{total}",
            ]
        )
        run = item.get("last_race")
        if run:
            rows.append(
                f"  上场 {run['map'][0]} / {run['map'][1]} · {run.get('time') or '未读取成绩'} · 结算余票 {run['tickets']}"
            )
            if run.get("awaiting_scan"):
                rows.append("  已确认本场结算，以下条件仍为赛前读数")
        if done == total:
            rows.append("  已全部完成")
            continue
        if reason:
            rows.append("  上次状态 · " + reason)
            if reason in ("缺油", "已用完本次油量") and item.get("fuel_due"):
                due = datetime.fromtimestamp(item["fuel_due"]).strftime("%m-%d %H:%M")
                rows.append(f"  可复查油量时间约为本机 {due}")
        for label, (a, b) in goals.items():
            if a < b:
                rows.append(f"  {a}/{b}  {label}")
    rows.extend(["", f"本机日志 debug/n74/{data['log']}/events.jsonl"])
    return "\n".join(rows) + "\n"
