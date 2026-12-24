"""只读重放历史正式信号，另存新旧对照。不会调用引擎、迁移数据库或触发通知。"""
from __future__ import annotations

import csv
import json
import sqlite3
from datetime import datetime
from functools import lru_cache
from pathlib import Path

from . import costs, history, journal


def compare(db: sqlite3.Connection, cfg: dict, as_of: datetime) -> tuple[list[dict], dict]:
    """每个历史 ID 占一行。待结、未放行和自主录单只标来源，不补造胜负。"""
    records = db.execute(
        "SELECT id, ts, date, code, name, op, ai_state, side, price, target, stop, approved, "
        "graded, shares, notional, cost_pct, fill_price, v_result, v_net, v_minutes "
        "FROM signals WHERE ts<=? ORDER BY id", (str(as_of),),
    ).fetchall()
    load_store = lru_cache(maxsize=16)(history.load_store)
    rows, changes = [], {}

    def snapshots(code, day):
        return journal.overnight_snapshots(db, code, day)

    for record in records:
        s = dict(record)
        row = {"ID": s["id"], "信号时间": s["ts"], "代码": s["code"], "名称": s["name"],
               "方向": s["side"], "参考价": s["price"], "股数": s["shares"]}
        rows.append(row)
        if journal.is_manual_signal(s) or not s["approved"]:
            row["范围"] = "手动录单" if journal.is_manual_signal(s) else "未放行"
            continue
        o = history.grade_signal(s, cfg, load_store(s["code"]), as_of, snapshots)
        amt = s["notional"] or costs.notional(cfg, s["price"], s["shares"])
        old = s["v_net"]
        row.update(名义金额=amt, 记录成本率=s["cost_pct"], 原结果=s["v_result"], 原分钟=s["v_minutes"],
                   原净率=old, 原净额=amt * old if old is not None else None)
        if not o or o["deferred"] or not s["graded"] or old is None:
            row["范围"] = "行情不足" if not o else "待结"
            continue
        row["范围"] = "已结"
        # 旧单沿用当时费率。另两列按相同的名义金额、现行费率与压力滑点独立计算。
        px = s["fill_price"] or s["price"]
        fee = costs.round_trip_pct(cfg, px, s["shares"], code=s["code"])
        stress = costs.stress_round_trip_pct(cfg, px, s["shares"], code=s["code"])
        exit_info = o.get("v_exit", {})
        row.update(新结果=o["result"], 新分钟=o["minutes"], 新净率=o["net"], 新净额=amt * o["net"],
                   净额差=amt * (o["net"] - old), 现费率净额=amt * (o["gross"] - fee),
                   压力净额=amt * (o["gross"] - stress), 隔夜天数=o["days_held"],
                   行情来源=o.get("source", "minute"), 隔夜触发时间=o.get("ts"),
                   隔夜止损线=exit_info.get("stop"), 隔夜止损模拟价=exit_info.get("price"))
        for lag, q in exit_info.get("delays", {}).items():
            if q:
                row[f"延迟{lag}秒时间"] = q["ts"]
                row[f"延迟{lag}秒价格"] = q["price"]
                row[f"延迟{lag}秒净额"] = q["net"] * amt
        if (s["v_result"] != o["result"] or abs(old - o["net"]) > 1e-12
                or s["v_minutes"] != o["minutes"] or exit_info):
            changes[str(s["id"])] = {
                "original": journal.grade_baseline(s), "result": o["result"],
                "net": o["net"], "minutes": o["minutes"], "v_exit": exit_info or None,
            }
    return rows, changes


def export(cfg: dict, out: Path, *, for_report: bool = False) -> None:
    if out.suffix.lower() != ".csv":
        raise ValueError("对照表请指定新的 .csv 路径")
    with journal.readonly() as db:
        db.execute("BEGIN")
        rows, changes = compare(db, cfg, datetime.now())
    fields = list(dict.fromkeys(k for row in rows for k in row))
    out.parent.mkdir(exist_ok=True, parents=True)
    with out.open("x", encoding="utf-8-sig", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=fields)
        writer.writeheader()
        writer.writerows(rows)
    if for_report:
        path = journal.REGRADE_PATH
        path.parent.mkdir(exist_ok=True, parents=True)
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(changes, ensure_ascii=False, allow_nan=False), encoding="utf-8")
        tmp.replace(path)
    done = [r for r in rows if r["范围"] == "已结"]
    print(f"共 {len(rows)} 条，已结系统信号 {len(done)} 条，"
          f"原净额 {sum(r['原净额'] for r in done):+.2f} 元，复算 {sum(r['新净额'] for r in done):+.2f} 元。"
          f"对照表 {out}")
