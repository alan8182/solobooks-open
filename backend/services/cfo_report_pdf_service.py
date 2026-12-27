# Copyright (c) 2026 芥子星辰（杭州）智能科技有限公司
# Licensed under the SoloBooks License v2.0.

"""独立「月度 CFO 经营简报 PDF」渲染服务（A4 竖版，ReportLab + 中文字体）。

第一页为老板一页纸（与前端弹窗共享 cfo_boss_view_service 派生视图），
后续页为深度诊断附录（权威快照表 + 四维分析 + 完整行动清单）。
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from io import BytesIO
from typing import Any
from xml.sax.saxutils import escape

from reportlab.lib import colors
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle
from reportlab.lib.units import mm
from reportlab.platypus import PageBreak, Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle

from services.cfo_boss_view_service import build_cfo_boss_view
from services.ledger_book_pdf_service import resolve_fonts

# SoloBooks 品牌与语义色板
_PRIMARY = colors.HexColor("#1747B0")
_INK = colors.HexColor("#182230")
_MUTED = colors.HexColor("#586474")
_BORDER = colors.HexColor("#DDE3EA")
_SURFACE = colors.HexColor("#F6F7F9")
_SOFT = colors.HexColor("#F1F4F8")
_TRACK = colors.HexColor("#EDF0F4")
_TONE_HEX = {
    "good": ("#0F7354", "#EAF7F1"),
    "warn": ("#A05C10", "#FFF5E8"),
    "danger": ("#BD3D3D", "#FBEEEE"),
    "neutral": ("#586474", "#F1F4F8"),
}
_BAR_HEX = {
    "good": "#0F7354",
    "warn": "#A05C10",
    "danger": "#BD3D3D",
    "neutral": "#636E7C",
}
_SPEND_HEX = ("#1747B0", "#4C73CF", "#8FA8DF")
_RATING_TONE = {"healthy": "good", "attention": "warn", "warning": "danger"}


def _esc(val: Any) -> str:
    return escape(str(val or "")).replace("\n", "<br/>")


def _fmt_money(val: Any) -> str:
    try:
        num = float(val)
        if num < 0:
            return f"-¥{abs(num):,.2f}"
        return f"¥{num:,.2f}"
    except (TypeError, ValueError):
        return "¥0.00"


def _fmt_local_time(raw: Any) -> str:
    text = str(raw or "").strip()
    if not text:
        return ""
    try:
        dt = datetime.fromisoformat(text.replace("Z", "+00:00"))
        if dt.tzinfo is not None:
            dt = dt.astimezone(timezone(timedelta(hours=8)))
        return dt.strftime("%Y-%m-%d %H:%M")
    except ValueError:
        return text[:16].replace("T", " ")


def _tone_colors(tone: Any) -> tuple[str, colors.Color, colors.Color]:
    fg_hex, bg_hex = _TONE_HEX.get(str(tone or "neutral"), _TONE_HEX["neutral"])
    return fg_hex, colors.HexColor(fg_hex), colors.HexColor(bg_hex)


def _progress_bar(
    pct: Any,
    tone: Any = "neutral",
    *,
    width: float = 178 * mm,
    height: float = 2.2 * mm,
    color_hex: str | None = None,
) -> Table:
    try:
        value = int(round(float(pct)))
    except (TypeError, ValueError):
        value = 0
    value = max(0, min(100, value))
    bar_hex = color_hex or _BAR_HEX.get(str(tone or "neutral"), _BAR_HEX["neutral"])
    bar_color = colors.HexColor(bar_hex)
    pad = [
        ("LEFTPADDING", (0, 0), (-1, -1), 0),
        ("RIGHTPADDING", (0, 0), (-1, -1), 0),
        ("TOPPADDING", (0, 0), (-1, -1), 0),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 0),
    ]
    if value <= 0:
        tbl = Table([[""]], colWidths=[width], rowHeights=[height])
        tbl.setStyle(TableStyle([("BACKGROUND", (0, 0), (-1, -1), _TRACK)] + pad))
        return tbl
    if value >= 100:
        tbl = Table([[""]], colWidths=[width], rowHeights=[height])
        tbl.setStyle(TableStyle([("BACKGROUND", (0, 0), (-1, -1), bar_color)] + pad))
        return tbl
    left = width * value / 100.0
    tbl = Table([["", ""]], colWidths=[left, width - left], rowHeights=[height])
    tbl.setStyle(TableStyle([
        ("BACKGROUND", (0, 0), (0, 0), bar_color),
        ("BACKGROUND", (1, 0), (1, 0), _TRACK),
    ] + pad))
    return tbl


def _stack_box(
    flowables: list[Any],
    width: float,
    *,
    bg: colors.Color = _SURFACE,
    border: colors.Color = _BORDER,
    pad: float = 5,
) -> Table:
    rows = [[flowable] for flowable in flowables] or [[Paragraph("", ParagraphStyle("empty"))]]
    tbl = Table(rows, colWidths=[width])
    commands: list[tuple[Any, ...]] = [
        ("BACKGROUND", (0, 0), (-1, -1), bg),
        ("BOX", (0, 0), (-1, -1), 0.5, border),
        ("VALIGN", (0, 0), (-1, -1), "TOP"),
        ("LEFTPADDING", (0, 0), (-1, -1), pad),
        ("RIGHTPADDING", (0, 0), (-1, -1), pad),
        ("TOPPADDING", (0, 0), (-1, -1), 1.5),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 1.5),
        ("TOPPADDING", (0, 0), (-1, 0), pad),
        ("BOTTOMPADDING", (0, -1), (-1, -1), pad),
    ]
    tbl.setStyle(TableStyle(commands))
    return tbl


def render_cfo_report_pdf(report: dict[str, Any], *, company_name: str = "", month: str = "") -> bytes:
    """将结构化 CFO 诊断报告渲染为可打印/转发的 A4 PDF 字节流。"""
    reg_font, bold_font = resolve_fonts()
    period_label = month or str(report.get("month") or "")
    facts = report.get("facts") or {}
    company_display = company_name or str(facts.get("companyName") or "本企业")
    boss = report.get("bossView") if isinstance(report.get("bossView"), dict) else None
    if boss is None:
        boss = build_cfo_boss_view(report, facts)

    buf = BytesIO()
    doc = SimpleDocTemplate(
        buf,
        pagesize=A4,
        leftMargin=16 * mm,
        rightMargin=16 * mm,
        topMargin=14 * mm,
        bottomMargin=14 * mm,
        title=f"月度经营简报 {period_label}",
        author="SoloBooks 梭罗记账",
    )

    s_title = ParagraphStyle("title", fontName=bold_font, fontSize=16, leading=21, textColor=_PRIMARY)
    s_sub = ParagraphStyle("sub", fontName=reg_font, fontSize=8.5, leading=12, textColor=_MUTED)
    s_hero = ParagraphStyle("hero", fontName=bold_font, fontSize=10.5, leading=14, textColor=_INK)
    s_hero_sub = ParagraphStyle("hero_sub", fontName=reg_font, fontSize=8.5, leading=12.5, textColor=_MUTED)
    s_section = ParagraphStyle("sec", fontName=bold_font, fontSize=10.5, leading=14, textColor=_PRIMARY, spaceBefore=5, spaceAfter=2.5)
    s_body = ParagraphStyle("body", fontName=reg_font, fontSize=8.8, leading=13, textColor=_INK)
    s_small = ParagraphStyle("small", fontName=reg_font, fontSize=8, leading=11.5, textColor=_MUTED)
    s_tip = ParagraphStyle("tip", fontName=reg_font, fontSize=8.3, leading=12, textColor=_INK)
    s_tax_name = ParagraphStyle("tax_name", fontName=bold_font, fontSize=8.8, leading=12, textColor=_INK)
    s_tax_val = ParagraphStyle("tax_val", fontName=reg_font, fontSize=8.5, leading=12, textColor=_INK, alignment=2)
    s_tax_tip = ParagraphStyle("tax_tip", fontName=reg_font, fontSize=7.8, leading=11, textColor=_MUTED)
    s_kpi_lbl = ParagraphStyle("kl", fontName=reg_font, fontSize=7.8, leading=10, textColor=_MUTED)
    s_kpi_val = ParagraphStyle("kv", fontName=bold_font, fontSize=12, leading=15, textColor=_INK)
    s_kpi_sub = ParagraphStyle("ks", fontName=reg_font, fontSize=7.3, leading=10, textColor=_MUTED)
    s_disclaimer = ParagraphStyle("disc", fontName=reg_font, fontSize=7.5, leading=10.5, textColor=_MUTED, spaceBefore=6)

    story: list[Any] = []

    # ══════════════════════════════════════════════════════════════════════
    # 第一页：老板一页纸
    # ══════════════════════════════════════════════════════════════════════
    story.append(Paragraph(f"{_esc(company_display)} · {_esc(period_label)} 经营与税负月报", s_title))
    gen_at = _fmt_local_time(report.get("generatedAt"))
    subtitle = f"账期：{_esc(period_label)}" + (f"　｜　生成时间：{_esc(gen_at)}" if gen_at else "")
    story.append(Paragraph(subtitle, s_sub))
    story.append(Spacer(1, 2.2 * mm))

    # 状态条
    status = boss.get("status") or {}
    st_hex, st_fg, st_bg = _tone_colors(status.get("tone"))
    s_status = ParagraphStyle("status", fontName=bold_font, fontSize=8.8, leading=12, textColor=st_fg)
    status_tbl = Table(
        [[Paragraph(f"●　{_esc(status.get('label') or '账期状态待确认')}", s_status)]],
        colWidths=[178 * mm],
    )
    status_tbl.setStyle(TableStyle([
        ("BACKGROUND", (0, 0), (-1, -1), st_bg),
        ("BOX", (0, 0), (-1, -1), 0.5, st_fg),
        ("TOPPADDING", (0, 0), (-1, -1), 4),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 4),
        ("LEFTPADDING", (0, 0), (-1, -1), 7),
        ("RIGHTPADDING", (0, 0), (-1, -1), 7),
    ]))
    story.append(status_tbl)

    # 一句话总评
    hero = boss.get("hero") or {}
    if hero.get("headline") or hero.get("summary"):
        rating_label = str(hero.get("ratingLabel") or "经营复盘")
        headline = str(hero.get("headline") or "")
        story.append(Spacer(1, 2.2 * mm))
        story.append(Paragraph(f"【{_esc(rating_label)}】{_esc(headline)}", s_hero))
        if hero.get("summary"):
            story.append(Paragraph(_esc(hero.get("summary")), s_hero_sub))

    # ── 01 钱真赚了多少？手头还剩多少活钱？ ──────────────────────────────
    story.append(Paragraph("<font color='#1747B0'>01 /</font> 钱真赚了多少？手头还剩多少活钱？", s_section))
    cash = boss.get("cashOverview") or {}
    cards = (cash.get("cards") or [])[:4]
    card_boxes: list[Any] = []
    for card in cards:
        tone_hex, _, _ = _tone_colors(card.get("tone"))
        val_style = ParagraphStyle(
            "cv",
            fontName=bold_font,
            fontSize=12.5,
            leading=15.5,
            textColor=colors.HexColor(tone_hex) if card.get("tone") != "neutral" else (
                _PRIMARY if card.get("emphasis") else _INK
            ),
        )
        card_boxes.append(_stack_box(
            [
                Paragraph(_esc(card.get("label")), s_kpi_lbl),
                Paragraph(_esc(card.get("valueText") or "—"), val_style),
                Paragraph(_esc(card.get("sub")), s_kpi_sub),
            ],
            41.5 * mm,
            pad=4,
        ))
    while len(card_boxes) < 4:
        card_boxes.append(_stack_box([Paragraph("", s_kpi_lbl)], 41.5 * mm, pad=4))
    cards_tbl = Table(
        [[card_boxes[0], "", card_boxes[1], "", card_boxes[2], "", card_boxes[3]]],
        colWidths=[41.5 * mm, 4 * mm, 41.5 * mm, 4 * mm, 41.5 * mm, 4 * mm, 41.5 * mm],
    )
    cards_tbl.setStyle(TableStyle([
        ("LEFTPADDING", (0, 0), (-1, -1), 0),
        ("RIGHTPADDING", (0, 0), (-1, -1), 0),
        ("TOPPADDING", (0, 0), (-1, -1), 0),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 0),
        ("VALIGN", (0, 0), (-1, -1), "TOP"),
    ]))
    story.append(cards_tbl)
    story.append(Spacer(1, 1.6 * mm))
    story.append(_stack_box(
        [Paragraph(
            f"<b>一句话说明：</b>{_esc(cash.get('deltaText'))}。{_esc(cash.get('explanation'))}",
            s_tip,
        )],
        178 * mm,
        bg=colors.HexColor("#EDF3FF"),
        border=colors.HexColor("#C9D9F7"),
        pad=5,
    ))

    # ── 02 两笔最容易忘的钱 ────────────────────────────────────────────────
    story.append(Paragraph("<font color='#1747B0'>02 /</font> 两笔最容易忘的钱", s_section))
    watch = boss.get("watchItems") or {}
    ar = watch.get("receivables") or {}
    adv = watch.get("advances") or {}

    ar_block: list[Any] = [
        Paragraph(f"<b>还没收回来的钱（应收账款）</b>　<font size='11'><b>{_esc(ar.get('totalText') or '¥0')}</b></font>", s_body),
    ]
    if ar.get("items"):
        for item in ar["items"][:3]:
            item_hex, _, _ = _tone_colors(item.get("tone"))
            ar_block.append(Paragraph(
                f"• {_esc(item.get('name'))} "
                f"<font color='{item_hex}'>{_esc(item.get('badge'))}</font>　"
                f"<b>{_esc(item.get('amountText'))}</b>",
                s_small,
            ))
    else:
        ar_block.append(Paragraph(_esc(ar.get("emptyText") or "当前暂无应收账款。"), s_small))

    adv_hex, _, _ = _tone_colors(adv.get("tone"))
    adv_block: list[Any] = [
        Paragraph(f"<b>你替公司垫的钱（待报销个人垫付）</b>　<font size='11'><b>{_esc(adv.get('totalText') or '¥0')}</b></font>", s_body),
        Paragraph(_esc(adv.get("detailText")), s_small),
        Paragraph(f"<font color='{adv_hex}'>{_esc(adv.get('benefitText'))}</font>", s_small),
    ]
    left_box = _stack_box(ar_block, 85 * mm, pad=5)
    right_box = _stack_box(adv_block, 85 * mm, pad=5)
    two_col = Table([[left_box, "", right_box]], colWidths=[85 * mm, 8 * mm, 85 * mm])
    two_col.setStyle(TableStyle([
        ("LEFTPADDING", (0, 0), (-1, -1), 0),
        ("RIGHTPADDING", (0, 0), (-1, -1), 0),
        ("TOPPADDING", (0, 0), (-1, -1), 0),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 0),
        ("VALIGN", (0, 0), (-1, -1), "TOP"),
    ]))
    story.append(two_col)

    # ── 03 税负安全进度条 ──────────────────────────────────────────────────
    story.append(Paragraph("<font color='#1747B0'>03 /</font> 税负安全进度条", s_section))
    for row in boss.get("taxSafety") or []:
        fg_hex, _, _ = _tone_colors(row.get("tone"))
        caption = str(row.get("caption") or "")
        label_html = f"<b>{_esc(row.get('label'))}</b>"
        if caption:
            label_html += f"　<font size='7.2' color='#636E7C'>{_esc(caption)}</font>"
        head = Table(
            [[Paragraph(label_html, s_tax_name), Paragraph(_esc(row.get("valueText") or "—"), s_tax_val)]],
            colWidths=[112 * mm, 66 * mm],
        )
        head.setStyle(TableStyle([
            ("LEFTPADDING", (0, 0), (-1, -1), 0),
            ("RIGHTPADDING", (0, 0), (-1, -1), 0),
            ("TOPPADDING", (0, 0), (-1, -1), 0),
            ("BOTTOMPADDING", (0, 0), (-1, -1), 1),
            ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
        ]))
        story.append(head)
        if row.get("progressPct") is not None:
            story.append(_progress_bar(row.get("progressPct"), row.get("tone")))
            story.append(Spacer(1, 1.2 * mm))
        story.append(Paragraph(
            f"<font color='{fg_hex}'>{_esc(row.get('tip'))}</font>",
            s_tax_tip,
        ))
        story.append(Spacer(1, 1.6 * mm))

    # ── 04 本月钱主要花哪去了？（Top 3） ──────────────────────────────────
    story.append(Paragraph("<font color='#1747B0'>04 /</font> 本月钱主要花哪去了？（Top 3）", s_section))
    spending = boss.get("topSpending") or {}
    spend_items = (spending.get("items") or [])[:3]
    if spend_items:
        for idx, item in enumerate(spend_items):
            row_tbl = Table(
                [[
                    Paragraph(_esc(item.get("category")), s_body),
                    Paragraph(
                        f"{_esc(item.get('amountText'))}（{_esc(item.get('shareText'))}）",
                        s_tax_val,
                    ),
                ]],
                colWidths=[112 * mm, 66 * mm],
            )
            row_tbl.setStyle(TableStyle([
                ("LEFTPADDING", (0, 0), (-1, -1), 0),
                ("RIGHTPADDING", (0, 0), (-1, -1), 0),
                ("TOPPADDING", (0, 0), (-1, -1), 0),
                ("BOTTOMPADDING", (0, 0), (-1, -1), 1),
            ]))
            story.append(row_tbl)
            story.append(_progress_bar(item.get("barPct"), color_hex=_SPEND_HEX[idx % len(_SPEND_HEX)]))
            story.append(Spacer(1, 1.5 * mm))
    else:
        story.append(Paragraph(_esc(spending.get("emptyText") or "本月暂无费用支出记录。"), s_small))

    # ── 05 主办会计给你的 2 条下月提醒 ──────────────────────────────────────
    story.append(Paragraph("<font color='#1747B0'>05 /</font> 主办会计给你的 2 条下月提醒", s_section))
    reminders = (boss.get("reminders") or [])[:2]
    reminder_flowables: list[Any] = []
    if reminders:
        for idx, item in enumerate(reminders, start=1):
            detail = str(item.get("detail") or "").strip()
            impact = str(item.get("impact") or "").strip()
            text = f"<b>{idx}.</b> <b>{_esc(item.get('title'))}</b>"
            if detail:
                text += f"：{_esc(detail)}"
            if impact:
                text += f"（{_esc(impact)}）"
            reminder_flowables.append(Paragraph(text, s_tip))
    else:
        reminder_flowables.append(Paragraph("本期暂无需要优先处理的下月提醒。", s_small))
    story.append(_stack_box(
        reminder_flowables,
        178 * mm,
        bg=colors.HexColor("#EDF3FF"),
        border=colors.HexColor("#C9D9F7"),
        pad=6,
    ))

    story.append(Paragraph(_esc(report.get("disclaimer") or ""), s_disclaimer))

    # ══════════════════════════════════════════════════════════════════════
    # 第二页起：深度诊断附录
    # ══════════════════════════════════════════════════════════════════════
    story.append(PageBreak())
    story.append(Paragraph(f"{_esc(company_display)} · {_esc(period_label)} 深度诊断附录", s_title))
    story.append(Paragraph("完整数据快照、四维分析与全部行动清单", s_sub))
    story.append(Spacer(1, 2.5 * mm))

    # 经营健康评级横幅
    rating = str(report.get("healthRating") or "attention")
    _, fg_col, bg_col = _tone_colors(_RATING_TONE.get(rating, "warn"))
    s_badge = ParagraphStyle("badge", fontName=bold_font, fontSize=9, leading=13, textColor=fg_col)
    s_headline = ParagraphStyle("hl", fontName=bold_font, fontSize=10, leading=14, textColor=_INK)

    banner_tbl = Table(
        [
            [Paragraph(f"【{_esc(report.get('healthLabel') or '经营复盘')}】", s_badge),
             Paragraph(_esc(report.get("headline") or ""), s_headline)],
            ["", Paragraph(_esc(report.get("executiveSummary") or report.get("diagnosis") or ""), s_body)],
        ],
        colWidths=[36 * mm, 142 * mm],
    )
    banner_tbl.setStyle(TableStyle([
        ("BACKGROUND", (0, 0), (-1, -1), bg_col),
        ("BOX", (0, 0), (-1, -1), 0.5, fg_col),
        ("VALIGN", (0, 0), (-1, -1), "TOP"),
        ("TOPPADDING", (0, 0), (-1, -1), 4),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 4),
        ("LEFTPADDING", (0, 0), (-1, -1), 7),
        ("RIGHTPADDING", (0, 0), (-1, -1), 7),
    ]))
    story.append(banner_tbl)
    story.append(Spacer(1, 3 * mm))

    # 4 项核心 KPI
    metrics = (report.get("keyMetrics") or [])[:4]
    if metrics:
        cells = []
        for m in metrics:
            cells.append(_stack_box(
                [
                    Paragraph(_esc(m.get("label") or ""), s_kpi_lbl),
                    Paragraph(_esc(m.get("value") or "—"), s_kpi_val),
                    Paragraph(_esc(m.get("comment") or ""), s_kpi_sub),
                ],
                41.5 * mm,
                pad=4,
            ))
        while len(cells) < 4:
            cells.append(_stack_box([Paragraph("", s_kpi_lbl)], 41.5 * mm, pad=4))
        kpi_tbl = Table(
            [[cells[0], "", cells[1], "", cells[2], "", cells[3]]],
            colWidths=[41.5 * mm, 4 * mm, 41.5 * mm, 4 * mm, 41.5 * mm, 4 * mm, 41.5 * mm],
        )
        kpi_tbl.setStyle(TableStyle([
            ("LEFTPADDING", (0, 0), (-1, -1), 0),
            ("RIGHTPADDING", (0, 0), (-1, -1), 0),
            ("TOPPADDING", (0, 0), (-1, -1), 0),
            ("BOTTOMPADDING", (0, 0), (-1, -1), 0),
            ("VALIGN", (0, 0), (-1, -1), "TOP"),
        ]))
        story.append(kpi_tbl)
        story.append(Spacer(1, 2.5 * mm))

    # 权威财务快照表
    ps = facts.get("profitStructure") or {}
    cf = facts.get("cashFlow") or {}
    wc = facts.get("workingCapital") or {}
    if ps:
        story.append(Paragraph("一、本月权威账务快照", s_section))
        snap_rows = [
            ["营业收入", _fmt_money(ps.get("revenue")), "本年累计收入", _fmt_money(ps.get("ytdRevenue"))],
            ["费用成本合计", _fmt_money(ps.get("totalExpense")), "固定/刚性开支", _fmt_money(ps.get("fixedCost"))],
            ["本月净利润", _fmt_money(ps.get("netProfit")), "本年累计净利润", _fmt_money(ps.get("ytdNetProfit"))],
            ["期末货币资金", _fmt_money(cf.get("endingCash")), "本月经营净现金流", _fmt_money(cf.get("operatingCashNet"))],
            ["应收账款余额", _fmt_money((wc.get("ar") or {}).get("total")), "未报销垫付款", _fmt_money(wc.get("unreimbursedAdvancesTotal"))],
        ]
        snap_tbl = Table(snap_rows, colWidths=[36 * mm, 53 * mm, 36 * mm, 53 * mm])
        snap_tbl.setStyle(TableStyle([
            ("FONTNAME", (0, 0), (-1, -1), reg_font),
            ("FONTSIZE", (0, 0), (-1, -1), 8.5),
            ("TEXTCOLOR", (0, 0), (0, -1), _MUTED),
            ("TEXTCOLOR", (2, 0), (2, -1), _MUTED),
            ("TEXTCOLOR", (1, 0), (1, -1), _INK),
            ("TEXTCOLOR", (3, 0), (3, -1), _INK),
            ("BACKGROUND", (0, 0), (0, -1), _SURFACE),
            ("BACKGROUND", (2, 0), (2, -1), _SURFACE),
            ("GRID", (0, 0), (-1, -1), 0.4, _BORDER),
            ("ALIGN", (1, 0), (1, -1), "RIGHT"),
            ("ALIGN", (3, 0), (3, -1), "RIGHT"),
            ("TOPPADDING", (0, 0), (-1, -1), 3.5),
            ("BOTTOMPADDING", (0, 0), (-1, -1), 3.5),
            ("LEFTPADDING", (0, 0), (-1, -1), 5),
            ("RIGHTPADDING", (0, 0), (-1, -1), 5),
        ]))
        story.append(snap_tbl)

    # 四大深度分析维度
    sections = [
        ("二、盈利归因与成本结构", report.get("profitAnalysis")),
        ("三、利润与现金流（利现桥）", report.get("cashFlowInsight")),
        ("四、往来账龄与老板垫付报销", report.get("workingCapitalAndAdvances")),
        ("五、税务红线与合规提醒", report.get("taxAndCompliance")),
    ]
    s_bullet = ParagraphStyle("bullet", fontName=reg_font, fontSize=8.2, leading=12, textColor=_MUTED, leftIndent=8)
    for title, sec in sections:
        if not isinstance(sec, dict):
            continue
        story.append(Paragraph(title, s_section))
        story.append(Paragraph(_esc(sec.get("summary") or ""), s_body))
        for hl in (sec.get("highlights") or [])[:4]:
            story.append(Paragraph(f"• {_esc(hl)}", s_bullet))

    # 完整行动清单
    actions = report.get("actionPlan") or []
    if actions:
        story.append(Paragraph("六、完整优先行动清单", s_section))
        act_rows = [[
            Paragraph("优先级", ParagraphStyle("th", fontName=bold_font, fontSize=8, textColor=_PRIMARY)),
            Paragraph("事项与执行步骤", ParagraphStyle("th2", fontName=bold_font, fontSize=8, textColor=_PRIMARY)),
            Paragraph("预期收益 / 规避风险", ParagraphStyle("th3", fontName=bold_font, fontSize=8, textColor=_PRIMARY)),
        ]]
        for a in actions[:4]:
            act_rows.append([
                Paragraph(_esc(a.get("priority") or "P1"), ParagraphStyle("p", fontName=bold_font, fontSize=8.5, textColor=_INK)),
                Paragraph(f"<b>{_esc(a.get('title') or '')}</b><br/>{_esc(a.get('detail') or '')}", s_body),
                Paragraph(_esc(a.get("impact") or ""), s_body),
            ])
        act_tbl = Table(act_rows, colWidths=[18 * mm, 102 * mm, 58 * mm])
        act_tbl.setStyle(TableStyle([
            ("BACKGROUND", (0, 0), (-1, 0), _SOFT),
            ("GRID", (0, 0), (-1, -1), 0.4, _BORDER),
            ("VALIGN", (0, 0), (-1, -1), "TOP"),
            ("TOPPADDING", (0, 0), (-1, -1), 4),
            ("BOTTOMPADDING", (0, 0), (-1, -1), 4),
            ("LEFTPADDING", (0, 0), (-1, -1), 5),
            ("RIGHTPADDING", (0, 0), (-1, -1), 5),
        ]))
        story.append(act_tbl)

    story.append(Paragraph(_esc(report.get("disclaimer") or ""), s_disclaimer))

    doc.build(story)
    return buf.getvalue()
