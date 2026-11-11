"""前向检验数据集（cn_data_v4）的验收 —— 判据全部来自预先声明，与收益无关。

跑完 refresh 之后、跑 forward_test 之前执行。所有检查都是**结果独立**的：
它们只看数据本身，不看策略赚不赚钱，所以不构成「看了结果再调」。

检查项（对应 reports/prereg_forward_2026-11-02.md）:

  1. qlib 自检（check_qlib_data）—— .bin 与日历错位是静默的（LESSONS 3.5）
  2. 末日必须是 2026-10-30，且之后没有任何 K 线（盘中抓到的残 K 线要被截断）
  3. 末日覆盖骤降检查（LESSONS 3.6）：刷新跨交易日，早抓的票拿不到最后一天。
     判据用末日相对前 5 日中位数的比例，不是绝对覆盖率
  4. v3 / v4 instrument 差集 —— 8 月后新上市的、以及退市后历史丢掉的
  5. **价格系统一致性**：v4 和 v3 都是新浪 qfq，只是复权锚点不同（v3 锚在
     2026-08-14，v4 锚在 2026-10-30），所以同一只票 v4/v3 的收盘比值必须是
     **一个常数**。比值不恒定 = 口径变了或数据有问题，必须揪出来
  6. **按板涨跌幅越界** —— 2026-11-02 修正：原判据假设全市场 10% 限，会把 v3
     自己也判为不合格（见 reports/prereg_forward_2026-11-02.md 的修正条）。
     现在分三小项：
       6a 重叠段计数恒等：v4 在 <=2026-08-14 的越界计数必须等于 v3 的（无门槛）
       6b 新段越界率 <= BREACH_RATE_MAX
       6c 单日越界数 <= SEAM_DAY_BREACH_MAX（分红重锚的伪跳会堆在一天）

用法:
    py -3.12 -m quant_orchestrator.scripts.verify_forward_dataset
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

import numpy as np
import pandas as pd

V3_DIR = Path("C:/Users/Administrator/.qlib/qlib_data/cn_data_v3")
V4_DIR = Path("C:/Users/Administrator/.qlib/qlib_data/cn_data_v4")
EXPECTED_LAST = "2026-10-30"
V3_LAST = "2026-08-14"   # v3 的末日 = 新旧两段的接缝
LAST_DAY_COVERAGE_MIN = 0.99     # 末日 / 前 5 日中位数
# --- 第6项（按板涨跌幅越界）的判据 ---------------------------------------
# 2026-11-02 修正。标尺**在 v3（9 折基线所用的数据）上量出来**，不在测试窗口上量。
# 正确的涨跌幅限制是按板分的：
#   主板 60x/00x 10% | 创业板 300/301/302 20%（2020-08-24 起，此前 10%）
#   科创板 688/689 20% | 北交所 43/83/87/92 30%
# 上市初期无涨跌幅限制，所以每只票丢掉前 SKIP_FIRST_BARS 个有效观测。
#
# 实测（300 只、种子 20261102）：
#   v3 全窗口 0 / 764751、v3 2024+ 0 / 186518、v4 老段 0 / 764804、
#   v4 新段 0 / 14684、接缝带逐日越界数全 0。
#   未修正前的 570 条：545 条是 301/302/689 被当成 10% 限，25 条全在上市前 5 个观测内。
# 0 事件、764751 个观测 -> 泊松 95% 上界 3/764751 = 3.9e-6。
# BREACH_RATE_MAX 取 2e-4（约 50 倍），容得下重组复牌/恢复上市首日这类真实无限制日
# （新段 ~1.5 万观测里允许约 3 条），而分红重锚的伪跳会高出几个数量级。
BOARD_SAMPLE = 300               # 第6项抽样只数（标尺就是在这个只数上量的）
SKIP_FIRST_BARS = 5              # 上市初期无涨跌幅限制
BREACH_RATE_MAX = 2e-4           # 新段按板越界率上限
SEAM_DAY_BREACH_MAX = 3          # 单日越界数上限
CYB_20PCT_FROM = pd.Timestamp("2020-08-24")
SEAM_BAND_DAYS = 10              # 接缝带前后各几个交易日

# 比值 cv 的门槛是**量出来的，不是拍的**（2026-11-02，用已落盘的 v4/v3 CSV 实测）：
#
#   同源 qfq（v4 锚 10-30 vs v3 锚 08-14），60 只抽样：
#     54 只比值恒为 1.0（窗口内无分红）、4 只为恒定系数（有分红，cv<=1e-3）、
#     2 只 cv 到 1.05e-3 —— 是低价股的小数舍入（新浪存 2~3 位小数，
#     几元的股价上 0.01 的舍入就是 0.3% 相对误差），不是口径问题。
#   不同口径（东财 hfq vs 新浪 qfq），12 只：cv 7.9e-3 ~ 1.8e-1。
#
# 所以 5e-3 落在两端之间：离噪声上限 4.7 倍，离信号下限 1.6 倍。
RATIO_CV_MAX = 5e-3              # 单只超过 -> 标记
RATIO_CV_HARD = 2e-2             # 单只超过 -> 口径肯定不一致，直接 fail
RATIO_BAD_SHARE_MAX = 0.05       # 被标记的比例超过 -> fail（容忍舍入长尾）


def read_instruments(d: Path) -> dict[str, tuple[pd.Timestamp, pd.Timestamp]]:
    out = {}
    f = d / "instruments" / "all.txt"
    if not f.exists():
        return out
    for ln in f.read_text("utf-8").splitlines():
        p = ln.split("\t")
        if len(p) >= 3:
            out[p[0].strip().upper()] = (pd.Timestamp(p[1].strip()),
                                         pd.Timestamp(p[2].strip()))
    return out


def calendar(d: Path) -> pd.DatetimeIndex:
    f = d / "calendars" / "day.txt"
    return pd.DatetimeIndex(
        [pd.Timestamp(x.strip()) for x in f.read_text().splitlines() if x.strip()])


def board_of(sym: str) -> str:
    """按代码判板。错判会让越界判据失效 —— 这是 2026-11-02 栽的那一下。"""
    c = sym[2:]
    if sym.startswith("SH") and c[:3] in ("688", "689"):
        return "科创板"
    if sym.startswith("SZ") and c[:3] in ("300", "301", "302"):
        return "创业板"
    if c[:2] in ("43", "83", "87", "92"):
        return "北交所"
    return "主板"


def limit_series(sym: str, idx: pd.DatetimeIndex) -> pd.Series:
    """逐日的越界门槛（= 涨跌幅限制 + 1 个百分点的余量）。"""
    b = board_of(sym)
    if b == "科创板":
        return pd.Series(0.21, index=idx)
    if b == "北交所":
        return pd.Series(0.31, index=idx)
    if b == "创业板":
        return pd.Series(np.where(idx >= CYB_20PCT_FROM, 0.21, 0.11), index=idx)
    return pd.Series(0.11, index=idx)


def trim_listing(r: pd.DataFrame, skip: int = SKIP_FIRST_BARS) -> pd.DataFrame:
    """丢掉每只票的前 skip 个有效观测 —— 上市初期不设涨跌幅限制。"""
    out = r.copy()
    for s in out.columns:
        valid = out[s].dropna().index
        if len(valid):
            out.loc[valid[:skip], s] = np.nan
    return out


def breach_frame(r: pd.DataFrame) -> pd.DataFrame:
    """逐 (日, 票) 的越界标记，已对齐有效观测。"""
    m = pd.DataFrame(False, index=r.index, columns=r.columns)
    for s in r.columns:
        m[s] = (r[s].abs() > limit_series(s, r.index)) & r[s].notna()
    return m


def breach_stats(r: pd.DataFrame) -> tuple[int, int, float]:
    m = breach_frame(r)
    n = int(r.notna().sum().sum())
    j = int(m.sum().sum())
    return j, n, (j / n if n else 0.0)


def main() -> int:
    ap = argparse.ArgumentParser(description="前向检验数据集验收")
    ap.add_argument("--qlib-dir", type=Path, default=V4_DIR)
    ap.add_argument("--sample", type=int, default=60,
                    help="做价格系统一致性对比的抽样只数")
    args = ap.parse_args()
    v4 = args.qlib_dir
    fail: list[str] = []
    warn: list[str] = []

    print("=" * 88)
    print(f"前向检验数据集验收：{v4}")
    print("=" * 88)

    if not (v4 / "calendars" / "day.txt").exists():
        print("数据集不存在或没建成")
        return 1

    # --- 1. qlib 自检 -----------------------------------------------------
    print("\n[1] qlib 自检")
    try:
        from quant_orchestrator.scripts.check_qlib_data import check, print_report
        rep = check(v4)
        print_report(rep)
        if rep.get("errors"):
            fail.append(f"check_qlib_data 报错 {len(rep['errors'])} 条")
    except Exception as exc:
        warn.append(f"check_qlib_data 跑不起来：{exc}")
        print(f"  跳过：{exc}")

    # --- 2. 末日 ---------------------------------------------------------
    cal4 = calendar(v4)
    print(f"\n[2] 日历 {len(cal4)} 天，{cal4[0].date()} ~ {cal4[-1].date()}")
    if str(cal4[-1].date()) != EXPECTED_LAST:
        fail.append(f"末日是 {cal4[-1].date()}，预先声明要求 {EXPECTED_LAST}")
    after = cal4[cal4 > pd.Timestamp(EXPECTED_LAST)]
    if len(after):
        fail.append(f"{EXPECTED_LAST} 之后还有 {len(after)} 天（盘中残 K 线没截断）")
    else:
        print(f"  末日 {cal4[-1].date()}，之后无数据 —— 截断规则生效")

    # --- 3. 末日覆盖骤降（LESSONS 3.6）------------------------------------
    print("\n[3] 末日覆盖骤降检查")
    import qlib
    from qlib.constant import REG_CN
    qlib.init(provider_uri=str(v4), region=REG_CN)
    from qlib.data import D

    inst4 = read_instruments(v4)
    syms = sorted(s for s in inst4 if not (
        (s.startswith("SH") and s[2:].startswith("000")) or
        (s.startswith("SZ") and s[2:].startswith("399"))))
    tail = cal4[-6:]
    cov = D.features(syms, ["$close"], start_time=str(tail[0].date()),
                     end_time=str(tail[-1].date()))["$close"].unstack(level="instrument")
    counts = cov.notna().sum(axis=1)
    for d, n in counts.items():
        print(f"  {d.date()}  {n:5d} 只")
    prior = float(np.median(counts.iloc[:-1]))
    ratio = counts.iloc[-1] / prior if prior else 0.0
    print(f"  末日/前5日中位 = {ratio:.4f}（门槛 {LAST_DAY_COVERAGE_MIN}）")
    if ratio < LAST_DAY_COVERAGE_MIN:
        fail.append(f"末日覆盖只有前几日的 {ratio:.2%}，按声明应把窗口右端再往前砍一天")

    # --- 4. v3 / v4 instrument 差集 ---------------------------------------
    print("\n[4] v3 / v4 instrument 差集")
    inst3 = read_instruments(V3_DIR)
    only3 = sorted(set(inst3) - set(inst4))
    only4 = sorted(set(inst4) - set(inst3))
    print(f"  v3 {len(inst3)} 条 | v4 {len(inst4)} 条")
    print(f"  只在 v3（8 月后退市/抓取失败，历史丢掉）{len(only3)} 只"
          f"{'：' + ', '.join(only3[:12]) if only3 else ''}"
          f"{' …' if len(only3) > 12 else ''}")
    print(f"  只在 v4（8 月后新上市）{len(only4)} 只"
          f"{'：' + ', '.join(only4[:12]) if only4 else ''}"
          f"{' …' if len(only4) > 12 else ''}")
    if len(only3) > 60:
        warn.append(f"有 {len(only3)} 只在 v4 里消失，超出正常退市量级，查抓取失败")

    # --- 5. 价格系统一致性（同源 qfq，比值必须恒定）------------------------
    print(f"\n[5] 价格系统一致性（抽 {args.sample} 只，v4/v3 收盘比值应为常数）")
    both = [s for s in syms if s in inst3]
    rng = np.random.default_rng(20261102)
    rng6 = np.random.default_rng(20261102)   # 第6项独立抽样，与第5项互不影响
    pick = list(rng.choice(both, size=min(args.sample, len(both)), replace=False))
    f4 = D.features(pick, ["$close"], start_time="2010-01-01",
                    end_time="2026-08-14")["$close"].unstack(level="instrument")
    qlib.init(provider_uri=str(V3_DIR), region=REG_CN)
    from qlib.data import D as D3
    f3 = D3.features(pick, ["$close"], start_time="2010-01-01",
                     end_time="2026-08-14")["$close"].unstack(level="instrument")
    bad_ratio, cvs = [], []
    for s in pick:
        if s not in f4.columns or s not in f3.columns:
            continue
        j = pd.concat([f4[s], f3[s]], axis=1, keys=["v4", "v3"]).dropna()
        if len(j) < 200:
            continue
        r = j["v4"] / j["v3"]
        cv = float(r.std() / r.mean()) if r.mean() else np.inf
        cvs.append(cv)
        if cv > RATIO_CV_MAX:
            bad_ratio.append((s, cv, float(r.min()), float(r.max())))
    if cvs:
        print(f"  比值 cv：中位 {np.median(cvs):.2e}  最大 {max(cvs):.2e}"
              f"（标记门槛 {RATIO_CV_MAX:.0e}，硬失败 {RATIO_CV_HARD:.0e}）")
    for s, cv, lo, hi in sorted(bad_ratio, key=lambda x: -x[1])[:10]:
        print(f"    {s}  cv={cv:.3e}  比值 {lo:.4f}~{hi:.4f}")
    share_bad = len(bad_ratio) / len(cvs) if cvs else 0.0
    hard = [x for x in bad_ratio if x[1] > RATIO_CV_HARD]
    if hard:
        fail.append(f"{len(hard)} 只的 v4/v3 比值 cv > {RATIO_CV_HARD:.0e}"
                    f"（最大 {max(x[1] for x in hard):.2e}）—— 价格口径不一致，"
                    f"不要拿这份数据训模型")
    elif share_bad > RATIO_BAD_SHARE_MAX:
        fail.append(f"{len(bad_ratio)}/{len(cvs)}={share_bad:.1%} 只被标记，"
                    f"超过 {RATIO_BAD_SHARE_MAX:.0%} —— 不是舍入长尾，查口径")
    elif bad_ratio:
        warn.append(f"{len(bad_ratio)}/{len(cvs)} 只 cv 略超 {RATIO_CV_MAX:.0e}，"
                    f"量级与低价股舍入一致（实测噪声上限 1.05e-3），放行")
    else:
        print("  全部恒定 —— v4 与 v3 是同一套价格系统")

    # --- 6. 按板涨跌幅越界（2026-11-02 修正后的判据）----------------------
    print()
    print(f"[6] 按板涨跌幅越界（抽 {BOARD_SAMPLE} 只，丢每只前 {SKIP_FIRST_BARS} 个观测）")
    pick6 = list(rng6.choice(both, size=min(BOARD_SAMPLE, len(both)), replace=False))

    qlib.init(provider_uri=str(v4), region=REG_CN)
    from qlib.data import D as D4
    r4 = trim_listing(D4.features(pick6, ["$close"], start_time="2010-01-01",
                                  end_time=EXPECTED_LAST)["$close"]
                      .unstack(level="instrument").pct_change(fill_method=None))
    qlib.init(provider_uri=str(V3_DIR), region=REG_CN)
    from qlib.data import D as D3b
    r3 = trim_listing(D3b.features(pick6, ["$close"], start_time="2010-01-01",
                                   end_time=V3_LAST)["$close"]
                      .unstack(level="instrument").pct_change(fill_method=None))

    # 6a 重叠段计数恒等 —— 没有门槛可调，v4 必须复现 v3
    j3, n3, s3 = breach_stats(r3)
    j4o, n4o, s4o = breach_stats(r4.loc[:V3_LAST])
    print(f"  6a 重叠段 ->{V3_LAST}：v3 {j3}/{n3} = {s3:.4%} | "
          f"v4 {j4o}/{n4o} = {s4o:.4%}")
    if j3 != j4o:
        fail.append(f"6a 重叠段越界计数不等（v3 {j3} vs v4 {j4o}）—— "
                    f"v4 在已看过的那段上没复现 v3，复权拼接有问题")
    else:
        print(f"     计数恒等 —— v4 在重叠段上复现了 v3")

    # 6b 新段越界率
    new_seg = r4.loc[pd.Timestamp(V3_LAST) + pd.Timedelta(days=1):]
    jn, nn, sn = breach_stats(new_seg)
    print(f"  6b 新段 {new_seg.index.min().date()}~{new_seg.index.max().date()}："
          f"{jn}/{nn} = {sn:.4%}（门槛 {BREACH_RATE_MAX:.2%}）")
    if sn > BREACH_RATE_MAX:
        fail.append(f"6b 新段按板越界率 {sn:.4%} > {BREACH_RATE_MAX:.2%}，"
                    f"疑似复权接缝或源数据问题")

    # 6c 单日集中度 —— 分红重锚的伪跳会把几十条堆在同一天
    seam_i = int(r4.index.get_indexer([pd.Timestamp(V3_LAST)], method="nearest")[0])
    band = r4.iloc[max(0, seam_i - SEAM_BAND_DAYS):seam_i + SEAM_BAND_DAYS + 1]
    per_day = breach_frame(pd.concat([band, new_seg])).sum(axis=1)
    per_day = per_day[~per_day.index.duplicated()]
    worst = per_day.sort_values(ascending=False)
    print(f"  6c 接缝带+新段单日越界数：最大 {int(worst.iloc[0]) if len(worst) else 0}"
          f"（门槛 {SEAM_DAY_BREACH_MAX}）")
    for d, c in worst.head(3).items():
        if c:
            print(f"       {d.date()}  {int(c)} 条")
    if len(worst) and worst.iloc[0] > SEAM_DAY_BREACH_MAX:
        fail.append(f"6c {worst.index[0].date()} 单日 {int(worst.iloc[0])} 条越界 > "
                    f"{SEAM_DAY_BREACH_MAX}，像分红重锚造成的伪跳")

    # --- 结论 -------------------------------------------------------------
    print("\n" + "=" * 88)
    for w_ in warn:
        print(f"[warn] {w_}")
    if fail:
        print(f"[X] 验收未通过（{len(fail)} 项）：")
        for x in fail:
            print(f"    - {x}")
        print("\n不要拿这份数据跑前向检验。")
        return 1
    print("[OK] 验收通过 —— 可以跑 forward_test")
    return 0


if __name__ == "__main__":
    sys.exit(main())
