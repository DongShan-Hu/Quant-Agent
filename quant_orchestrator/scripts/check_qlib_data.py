"""qlib 数据目录完整性体检.

存在的理由：qlib 的 `.bin` 文件不自带日期，只有一个「起始下标」指向
`calendars/day.txt`。日历一旦被换掉，所有没跟着重写的 `.bin` 就会被按新日历
解读 —— 价格全部对错日期，而且**不报任何错**。

`DumpDataAll` 正是按输入 CSV 目录重写日历和 instruments 的。往一个已经装了
几千只股票的目录里 dump 少数几只，剩下的就全部错位。

用法:
    py -3.12 -m quant_orchestrator.scripts.check_qlib_data
    py -3.12 -m quant_orchestrator.scripts.check_qlib_data --qlib-dir D:/path/to/cn_data
    py -3.12 -m quant_orchestrator.scripts.check_qlib_data --sample 500   # 只抽查500只

退出码 0=健康, 1=发现问题（可用于 CI / 刷新后自检）。
"""

from __future__ import annotations

import argparse
import os
import struct
import sys
from pathlib import Path

DEFAULT_QLIB_DIR = Path(os.getenv("QLIB_CN_DATA", str(Path.home() / ".qlib" / "qlib_data" / "cn_data")))

HEADER_BYTES = 4      # 首 4 字节是 float32 的起始下标
VALUE_BYTES = 4       # 之后每个值 float32


def read_bin_span(path: Path) -> tuple[int, int]:
    """返回 (start_index, n_bars)。不读取全部数据，只看文件大小。"""
    raw_size = path.stat().st_size
    with path.open("rb") as fh:
        start = int(struct.unpack("<f", fh.read(HEADER_BYTES))[0])
    return start, (raw_size - HEADER_BYTES) // VALUE_BYTES


TAIL_DAYS = 10               # 回看多少个交易日来判断末尾覆盖率
TAIL_DROP_TOLERANCE = 0.95   # 末日覆盖率低于前几日中位数的这个比例就告警


def _tail_coverage(cal: list[str], end_idx: list[int], report: dict) -> list[dict]:
    """末尾几个交易日各有多少只股票覆盖到 —— 抓「最后一天只抓了一半」。

    全市场刷新要跑几个小时，早抓的股票拿不到当天数据、晚抓的拿得到。日历会因为
    「有些股票有」而多出这一天，于是**最后一天变成一个按抓取顺序偏倚的子样本**。
    在这一天做横截面就是拿一个有偏子集算因子，而且**不报任何错**
    （实测 2026-08-14 覆盖率 81.6%，前一天 99.9%）。

    只用 `.bin` 的 (start, bars) 算，不读数值，所以是零成本的。
    注意退市/长期停牌的票本来就在末尾之前结束 —— 所以判据是**末日相对前几日的
    骤降**，不是绝对覆盖率。
    """
    if not cal or not end_idx:
        return []
    n = len(cal)
    look = min(TAIL_DAYS, n)
    rows = []
    for i in range(n - look, n):
        covered = sum(1 for e in end_idx if e >= i + 1)
        rows.append({"date": cal[i], "covered": covered,
                     "pct": covered / len(end_idx) if end_idx else 0.0})

    if len(rows) >= 3:
        prior = sorted(r["covered"] for r in rows[:-1])
        median_prior = prior[len(prior) // 2]
        last = rows[-1]
        if median_prior and last["covered"] < median_prior * TAIL_DROP_TOLERANCE:
            report["warnings"].append(
                f"末日 {last['date']} 只有 {last['covered']} 只股票有数据，"
                f"前 {look - 1} 日中位数是 {median_prior} 只 "
                f"({last['covered'] / median_prior:.1%})。刷新跨越了交易日，"
                f"这一天是按抓取顺序偏倚的子样本 —— 别在这一天做横截面，"
                f"或重跑一次 --mode update 补齐。"
            )
    return rows


def check(qlib_dir: Path, sample: int | None = None, field: str = "close") -> dict:
    """扫描整个数据目录，返回体检报告 dict。"""
    cal_file = qlib_dir / "calendars" / "day.txt"
    feat_dir = qlib_dir / "features"
    inst_dir = qlib_dir / "instruments"

    report: dict = {"qlib_dir": str(qlib_dir), "errors": [], "warnings": []}

    if not cal_file.exists():
        report["errors"].append(f"日历缺失: {cal_file}")
        return report
    cal = cal_file.read_text(encoding="utf-8").strip().splitlines()
    report["calendar"] = {"n_days": len(cal), "start": cal[0], "end": cal[-1]}

    if not feat_dir.exists():
        report["errors"].append(f"features 目录缺失: {feat_dir}")
        return report

    subdirs = sorted(p for p in feat_dir.iterdir() if p.is_dir())
    if sample:
        step = max(1, len(subdirs) // sample)
        subdirs = subdirs[::step]

    ok, overflow, missing, end_idx = [], [], [], []
    for sub in subdirs:
        binf = sub / f"{field}.day.bin"
        if not binf.exists():
            missing.append(sub.name)
            continue
        start, bars = read_bin_span(binf)
        if start + bars > len(cal):
            overflow.append({"instrument": sub.name, "start": start, "bars": bars,
                             "end_index": start + bars})
        else:
            ok.append(sub.name)
            end_idx.append(start + bars)          # 该股数据覆盖到的日历下标（不含）

    report["scanned"] = len(subdirs)
    report["aligned"] = len(ok)
    report["misaligned"] = len(overflow)
    report["missing_field"] = len(missing)
    report["misaligned_samples"] = overflow[:10]
    report["tail_coverage"] = _tail_coverage(cal, end_idx, report)

    if overflow:
        report["errors"].append(
            f"{len(overflow)}/{len(subdirs)} 只股票的 .bin 长度超出日历 "
            f"({len(cal)} 天) —— 这些数据被按错误日期读取，静默出错。"
            f" 成因通常是往已有数据目录里 DumpDataAll 了一个子集。"
        )

    # instruments 文件的日期区间 vs 日历
    if inst_dir.exists():
        insts = {}
        for f in sorted(inst_dir.glob("*.txt")):
            lines = [ln for ln in f.read_text(encoding="utf-8").strip().splitlines() if ln.strip()]
            ends = [ln.split("\t")[-1] for ln in lines if "\t" in ln]
            insts[f.stem] = {"n": len(lines), "max_end": max(ends) if ends else None}
            if ends and max(ends) < cal[-1]:
                report["warnings"].append(
                    f"instruments/{f.name} 成分区间只到 {max(ends)}，日历到 {cal[-1]}；"
                    f"按此universe取数会拿不到近期数据。"
                )
        report["instruments"] = insts

    return report


def print_report(rep: dict) -> None:
    print(f"数据目录: {rep['qlib_dir']}")
    if "calendar" in rep:
        c = rep["calendar"]
        print(f"日历    : {c['n_days']} 个交易日  {c['start']} → {c['end']}")
    if "scanned" in rep:
        print(f"扫描    : {rep['scanned']} 只  |  对齐 {rep['aligned']}  "
              f"错位 {rep['misaligned']}  缺字段 {rep['missing_field']}")
    if rep.get("instruments"):
        print("universe:")
        for name, v in rep["instruments"].items():
            print(f"  {name:10} {v['n']:>5} 只   成分截止 {v['max_end']}")
    if rep.get("tail_coverage"):
        print("末尾覆盖:")
        for r in rep["tail_coverage"][-5:]:
            print(f"  {r['date']}  {r['covered']:>6} 只  {r['pct']:6.1%}")
    if rep.get("misaligned_samples"):
        print("错位样本:")
        for s in rep["misaligned_samples"]:
            print(f"  {s['instrument']:12} start={s['start']:<6} bars={s['bars']:<6} "
                  f"end_index={s['end_index']}")
    for w in rep.get("warnings", []):
        print(f"⚠️  {w}")
    for e in rep.get("errors", []):
        print(f"❌ {e}")
    if not rep.get("errors"):
        print("✅ 未发现对齐问题")


def main() -> int:
    ap = argparse.ArgumentParser(description="qlib 数据目录完整性体检")
    ap.add_argument("--qlib-dir", type=Path, default=DEFAULT_QLIB_DIR)
    ap.add_argument("--sample", type=int, default=None, help="只抽查 N 只（默认全扫）")
    ap.add_argument("--field", type=str, default="close")
    args = ap.parse_args()

    rep = check(args.qlib_dir, sample=args.sample, field=args.field)
    print_report(rep)
    return 1 if rep.get("errors") else 0


if __name__ == "__main__":
    sys.exit(main())
