# -*- coding: utf-8 -*-
"""生成“实时 AI 做T 驾驶舱 · 全部判断逻辑”总图。"""
from __future__ import annotations

import os
from pathlib import Path

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
from matplotlib import font_manager
from matplotlib.patches import FancyBboxPatch, Rectangle

ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / "docs" / "current_logic.png"

# ---------- 中文字体 ----------
def pick_font() -> str:
    candidates = [
        (r"C:/Windows/Fonts/msyh.ttc", "Microsoft YaHei"),
        (r"C:/Windows/Fonts/simhei.ttf", "SimHei"),
        (r"C:/Windows/Fonts/msyh.ttf", "Microsoft YaHei"),
    ]
    for path, family in candidates:
        if not os.path.exists(path):
            continue
        try:
            font_manager.fontManager.addfont(path)
        except Exception:
            continue
        try:
            font_manager.findfont(family, fallback_to_default=False)
            return family
        except Exception:
            continue
    return "DejaVu Sans"

FONT = pick_font()
plt.rcParams["font.family"] = FONT
plt.rcParams["axes.unicode_minus"] = False

W = 100.0
H = 200.0
fig, ax = plt.subplots(figsize=(20, 40), dpi=140)
fig.patch.set_facecolor("#f8fafc")
ax.set_facecolor("#f8fafc")
ax.set_xlim(0, W)
ax.set_ylim(0, H)
ax.axis("off")

# ---------- 配色 ----------
INK = "#0f172a"
MUTED = "#475569"
LINE = "#94a3b8"
BLUE = "#1d4ed8"
BLUE_DARK = "#1e3a8a"
BLUE_BG = "#eff6ff"
BLUE_LINE = "#3b82f6"
AMBER = "#b45309"
AMBER_BG = "#fffbeb"
AMBER_LINE = "#f59e0b"
GREEN = "#047857"
GREEN_BG = "#ecfdf5"
GREEN_LINE = "#10b981"
SLATE_BG = "#f1f5f9"
RED = "#b91c1c"
RED_BG = "#fef2f2"
RED_LINE = "#ef4444"


def box(x0, x1, y_top, title, lines, *, fc="#ffffff", ec=LINE,
        title_fc=INK, body_fc=MUTED, title_fs=13.0, fs=10.5,
        title_bold=True, lw=1.6, pad=1.15, align="left", z=3):
    """画一个圆角框，返回底部 y。"""
    n = len(lines)
    title_h = title_fs / 11.0 * 1.30 + 0.45
    line_h = fs / 11.0 * 1.22
    h = title_h + n * line_h + pad + 0.55
    y_bot = y_top - h
    patch = FancyBboxPatch(
        (x0, y_bot), x1 - x0, h,
        boxstyle="round,pad=0.30,rounding_size=1.0",
        fc=fc, ec=ec, lw=lw, zorder=z,
    )
    ax.add_patch(patch)
    tx = x0 + 1.35 if align == "left" else (x0 + x1) / 2
    ha = "left" if align == "left" else "center"
    ax.text(tx, y_top - 0.60, title, ha=ha, va="top",
            fontsize=title_fs, fontweight="bold" if title_bold else "normal",
            color=title_fc, zorder=z + 1)
    if lines:
        ax.text(tx, y_top - title_h - 0.35, "\n".join(lines),
                ha=ha, va="top", fontsize=fs, color=body_fc,
                linespacing=1.30, zorder=z + 1)
    return y_bot


def lane(x0, x1, y_top, y_bot, fc):
    ax.add_patch(Rectangle((x0, y_bot), x1 - x0, y_top - y_bot,
                           fc=fc, ec="none", zorder=0))


def arrow(x0, y0, x1, y1, color="#475569", lw=2.2, ms=18):
    ax.annotate("", xy=(x1, y1), xytext=(x0, y0),
                arrowprops=dict(arrowstyle="-|>", color=color, lw=lw,
                                mutation_scale=ms, shrinkA=2, shrinkB=2),
                zorder=5)


def label(x, y, text, *, fs=9.5, color=MUTED, ha="center", va="center",
          bg="#f8fafc", bold=False):
    ax.text(x, y, text, ha=ha, va=va, fontsize=fs, color=color,
            fontweight="bold" if bold else "normal", zorder=6,
            bbox=dict(boxstyle="round,pad=0.25", fc=bg, ec="none", alpha=0.96))


# ---------- 标题 ----------
ax.text(3, 197.0, "实时 AI 做T 驾驶舱 · 全部判断逻辑", ha="left", va="top",
        fontsize=26, fontweight="bold", color=INK)
ax.text(3, 192.7, "模式 A：只提醒，人工确认下单，不自动交易；底仓不变 · 2026-11-13",
        ha="left", va="top", fontsize=12.5, color=MUTED)
ax.text(97, 197.0, "正式通道 = 规则优先\n影子通道 = AI 主判", ha="right", va="top",
        fontsize=11.5, color=MUTED, linespacing=1.45)

# ---------- 数据层 ----------
data_bottom = box(
    2, 98, 190.0,
    "① 数据与行情层：所有判断的共同输入",
    [
        "行情源：腾讯实时行情，约 3 秒轮询（量比 / 换手 / 五档 / 内外盘 / VWAP）；分钟线用新浪，约 15 秒刷新；主域名异常自动回退备用域名",
        "每只底仓股同时监控 4 个标的：本股、对标龙头、行业 ETF、沪深 300；个股动作必须放到『外部环境』里验证，不只看自己",
        "分钟指标：close / vwap / dev 偏离 / chg / rsi / speed3·speed5 / vol_ratio3 / pullback 距日高 / day_high / ma20_5m / cross_up_vwap·ma / stabilized 企稳 / 五档 / 内外盘",
        "任何一次真实变化 → 生成一个 market_version：正式通道逐分钟计算硬算子；影子通道每个版本都入队交给 AI",
    ],
    fc=BLUE_BG, ec=BLUE_LINE, title_fc=BLUE_DARK, title_fs=14.5, fs=10.6,
)

# AI 后端
ai_bottom = box(
    2, 98, data_bottom - 2.0,
    "AI 后端（两条通道共用）",
    ["本机 Magpie 网关 http://127.0.0.1:3425/v1 → 当前 codex/gpt-6-luna（正式 + 影子都走它）；混元额度恢复后可切回 workbuddy-ai/default-model；不使用本地 Ollama"],
    fc="#ffffff", ec=LINE, title_fc=INK, title_fs=11.5, fs=10.2, pad=0.9,
)

# 两条通道的起点（背景等两条通道内容画完后再铺，避免底部留白）
lane_top = ai_bottom - 2.2

# 分叉箭头
arrow(30, ai_bottom, 24, lane_top + 3.7)
arrow(70, ai_bottom, 76, lane_top + 3.7)
label(31.5, (ai_bottom + lane_top) / 2 + 0.6, "逐分钟计算算子", fs=9.2)
label(69.5, (ai_bottom + lane_top) / 2 + 0.6, "每个版本都入队", fs=9.2)

# ============================================================
# 正式通道
# ============================================================
LX0, LX1 = 3.2, 48.3
fx = (LX0 + LX1) / 2
y = lane_top - 0.8

y = box(
    LX0, LX1, y,
    "② 正式通道｜规则优先 · 会推送 · 可进入人工下单流程",
    ["硬算子决定『允不允许有信号』；AI 只做复核，不能绕过硬算子"],
    fc=BLUE, ec=BLUE_DARK, title_fc="#ffffff", body_fc="#dbeafe",
    title_fs=13.0, fs=9.8, pad=0.85,
)
y -= 1.0

# 全局纪律
y = box(
    LX0, LX1, y,
    "全局纪律（对所有正式信号生效）",
    [
        "时间窗口：09:35–10:30、13:15–14:20 才开新信号；14:30 后不开新正T；14:52 强制平仓",
        "每票每天最多 1 次 T；批准推送最多 3 次/天；正式 AI 最多 20 次/天",
        "目标默认 +1.1%，止损 -1.5%，往返成本约 0.30%；目标必须覆盖成本 + 0.1%",
    ],
    fc="#ffffff", ec=BLUE_LINE, title_fc=BLUE_DARK, title_fs=12.5, fs=10.0,
)
y -= 0.8
arrow(fx, y + 0.8, fx, y - 0.1)
y -= 1.0

# 三个硬算子容器
top = y
inner_title_fs = 11.2
inner_fs = 9.8
inner_lines = [
    (
        "急跌错杀 → 正T（BUY_T）",
        [
            "① dev ≤ 校准买入阈值（见参数速查）且 1 分钟 RSI < 25",
            "② 行业 ETF 收盘 ≥ ETF 的 VWAP；龙头 5 分钟涨速 ≥ 0；大盘 5 分钟涨速 ≥ -0.3%",
            "③ 企稳：本分钟不再创新低；实盘五档 买1~3 ≥ 卖1~3（缺失按不满足）",
        ],
    ),
    (
        "龙头补涨 → 正T（BUY_T）",
        [
            "① 龙头 3 分钟量比 ≥ 3.0，且（3 分钟涨速 ≥ 2.2% 或 涨幅 ≥ 5%）",
            "② 行业 ETF 5 分钟涨速 > 0 且 ETF 收盘 ≥ ETF 的 VWAP",
            "③ 本股落后龙头 ≥ 2.0%，且刚向上突破 VWAP 或 5 分钟 MA20",
        ],
    ),
    (
        "脉冲衰竭 → 倒T（SELL_T）",
        [
            "① dev ≥ 校准卖出阈值（见参数速查）",
            "② 龙头距日内高点回落 ≥ 1.5% 或 行业 ETF 5 分钟涨速 < 0（二选一，不是两个都要）",
            "③ 本股仍在日内高点 0.5% 以内（pullback ≥ -0.5%）；已经回落的不算",
        ],
    ),
]

# 先估算容器高度，再画
def inner_height(lines):
    return inner_title_fs / 11.0 * 1.30 + 0.25 + len(lines) * (inner_fs / 11.0 * 1.22) + 0.55

inner_hs = [inner_height(lines) for _, lines in inner_lines]
gap = 0.75
container_title_h = 13.0 / 11.0 * 1.30 + 0.45
container_h = container_title_h + sum(inner_hs) + gap * (len(inner_hs) - 1) + 1.4
container_bottom = top - container_h
container = FancyBboxPatch(
    (LX0, container_bottom), LX1 - LX0, container_h,
    boxstyle="round,pad=0.30,rounding_size=1.0",
    fc="#ffffff", ec=BLUE_LINE, lw=1.6, zorder=3,
)
ax.add_patch(container)
ax.text(LX0 + 1.35, top - 0.60,
        "三个硬算子：每个算子内部所有条件同时满足才触发；任一算子触发 → 唤醒正式 AI",
        ha="left", va="top", fontsize=13.0, fontweight="bold",
        color=BLUE_DARK, zorder=4)

iy = top - container_title_h - 0.55
for (title, lines), ih in zip(inner_lines, inner_hs):
    ix0, ix1 = LX0 + 1.2, LX1 - 1.2
    p = FancyBboxPatch(
        (ix0, iy - ih), ix1 - ix0, ih,
        boxstyle="round,pad=0.22,rounding_size=0.7",
        fc="#f8fbff", ec="#bfdbfe", lw=1.1, zorder=4,
    )
    ax.add_patch(p)
    ax.text(ix0 + 1.0, iy - 0.35, title, ha="left", va="top",
            fontsize=inner_title_fs, fontweight="bold", color=BLUE, zorder=5)
    ax.text(ix0 + 1.0, iy - inner_title_fs / 11.0 * 1.30 - 0.45,
            "\n".join(lines), ha="left", va="top", fontsize=inner_fs,
            color=MUTED, linespacing=1.28, zorder=5)
    iy -= ih + gap

y = container_bottom - 1.0
arrow(fx, y + 1.0, fx, y - 0.1)
label(fx + 8.9, y + 0.45, "任一算子触发", fs=9.0, ha="left")
y -= 1.0

# 正式 AI 复核
y = box(
    LX0, LX1, y,
    "正式 AI 风控复核（算子触发后才唤醒；最多 20 次/天）",
    [
        "方向必须与算子一致：正T → BUY_T；倒T → SELL_T；其他方向直接无效",
        "置信度 < 75 → 强制 PASS；目标/止损限制在 0.3%–5%；目标须覆盖 0.30% 成本 + 0.1%",
        "价格漂移 > 0.3% 无效；行情过期 > 90 秒无效；AI 延迟 > 90 秒无效",
        "涨跌停不追；3 分钟 PENDING 窗口过后才返回的 AI 结果无效",
        "AI 可以 PASS，也可以批准；批准后才进入推送与人工状态机",
    ],
    fc=AMBER_BG, ec=AMBER_LINE, title_fc=AMBER, title_fs=12.5, fs=9.9,
)
y -= 0.8

# 分叉：批准 / 不批准
# 左：批准；右：不批准
state_top = y
state_y = box(
    LX0, LX0 + 29.0, state_top,
    "批准 → 推送 → 人工状态机",
    [
        "推送：Server酱 / QQ邮箱 / 飞书 / 企业微信",
        "人工确认 3 分钟：确认 → IN_POSITION；超时/拒绝 → 取消",
        "持仓：目标止盈 / 止损 / 14:52 强制平 → DONE_TODAY",
        "状态机：IDLE → PENDING → IN_POSITION → DONE_TODAY",
    ],
    fc=GREEN_BG, ec=GREEN_LINE, title_fc=GREEN, title_fs=11.8, fs=9.6,
)
no_y = box(
    LX0 + 30.2, LX1, state_top,
    "不触发 / 不批准 / 超时",
    [
        "不推送、不下单、不进状态机",
        "今天的北方稀土就在这条路上：",
        "影子看到了，正式没触发",
    ],
    fc=SLATE_BG, ec="#94a3b8", title_fc="#475569", title_fs=11.2, fs=9.4,
)
# 从 AI 复核底部分叉
arrow(LX0 + 14.0, state_top + 0.8, LX0 + 14.0, state_top - 0.1)
arrow(LX0 + 35.0, state_top + 0.8, LX0 + 35.0, state_top - 0.1)
label(LX0 + 14.0, state_top + 0.55, "批准", fs=9.0, color=GREEN, bold=True)
label(LX0 + 35.0, state_top + 0.55, "PASS / 超时", fs=9.0, color="#64748b", bold=True)
y = min(state_y, no_y) - 0.8

# ============================================================
# 影子通道
# ============================================================
RX0, RX1 = 51.7, 96.8
rx = (RX0 + RX1) / 2
sy = lane_top - 0.8

sy = box(
    RX0, RX1, sy,
    "③ 影子通道｜AI 主判 · 只研究 · 永不推送",
    ["AI 自由判断『怎么看』；shadow_only=1、pushed=0，不进入状态机"],
    fc=AMBER, ec="#92400e", title_fc="#ffffff", body_fc="#fef3c7",
    title_fs=13.0, fs=9.8, pad=0.85,
)
sy -= 0.8
arrow(rx, sy + 0.8, rx, sy - 0.1)
sy -= 1.0

sy = box(
    RX0, RX1, sy,
    "输入：每个有效 market_version（约 3 秒）",
    [
        "不经过三个硬算子：每个版本都入队，由 AI 直接判断",
        "trim 模式：最近 10 根分钟线 + 四个标的的假设 + 前三档盘口；采样仍 3 秒，不降频",
        "连续记忆：启动时恢复当天已完成的记忆；不恢复停机前的『当前候选』",
    ],
    fc="#ffffff", ec=AMBER_LINE, title_fc=AMBER, title_fs=12.2, fs=9.9,
)
sy -= 0.8
arrow(rx, sy + 0.8, rx, sy - 0.1)
sy -= 1.0

sy = box(
    RX0, RX1, sy,
    "AI 主判输出（完整 JSON）",
    [
        "regime（市场状态）/ action（PASS·WATCH·CANDIDATE）/ direction（BUY_T·SELL_T·NONE）",
        "confidence / horizon / expected_space / stop",
        "evidence / counter_evidence：支持证据与反证",
        "confirmation / invalidation / invalidation_triggered：确认条件与失效条件",
        "memory_update：给下一轮的记忆更新",
    ],
    fc=AMBER_BG, ec=AMBER_LINE, title_fc=AMBER, title_fs=12.2, fs=9.8,
)
sy -= 0.8
arrow(rx, sy + 0.8, rx, sy - 0.1)
sy -= 1.0

sy = box(
    RX0, RX1, sy,
    "时效门槛与落库",
    [
        "延迟 ≤ 25 秒且价格漂移 ≤ 0.3% 才算『当前判断』；超限只保留为研究记录",
        "每只票最新完成的判断 = current；旧判断 = superseded；不能拿旧判断冒充当前",
        "写入独立表 live_ai_judgements（shadow_only=1、pushed=0），不写正式 signals",
        "驾驶舱展示；收盘 shadow-report 小结；replay grade 做 5/15/30 分钟路径评价",
    ],
    fc="#ffffff", ec=AMBER_LINE, title_fc=AMBER, title_fs=12.2, fs=9.7,
)
sy -= 0.8
arrow(rx, sy + 0.8, rx, sy - 0.1)
sy -= 1.0

sy = box(
    RX0, RX1, sy,
    "边界（刻意设计）",
    [
        "不经过三个硬算子；没有每日调用次数上限；不进入推送和状态机",
        "永不推送、永不下单；只积累样本和证据链，供研究和对照",
        "注意：AI 主判不是『无规则』——输出协议、时效、记忆都是规则；",
        "区别是形态判断由 AI 做，不由 VWAP/RSI 固定因子先筛",
    ],
    fc=SLATE_BG, ec="#94a3b8", title_fc="#334155", title_fs=11.8, fs=9.5,
)

# ============================================================
# 底部：区别 / 参数 / 今天
# ============================================================
lane_bottom = min(y, sy) - 1.5
lane(2, 49.5, lane_top, lane_bottom, "#f8fbff")
lane(50.5, 98, lane_top, lane_bottom, "#fffdf5")
by = lane_bottom - 1.5
by = box(
    2, 98, by,
    "④ 关键区别（一句话）",
    [],
    fc="#ffffff", ec=LINE, title_fc=INK, title_fs=13.0, fs=9.5, pad=0.7,
)
by -= 0.4

# 两个对比框并排
diff_h = 5.2
lx0, lx1 = 3.0, 49.0
rx0, rx1 = 51.0, 97.0
for x0, x1, title, lines, fc, ec, tc in [
    (lx0, lx1, "正式通道", ["规则决定『能不能有信号』", "→ AI 只复核 → 会推送 → 人工确认 → 状态机"], BLUE_BG, BLUE_LINE, BLUE_DARK),
    (rx0, rx1, "影子通道", ["AI 决定『怎么看』，但没有推送权", "→ 只记录 → 不进状态机"], AMBER_BG, AMBER_LINE, AMBER),
]:
    p = FancyBboxPatch((x0, by - diff_h), x1 - x0, diff_h,
                       boxstyle="round,pad=0.28,rounding_size=0.9",
                       fc=fc, ec=ec, lw=1.5, zorder=3)
    ax.add_patch(p)
    ax.text(x0 + 1.2, by - 0.55, title, ha="left", va="top",
            fontsize=12.5, fontweight="bold", color=tc, zorder=4)
    ax.text(x0 + 1.2, by - 2.35, "\n".join(lines), ha="left", va="top",
            fontsize=10.0, color=MUTED, linespacing=1.35, zorder=4)
by -= diff_h + 0.8

# 参数速查
by = box(
    2, 98, by,
    "⑤ 参数速查（当前校准：11 个完整交易日，样本内；不是 30+60 天外样本）",
    [
        "VWAP 买卖阈值：002555 -1.18% / +1.02%；600111 -0.60% / +0.60%；002594 -0.60% / +0.60%；002724 -0.62% / +1.95%；其余每票校准，最低 ±0.6%",
        "纪律默认：RSI < 25；龙头 3 分钟量比 ≥ 3；龙头 3 分钟涨速 ≥ 2.2% 或涨幅 ≥ 5%；本股落后龙头 ≥ 2%；龙头回落 ≥ 1.5%；目标 +1.1%、止损 -1.5%、成本 0.30%",
    ],
    fc="#ffffff", ec=LINE, title_fc=INK, title_fs=12.0, fs=9.7, pad=0.9,
)
by -= 0.8

# 今天的实际结果
by = box(
    2, 98, by,
    "⑥ 今天的实际结果（为什么北方稀土没提醒）",
    [
        "正式：规则唤醒 AI 共 1 次（海洋王 10:20 脉冲衰竭 SELL_T，AI 62 分 → PASS）；批准 0 次，推送 0 次；北方稀土正式 0 触发",
        "影子：13,454 次返回 / 7,740 仍有效 / 5,714 过期；CANDIDATE 483 次 / 有效 355；错误 3,077（几乎全是额度/服务错误；13:33 切 Codex 后 5,296 次仅 3 次错误）；约 1.19 亿 token",
        "北方稀土：09:32–10:10 影子 10 次 CANDIDATE（36.45→36.73；09:32 目标 36.62–36.70 基本兑现），但正式硬算子条件未满足 → 正式 0 触发 → 手机不响",
    ],
    fc=RED_BG, ec=RED_LINE, title_fc=RED, title_fs=12.5, fs=9.7, pad=0.9,
)
by -= 1.0

ax.text(3, by, "模式 A：只提醒，人工确认下单，不自动交易；底仓不变。历史回测不代表未来，AI 判断也可能错。",
        ha="left", va="top", fontsize=9.5, color="#64748b")

# 自动裁剪底部：保持 1 个坐标单位 = 0.20 英寸，避免纵向被拉伸、字相对变小
ymin = max(0.0, min(y, sy, by) - 3.0)
ax.set_ylim(ymin, H)
fig.set_size_inches(20, (H - ymin) * 0.20)
fig.subplots_adjust(left=0, right=1, top=1, bottom=0)

fig.savefig(OUT, dpi=140, bbox_inches="tight", facecolor=fig.get_facecolor())
print(f"font={FONT}")
print(f"saved={OUT}")
print(f"size={OUT.stat().st_size} bytes")
