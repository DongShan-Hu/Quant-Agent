# -*- coding: utf-8 -*-
"""生成《AI 日内做T策略说明》PDF。"""
from __future__ import annotations

from pathlib import Path

from reportlab.lib import colors
from reportlab.lib.enums import TA_CENTER, TA_LEFT
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle
from reportlab.lib.units import mm
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.platypus import (
    BaseDocTemplate,
    Frame,
    HRFlowable,
    KeepTogether,
    NextPageTemplate,
    PageBreak,
    PageTemplate,
    Paragraph,
    Spacer,
    Table,
    TableStyle,
)

ROOT = Path(__file__).resolve().parent
OUT = ROOT / "AI日内做T策略说明.pdf"

# ---------- 字体 ----------
pdfmetrics.registerFont(TTFont("YaHei", "C:/Windows/Fonts/msyh.ttc", subfontIndex=0))
pdfmetrics.registerFont(TTFont("YaHeiBold", "C:/Windows/Fonts/msyhbd.ttc", subfontIndex=0))

# ---------- 配色 ----------
NAVY = colors.HexColor("#12263A")
TEAL = colors.HexColor("#0F766E")
MUTED = colors.HexColor("#64748B")
BODY = colors.HexColor("#1F2937")
LIGHT = colors.HexColor("#F8FAFC")
SOFT = colors.HexColor("#F1F5F9")
BORDER = colors.HexColor("#CBD5E1")
AMBER = colors.HexColor("#B45309")
RED = colors.HexColor("#B91C1C")
GREEN = colors.HexColor("#15803D")
WHITE = colors.white

# ---------- 样式 ----------
body = ParagraphStyle(
    "body", fontName="YaHei", fontSize=9.6, leading=15.2, textColor=BODY,
    spaceAfter=5, wordWrap="CJK",
)
bullet = ParagraphStyle(
    "bullet", parent=body, leftIndent=14, bulletIndent=3, spaceAfter=3,
    bulletFontName="YaHei",
)
small = ParagraphStyle(
    "small", fontName="YaHei", fontSize=8.2, leading=12, textColor=MUTED, wordWrap="CJK",
)
h1 = ParagraphStyle(
    "h1", fontName="YaHeiBold", fontSize=15.2, leading=21, textColor=NAVY,
    spaceBefore=8, spaceAfter=4, wordWrap="CJK",
)
h2 = ParagraphStyle(
    "h2", fontName="YaHeiBold", fontSize=10.8, leading=16, textColor=TEAL,
    spaceBefore=7, spaceAfter=3, wordWrap="CJK",
)
quote = ParagraphStyle(
    "quote", fontName="YaHeiBold", fontSize=10.2, leading=17, textColor=NAVY,
    wordWrap="CJK",
)
table_cell = ParagraphStyle(
    "cell", fontName="YaHei", fontSize=8.3, leading=12.1, textColor=BODY, wordWrap="CJK",
)
table_cell_bold = ParagraphStyle(
    "cell_bold", fontName="YaHeiBold", fontSize=8.3, leading=12.1, textColor=NAVY,
    wordWrap="CJK",
)
table_head = ParagraphStyle(
    "thead", fontName="YaHeiBold", fontSize=8.5, leading=12, textColor=WHITE, wordWrap="CJK",
)
cover_kicker = ParagraphStyle(
    "kicker", fontName="YaHeiBold", fontSize=9, leading=13, textColor=TEAL,
    spaceAfter=3, wordWrap="CJK",
)
cover_title = ParagraphStyle(
    "cover_title", fontName="YaHeiBold", fontSize=29, leading=38, textColor=NAVY,
    spaceAfter=4, wordWrap="CJK",
)
cover_sub = ParagraphStyle(
    "cover_sub", fontName="YaHei", fontSize=12.5, leading=19, textColor=MUTED,
    wordWrap="CJK",
)


def P(text: str, style=body) -> Paragraph:
    return Paragraph(text, style)


def B(text: str) -> Paragraph:
    return Paragraph(text, bullet, bulletText="•")


def H1(num: str, title: str) -> Paragraph:
    return Paragraph(f"<font color='#0F766E'>{num}</font>　{title}", h1)


def rule(color=BORDER, thickness=0.6, before=0, after=5) -> HRFlowable:
    return HRFlowable(width="100%", thickness=thickness, color=color,
                      spaceBefore=before, spaceAfter=after)


def cell(text: str, bold: bool = False) -> Paragraph:
    return Paragraph(text, table_cell_bold if bold else table_cell)


def head(text: str) -> Paragraph:
    return Paragraph(text, table_head)


def callout(title: str, text: str, bg: str = "#F0FDFA", border=TEAL) -> Table:
    inner = [
        Paragraph(f"<font color='#0F766E'>{title}</font>",
                  ParagraphStyle("cot", fontName="YaHeiBold", fontSize=9.2, leading=13,
                                 textColor=border, wordWrap="CJK")),
        Spacer(1, 1.6 * mm),
        Paragraph(text, ParagraphStyle("cob", fontName="YaHei", fontSize=9.2, leading=14.6,
                                       textColor=BODY, wordWrap="CJK")),
    ]
    t = Table([[inner]], colWidths=[174 * mm])
    t.setStyle(TableStyle([
        ("BACKGROUND", (0, 0), (-1, -1), colors.HexColor(bg)),
        ("BOX", (0, 0), (-1, -1), 0.6, border),
        ("LINEBEFORE", (0, 0), (0, -1), 3, border),
        ("LEFTPADDING", (0, 0), (-1, -1), 9),
        ("RIGHTPADDING", (0, 0), (-1, -1), 9),
        ("TOPPADDING", (0, 0), (-1, -1), 7),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 7),
        ("VALIGN", (0, 0), (-1, -1), "TOP"),
    ]))
    return t


def data_table(rows, widths, first_col_bold=True, zebra=True) -> Table:
    t = Table(rows, colWidths=widths, repeatRows=1)
    style = [
        ("BACKGROUND", (0, 0), (-1, 0), NAVY),
        ("TEXTCOLOR", (0, 0), (-1, 0), WHITE),
        ("GRID", (0, 0), (-1, -1), 0.4, BORDER),
        ("VALIGN", (0, 0), (-1, -1), "TOP"),
        ("LEFTPADDING", (0, 0), (-1, -1), 6),
        ("RIGHTPADDING", (0, 0), (-1, -1), 6),
        ("TOPPADDING", (0, 0), (-1, -1), 5),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 5),
    ]
    if first_col_bold:
        style += [
            ("BACKGROUND", (0, 1), (0, -1), SOFT),
            ("FONTNAME", (0, 1), (0, -1), "YaHeiBold"),
        ]
    if zebra:
        for r in range(1, len(rows)):
            if r % 2 == 0:
                style.append(("BACKGROUND", (1, r), (-1, r), LIGHT))
    t.setStyle(TableStyle(style))
    return t


# ---------- 页面 ----------
def cover_page(canvas, doc):
    canvas.saveState()
    canvas.setFillColor(NAVY)
    canvas.rect(0, 0, 13 * mm, A4[1], fill=1, stroke=0)
    canvas.setFillColor(TEAL)
    canvas.rect(13 * mm, 0, 2.2 * mm, A4[1], fill=1, stroke=0)
    canvas.restoreState()


def body_page(canvas, doc):
    canvas.saveState()
    canvas.setFont("YaHei", 7.6)
    canvas.setFillColor(MUTED)
    canvas.drawString(18 * mm, A4[1] - 12 * mm, "AI 日内做T策略说明")
    canvas.drawRightString(A4[0] - 18 * mm, A4[1] - 12 * mm, "QUANT AGENT · 模式 A")
    canvas.setStrokeColor(BORDER)
    canvas.setLineWidth(0.4)
    canvas.line(18 * mm, A4[1] - 14 * mm, A4[0] - 18 * mm, A4[1] - 14 * mm)
    canvas.setFont("YaHei", 7.6)
    canvas.setFillColor(MUTED)
    canvas.drawString(18 * mm, 10 * mm, "2026-11-13 · 内部研究文档 · 不构成投资建议")
    canvas.drawRightString(A4[0] - 18 * mm, 10 * mm, f"第 {doc.page} 页")
    canvas.setStrokeColor(BORDER)
    canvas.line(18 * mm, 13 * mm, A4[0] - 18 * mm, 13 * mm)
    canvas.restoreState()


doc = BaseDocTemplate(
    str(OUT), pagesize=A4,
    leftMargin=18 * mm, rightMargin=18 * mm, topMargin=18 * mm, bottomMargin=18 * mm,
    title="AI 日内做T策略说明", author="Quant Agent",
    subject="模式 A：实时提醒 + 人工确认 + 影子研究",
)
cover_frame = Frame(18 * mm, 16 * mm, A4[0] - 36 * mm, A4[1] - 32 * mm,
                    leftPadding=0, rightPadding=0, topPadding=0, bottomPadding=0, id="cover")
body_frame = Frame(18 * mm, 18 * mm, A4[0] - 36 * mm, A4[1] - 38 * mm,
                   leftPadding=0, rightPadding=0, topPadding=0, bottomPadding=0, id="body")
doc.addPageTemplates([
    PageTemplate(id="cover", frames=[cover_frame], onPage=cover_page),
    PageTemplate(id="body", frames=[body_frame], onPage=body_page),
])

story = []

# ================= 封面 =================
story.append(Spacer(1, 34 * mm))
story.append(P("QUANT AGENT · 内部研究文档", cover_kicker))
story.append(Spacer(1, 5 * mm))
story.append(P("AI 日内做T策略说明", cover_title))
story.append(Spacer(1, 3 * mm))
story.append(P("模式 A：实时提醒 + 人工确认 + 影子研究", cover_sub))
story.append(Spacer(1, 8 * mm))
story.append(HRFlowable(width="100%", thickness=1.4, color=TEAL, spaceAfter=0))
story.append(Spacer(1, 10 * mm))
story.append(callout(
    "一句话理解这套系统",
    "硬算子负责“什么时候值得看”，AI 负责“这次是不是假动作”，状态机负责“别追、别忘、别把底仓做丢”，"
    "影子通道负责“持续研究 AI 的判断有没有价值”。",
))
story.append(Spacer(1, 9 * mm))
story.append(P(
    "本文解释：数据怎么采、三个硬算子怎么触发、AI 裁判怎么否决、推送后怎么确认、"
    "影子通道为什么只记录不推送，以及 2026-11-13 上午的真实案例。",
    body,
))
story.append(Spacer(1, 28 * mm))
story.append(P("2026-11-13", small))
story.append(P("本系统只做研究辅助和提醒，不自动执行交易。", small))
story.append(NextPageTemplate("body"))
story.append(PageBreak())

# ================= 两条通道 =================
story.append(H1("00", "先分清两条通道"))
story.append(rule(TEAL, 1.0, 0, 6))
story.append(P("这套系统同时运行两条完全独立的 AI 通道。混在一起看，最容易把“影子说有机会”误解成“手机该收到信号”。"))
story.append(Spacer(1, 2 * mm))
story.append(data_table([
    [head(""), head("正式通道"), head("影子通道")],
    [cell("目的", True), cell("决定是否推送提醒，进入人工确认状态机"), cell("持续研究 AI 对盘面的判断，积累数据")],
    [cell("触发", True), cell("三个硬算子之一触发"), cell("每个有效行情版本（约 3 秒一次真实变化）")],
    [cell("AI 输出", True), cell("BUY_T / SELL_T / PASS，0–100 分"), cell("PASS / WATCH / CANDIDATE，证据、反证、确认/失效条件")],
    [cell("是否推送", True), cell("AI 达到 75 分才推送"), cell("永不推送")],
    [cell("是否下单", True), cell("不下单，人工确认"), cell("不下单，只记录")],
    [cell("数据表", True), cell("signals"), cell("live_ai_judgements，shadow_only=1，pushed=0")],
], [24 * mm, 74 * mm, 76 * mm]))
story.append(Spacer(1, 4 * mm))
story.append(callout(
    "记住这个顺序",
    "正式通道：3 秒数据 → 硬算子叫醒 AI → AI 裁判 ≥75 → 推送 → 你手动确认 → 状态机盯止盈止损。"
    "影子通道：3 秒数据 → AI 直接判断 → 只写研究表，不推送、不下单。",
    bg="#FFF7ED", border=AMBER,
))
story.append(Spacer(1, 2 * mm))
story.append(P("正式通道是唯一会出现在你手机上的通道；影子通道是研究工具。下文第 1–5 节讲正式通道，第 6 节讲影子通道。", small))

# ================= 1 =================
story.append(PageBreak())
story.append(H1("01", "模式 A：只提醒，不自动交易"))
story.append(rule(TEAL, 1.0, 0, 6))
story.append(P("这套系统没有券商下单接口，永远不会自动买卖。它只做三件事："))
story.append(B("发现值得看的形态，推送一张卡片到你手机；"))
story.append(B("你在网页上点“已成交”，告诉系统实际成交价和股数；"))
story.append(B("系统按你的成交价算止盈/止损，之后每 3 秒盯价格，到点再提醒你。"))
story.append(Spacer(1, 2 * mm))
story.append(P("底仓股数不变：", h2))
story.append(B("<b>正T = 先买后卖</b>：先买一笔，涨了卖掉同等股数，底仓不变；"))
story.append(B("<b>倒T = 先卖后买</b>：先卖一笔底仓，跌了买回同等股数，底仓不变；"))
story.append(B("14:52 前必须恢复底仓，系统会强提醒。"))
story.append(Spacer(1, 2 * mm))
story.append(P("为什么一定要人工确认：", h2))
story.append(P(
    "A 股是 T+1，模型会看错，网络会延迟，行情会瞬间跳价。系统把“判断”和“下单”分开："
    "AI 只负责提醒，最后按不按、按多少、什么价，由你决定。这样即使模型犯错，也不会直接把错误变成真实成交。"
))
story.append(Spacer(1, 2 * mm))
story.append(callout(
    "系统会拒绝的确认",
    "股数超过底仓、股数不是 100 的整数倍、按你的股数算往返成本已经吃掉止盈、"
    "或者这条信号已经超过 3 分钟确认窗口——这些情况系统都会拒绝，不会让你把一笔不划算或已过期的单子记成成交。",
    bg="#FEF2F2", border=RED,
))
story.append(Spacer(1, 2 * mm))
story.append(P(
    "实操建议：在 data/ai_watch.json 里填好每只票的 base_volume（底仓股数）和 t_volume_limit（单次做T股数）。"
    "不填时成本按 2 万元名义金额估算，确认时也不会校验股数上限。",
    small,
))

# ================= 2 =================
story.append(PageBreak())
story.append(H1("02", "数据每 3 秒：看什么，为什么"))
story.append(rule(TEAL, 1.0, 0, 6))
story.append(P("每只票同时盯四个对象，避免只看自己这一只票，被个股的假动作骗进去。"))
story.append(Spacer(1, 2 * mm))
story.append(data_table([
    [head("对象"), head("作用")],
    [cell("本股", True), cell("价格、五档、量比、内外盘、1 分钟 K 线，判断自己的量价是否健康")],
    [cell("对标龙头", True), cell("判断板块有没有真启动，还是只有你的票在动")],
    [cell("行业 ETF", True), cell("判断板块整体强弱，过滤个股假突破")],
    [cell("沪深300", True), cell("判断大盘有没有系统性风险，避免逆势接飞刀")],
], [30 * mm, 144 * mm]))
story.append(Spacer(1, 3 * mm))
story.append(P("具体看这些指标：", h2))
story.append(B("<b>VWAP 偏离</b>：现价相对当天分时均价线偏了多少；"))
story.append(B("<b>1 分钟 RSI</b>：短线超买/超卖；"))
story.append(B("<b>3 分钟 / 5 分钟涨速</b>：短线动能；"))
story.append(B("<b>3 分钟量比</b>：龙头或本股有没有突然放量；"))
story.append(B("<b>距日内高点回撤</b>：判断脉冲有没有衰竭；"))
story.append(B("<b>5 分钟 MA20、是否刚站上 VWAP/MA20</b>：判断是不是“刚转强”；"))
story.append(B("<b>五档买一~三 / 卖一~三</b>：判断买盘托单和卖压；"))
story.append(B("<b>外盘/内盘</b>：主动买还是主动卖占优。"))
story.append(Spacer(1, 2 * mm))
story.append(P("两个容易误解的点：", h2))
story.append(B("<b>3 秒是行情快照，不是 3 秒一根 K 线。</b>1 分钟 K 线每 15 秒刷新一次，硬算子按最新一根 1 分钟线算。"))
story.append(B("<b>不是每 3 秒都硬造一条 AI 事件。</b>只有价格、锚定物或分钟线真实变化时，才生成新的行情版本；拉取时间变化不会制造假事件。"))
story.append(Spacer(1, 2 * mm))
story.append(callout(
    "数据过期闸门",
    "快照超过 90 秒、分钟线超过 180 秒，系统就不产生新信号。宁可错过，也不拿旧价格做判断。",
    bg="#EFF6FF", border=colors.HexColor("#2563EB"),
))

# ================= 3 =================
story.append(PageBreak())
story.append(H1("03", "三个硬算子：只负责“叫醒 AI”"))
story.append(rule(TEAL, 1.0, 0, 6))
story.append(P(
    "三个硬算子不是买卖指令，它们只回答一个问题：现在值不值得让 AI 认真看一眼？"
    "硬算子触发，AI 才开始审核；硬算子不触发，正式通道就保持安静。"
))
story.append(Spacer(1, 2 * mm))
story.append(data_table([
    [head("算子"), head("方向"), head("触发条件（默认值，VWAP 阈值按票校准）"), head("它在抓什么")],
    [cell("急跌错杀", True), cell("正T<br/>先买后卖"),
     cell("① 在买入时间窗口内，且没到 14:30<br/>"
          "② 本股偏离 VWAP 低于该票阈值，且 1 分钟 RSI 低于 25<br/>"
          "③ 行业 ETF 在分时均线上方、龙头 5 分钟涨速不低于 0、大盘 5 分钟涨速不低于 -0.3%<br/>"
          "④ 本分钟不再创新低（企稳）<br/>"
          "⑤ 买一~三合计不低于卖一~三（有买盘托单）"),
     cell("急跌但没崩，卖盘开始枯竭，买盘接得住。不是接飞刀。")],
    [cell("龙头补涨", True), cell("正T<br/>先买后卖"),
     cell("① 在买入时间窗口内，且没到 14:30<br/>"
          "② 龙头 3 分钟量比至少 3 倍，且 3 分钟急拉至少 2.2%，或龙头涨幅至少 5%<br/>"
          "③ 行业 ETF 5 分钟涨速为正，且在分时均线上方<br/>"
          "④ 本股落后龙头至少 2 个百分点<br/>"
          "⑤ 本股刚向上突破 VWAP 或 5 分钟 MA20"),
     cell("龙头和板块真启动，你的票还滞涨，但刚开始转强。不是买一个一直不动的弱票。")],
    [cell("脉冲衰竭", True), cell("倒T<br/>先卖后买"),
     cell("① 在时间窗口内<br/>"
          "② 本股偏离 VWAP 高于该票阈值<br/>"
          "③ 龙头距日内高点回落至少 1.5%，或行业 ETF 5 分钟涨速为负<br/>"
          "④ 本股仍在高位（距日内高点不超过 0.5%）"),
     cell("你的票已经冲得很高，但龙头/板块开始拐头，你的票还没跌。先卖后买。")],
], [22 * mm, 22 * mm, 88 * mm, 42 * mm]))
story.append(Spacer(1, 3 * mm))
story.append(P("阈值到底怎么来的：", h2))
story.append(P(
    "准确说，并不是所有阈值都按 85% 分位。只有 vwap_bias_buy 和 vwap_bias_sell 这两个 VWAP 偏离阈值，"
    "用每只票最近 30 个交易日、每天至少 200 根分钟线、85% 分位来校准，结果写到 data/ai_watch_calib.json，"
    "启动时覆盖默认值。RSI 低于 25、龙头量比至少 3 倍、补涨差至少 2%、龙头回落至少 1.5% 这些是纪律默认值，"
    "可以在每只票的 historical_thresholds 里单独覆盖。"
))
story.append(B("校准的作用：让阈值适应这只票自己的波动率，而不是全市场统一用 -1.4% / +1.8%。"))
story.append(B("默认值只是兜底；校准后以 data/ai_watch_calib.json 为准。"))
story.append(B("时间窗口：09:35–10:30、13:15–14:20；14:30 后不开新正T；14:52 尾盘恢复底仓。"))

# ================= 4 =================
story.append(PageBreak())
story.append(H1("04", "正式 AI 裁判：只在触发后调用"))
story.append(rule(TEAL, 1.0, 0, 6))
story.append(P("硬算子触发后，系统才把上下文交给 AI。AI 看到的不是一句“帮我看看”，而是一份完整材料："))
story.append(B("当前时间、触发了哪个算子、方向；"))
story.append(B("本股现价、涨跌幅、VWAP 偏离、RSI、3 分钟涨速、距日内高点、5 分钟 MA20、量比；"))
story.append(B("每个触发条件的实际值和要求，逐条标出达标/未达标；"))
story.append(B("这个算子在这只票上的历史回测：触发过几次、先到止盈几次、胜率、平均多久到止盈、平均净收益；样本少于 10 次会写“样本很少”，没出现过就写“没有历史胜率”；"))
story.append(B("沪深300、行业 ETF、龙头的涨跌、涨速、量比、回撤、本股落后龙头多少；"))
story.append(B("买一~三 / 卖一~三、外盘/内盘；"))
story.append(B("最近 24 小时最多 5 条资讯。"))
story.append(Spacer(1, 2 * mm))
story.append(P("AI 输出：", h2))
story.append(P(
    '{"action": "BUY_T / SELL_T / PASS", "confidence": 0 到 100, '
    '"target_profit": 止盈百分比, "stop_loss": 止损百分比, "reason": "30 字以内理由"}',
    ParagraphStyle("code", fontName="YaHei", fontSize=8.2, leading=12.5, textColor=NAVY,
                   backColor=SOFT, borderColor=BORDER, borderWidth=0.4, borderPadding=5,
                   wordWrap="CJK"),
))
story.append(Spacer(1, 2 * mm))
story.append(P("代码随后强制做这些检查：", h2))
story.append(data_table([
    [head("检查"), head("结果")],
    [cell("AI 方向和算子方向不一致", True), cell("PASS")],
    [cell("置信度低于 75", True), cell("PASS")],
    [cell("止盈/止损不在 0.3%–5% 范围内", True), cell("改用默认 +1.1% / -1.5%")],
    [cell("从触发到 AI 返回，价格漂移超过 0.3%", True), cell("信号作废（12.61 的票，0.3% 约 4 分钱）")],
    [cell("行情快照超过 90 秒", True), cell("信号作废")],
    [cell("AI 耗时超过 90 秒", True), cell("信号作废")],
    [cell("已经涨停/跌停", True), cell("不追")],
    [cell("止盈覆盖不了往返成本 + 0.1%", True), cell("不作数")],
    [cell("AI 返回时已经超过 3 分钟确认窗口", True), cell("作废")],
], [72 * mm, 102 * mm]))
story.append(Spacer(1, 2 * mm))
story.append(callout(
    "75 分不是胜率",
    "75 是纪律门槛，是 AI 自己报的把握度，不是统计概率。这个分数会和实际结果逐条对账；"
    "AI 可以否决，但不能在没有硬算子触发时自己创造一个推送信号。网页上的“让 AI 看一眼”是手动询问，只显示，不推送。",
    bg="#F5F3FF", border=colors.HexColor("#7C3AED"),
))
story.append(Spacer(1, 2 * mm))
story.append(P(
    "调用预算：所有股票合计每天最多 20 次正式 AI 审核；同一个算子成功审核后 10 分钟内不重复叫 AI；"
    "AI 报错后 1 分钟内不重复叫，避免一次 429 消耗整个上午。",
    small,
))

# ================= 5 =================
story.append(PageBreak())
story.append(H1("05", "推送和人工确认状态机"))
story.append(rule(TEAL, 1.0, 0, 6))
story.append(P("正式通道只有四种状态："))
story.append(Spacer(1, 2 * mm))
story.append(data_table([
    [head("状态"), head("含义"), head("怎么进入 / 退出")],
    [cell("IDLE", True), cell("空仓，等下一次信号"), cell("硬算子触发 + AI ≥75 → PENDING")],
    [cell("PENDING", True), cell("已推送，等你确认；3 分钟内有效"), cell("你点“已成交” → IN_POSITION；点“放弃”或 3 分钟不动 → IDLE")],
    [cell("IN_POSITION", True), cell("已确认成交，盯止盈/止损/14:52"), cell("到止盈、止损或尾盘 → DONE_TODAY")],
    [cell("DONE_TODAY", True), cell("这只票今天不再做T"), cell("下一个交易日重置")],
], [30 * mm, 70 * mm, 74 * mm]))
story.append(Spacer(1, 3 * mm))
story.append(P("关键细节：", h2))
story.append(B("<b>3 分钟从触发/唤醒 AI 算起，不是从你收到推送算起。</b>AI 慢了，确认窗口会变短；这是故意的，避免拿旧信号追价。"))
story.append(B("进入 IN_POSITION 后，系统按你的实际成交价重新算止盈/止损：正T 止盈 = 成交价 × (1 + tp)，止损 = 成交价 × (1 - sl)；倒T 相反。"))
story.append(B("到止盈、止损或 14:52，系统推送提醒，但仍然是你手动下单，系统不自动卖。"))
story.append(B("每只票每天最多 1 次实做 T；最多 3 次正式推送信号；AI 否决不计入 3 次，但计入每天 20 次 AI 调用上限。"))
story.append(B("推送渠道支持 Server酱、QQ 邮箱等；凭证只保存在本地 data/ai_watch.json，不上传。"))
story.append(Spacer(1, 2 * mm))
story.append(callout(
    "尾盘纪律",
    "14:52 前必须把股数还原成底仓。即使没到止盈、没到止损，也要在尾盘了结；"
    "系统会推送提醒，但不会替你下单。收盘净仓位必须和早上一样。",
    bg="#FFF7ED", border=AMBER,
))

# ================= 6 =================
story.append(PageBreak())
story.append(H1("06", "实时 AI 影子通道：只研究，不推送"))
story.append(rule(TEAL, 1.0, 0, 6))
story.append(P(
    "影子通道和正式通道是两条完全独立的路。正式通道要硬算子触发才叫 AI；"
    "影子通道是每个有效行情版本都叫 AI，不经过硬算子，也不推送。"
))
story.append(Spacer(1, 2 * mm))
story.append(P("影子 AI 输出的是完整研究判断：", h2))
story.append(B("<b>PASS / WATCH / CANDIDATE</b>；"))
story.append(B("方向 <b>BUY_T / SELL_T / NONE</b>；"))
story.append(B("支持证据、反证；"))
story.append(B("确认条件、失效条件、失效是否已触发；"))
story.append(B("置信度、观察周期、预期空间、止损；"))
story.append(B("记忆更新：市场阶段、关键位、当前假设、上次结论。"))
story.append(Spacer(1, 2 * mm))
story.append(P(
    "它带连续记忆：上一轮判断、关键位、假设日志都会带给模型，要求它支持、修正或推翻此前的假设，"
    "而不是迎合上一轮。模型还会被明确提醒：指标是事实，不是买卖公式；要主动寻找反证。"
))
story.append(Spacer(1, 2 * mm))
story.append(P("影子通道的时效规则：", h2))
story.append(B("每只票只让<b>最新完成</b>的那条判断成为 current；更早完成的保留为研究记录，标记 superseded；"))
story.append(B("总耗时超过 25 秒、价格漂移超过 0.3%、行情快照过期，都会标记为不当前；"))
story.append(B("写入独立表 live_ai_judgements，shadow_only=1、pushed=0，<b>永不推送、永不进正式状态机</b>。"))
story.append(Spacer(1, 2 * mm))
story.append(callout(
    "影子里的 CANDIDATE 不是手机信号",
    "影子通道的用途是：验证 AI 的连续判断有没有价值、和正式信号对照、为以后回放/评级积累数据。"
    "它说 CANDIDATE，只代表“这个形态值得研究”，不代表你应该下单。",
    bg="#ECFDF5", border=GREEN,
))
story.append(Spacer(1, 2 * mm))
story.append(P(
    "本文写作时（13:06），正式和影子都走本机 Magpie 的 workbuddy-ai/default-model。影子用 trim 模式："
    "系统提示词和完整 JSON 协议不变，只把行情压到最近 10 根分钟线、4 条假设、3 条资讯、前三档盘口；"
    "采样仍是 3 秒，硬算子和推送不变。",
    small,
))
story.append(Spacer(1, 1.5 * mm))
story.append(P(
    "运行备注：13:17 起 WorkBuddy AI 三个账号显示“余额不足 · 30 分钟后恢复”，混元通道暂时不可用；"
    "截稿后的模型恢复或切换，以驾驶舱实时状态为准。",
    small,
))

# ================= 7 =================
story.append(PageBreak())
story.append(H1("07", "2026-11-13 盘中案例：为什么没有信号"))
story.append(rule(TEAL, 1.0, 0, 6))
story.append(P("这一节用今天的实际数据，说明“没有信号”到底意味着什么。"))
story.append(Spacer(1, 2 * mm))
story.append(data_table([
    [head("时间"), head("对象"), head("发生了什么")],
    [cell("10:00", True), cell("北方稀土"), cell("QQ 邮箱收到“测试卡片”。这是手动测试推送，不是策略信号。")],
    [cell("10:20:01", True), cell("海洋王 002724"),
     cell("正式通道唯一一次硬算子触发：脉冲衰竭，SELL_T（先卖后买），触发价 12.61。"
          "AI 给 62 分，低于 75，按纪律 PASS，理由：“深度低开缩量反抽，无回测胜率，接飞刀风险大。”")],
    [cell("上午", True), cell("三七 / 北方稀土 / 比亚迪"),
     cell("没有触发硬算子，所以没有进入正式 AI 审核，也没有推送。")],
    [cell("上午", True), cell("影子通道"),
     cell("41 条 CANDIDATE 记录（比亚迪 12、海洋王 17、北方稀土 10、三七 2；同一波行情会重复记录多条），"
          "但影子按设计不推送。另有 2110 条 429（WorkBuddy 额度用尽）和少量 402（DeepSeek 余额不足），"
          "所以影子数据不完整。")],
    [cell("13:00–13:06", True), cell("下午开盘"),
     cell("四只票各约 100 条判断，0 错误；队列从 17 回落到 12；最近一次判断约 13 秒。")],
    [cell("13:07", True), cell("海洋王 002724"),
     cell("价格从 12.61 到 12.84。如果当时做 SELL_T，要先卖后买，买回价更高；这次 AI 否决反而避开了亏损。")],
], [24 * mm, 38 * mm, 112 * mm]))
story.append(Spacer(1, 2 * mm))
story.append(P(
    "运行备注（13:22）：WorkBuddy AI 三个账号显示“余额不足 · 30 分钟后恢复”，13:11–13:21 影子通道新增约 642 条 429；"
    "正式通道期间没有新的硬算子触发。模型恢复或切换后，影子会继续按每 3 秒的有效版本判断。",
    small,
))
story.append(Spacer(1, 3 * mm))
story.append(callout(
    "结论",
    "没有推送，不等于系统没工作。上午正式通道只触发了一次，AI 按纪律否决；其他三只连硬算子都没触发。"
    "影子通道看到了不少 CANDIDATE，但它只研究、不推送。这套系统的目标不是每天给你一个信号，"
    "而是只在“硬算子 + AI 都认为值得”的时候才打扰你。",
    bg="#EFF6FF", border=colors.HexColor("#2563EB"),
))

# ================= 8 =================
story.append(PageBreak())
story.append(H1("08", "参数速查与风险提示"))
story.append(rule(TEAL, 1.0, 0, 6))
story.append(P("以下是当前默认/本地配置，实际以 data/ai_watch.json 和 data/ai_watch_calib.json 为准。"))
story.append(Spacer(1, 2 * mm))
story.append(data_table([
    [head("参数"), head("当前值"), head("说明")],
    [cell("行情轮询", True), cell("3 秒"), cell("腾讯行情快照 + 五档")],
    [cell("分钟线刷新", True), cell("15 秒"), cell("1 分钟 K 线，硬算子按最新一根算")],
    [cell("买入时间窗口", True), cell("09:35–10:30 / 13:15–14:20"), cell("窗口外不开新正T")],
    [cell("停止开新正T", True), cell("14:30"), cell("之后只管理已有仓位")],
    [cell("尾盘恢复底仓", True), cell("14:52"), cell("没到止盈/止损也要了结")],
    [cell("PENDING 确认窗口", True), cell("3 分钟"), cell("从触发/唤醒 AI 算起")],
    [cell("止盈 / 止损", True), cell("+1.1% / -1.5%"), cell("AI 可在 0.3%–5% 内调整")],
    [cell("每票每天", True), cell("最多 1 次 T / 3 次信号"), cell("AI 否决不计入 3 次")],
    [cell("AI 分数门槛", True), cell("75"), cell("低于 75 一律 PASS")],
    [cell("正式 AI 超时", True), cell("90 秒"), cell("超过作废")],
    [cell("影子时效", True), cell("25 秒"), cell("超过标记不当前")],
    [cell("价格漂移上限", True), cell("0.3%"), cell("从触发价算")],
    [cell("快照 / 分钟线过期", True), cell("90 / 180 秒"), cell("过期不产生新信号")],
    [cell("往返成本", True), cell("约 0.30%"), cell("止盈必须覆盖成本 + 0.1%")],
    [cell("默认 VWAP 阈值", True), cell("-1.4% / +1.8%"), cell("按每票 85% 分位校准后覆盖")],
    [cell("其他默认阈值", True), cell("RSI 25 / 龙头量比 3 / 补涨差 2% / 龙头回落 1.5%"), cell("可在每票 historical_thresholds 覆盖")],
    [cell("正式 AI 调用上限", True), cell("20 次/天"), cell("所有股票合计")],
    [cell("影子并发", True), cell("24"), cell("队列深度在驾驶舱可见")],
], [40 * mm, 52 * mm, 82 * mm]))
story.append(Spacer(1, 3 * mm))
story.append(P("风险提示：", h2))
story.append(B("本系统只做研究辅助和提醒，不构成投资建议，不承诺收益。"))
story.append(B("历史回测和统计胜率不代表未来表现；AI 会犯错，硬算子也会漏掉行情。"))
story.append(B("所有交易由你手动完成，成交价、滑点、流动性和执行风险由你承担。"))
story.append(B("系统不自动下单；不要把它当成“稳赚”或“每天必有一个信号”的工具。"))
story.append(Spacer(1, 4 * mm))
story.append(callout(
    "一句话总结",
    "硬算子负责“什么时候值得看”，AI 负责“这次是不是假动作”，状态机负责“别追、别忘、别把底仓做丢”，"
    "影子通道负责“持续研究 AI 的判断有没有价值”。没有信号，很多时候就是这套策略在工作。",
    bg="#F0FDFA", border=TEAL,
))

doc.build(story)
print(f"PDF written: {OUT}")
