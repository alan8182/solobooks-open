# Copyright (c) 2026 芥子星辰（杭州）智能科技有限公司
# Licensed under the SoloBooks License v2.0.

"""独立「月度 CFO 经营简报 PDF」渲染服务（A4 竖版，ReportLab + 中文字体）。"""
from __future__ import annotations

from io import BytesIO
from typing import Any
from xml.sax.saxutils import escape

from reportlab.lib import colors
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle
from reportlab.lib.units import mm
from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle

from services.ledger_book_pdf_service import resolve_fonts

# SoloBooks 品牌与语义色板
_PRIMARY = colors.HexColor("#1E3A8A")
_INK = colors.HexColor("#0F172A")
_MUTED = colors.HexColor("#475569")
_BORDER = colors.HexColor("#E2E8F0")
_SURFACE = colors.HexColor("#F8FAFC")
_RATING_COLORS = {
    "healthy": (colors.HexColor("#059669"), colors.HexColor("#ECFDF5")),
    "attention": (colors.HexColor("#D97706"), colors.HexColor("#FFFBEB")),
    "warning": (colors.HexColor("#DC2626"), colors.HexColor("#FEF2F2")),
}


def _esc(val: Any) -> str:
    return escape(str(val or "")).replace("\n", "<br/>")


def _fmt_money(val: Any) -> str:
    try:
        return f"¥{float(val):,.2f}"
    except (TypeError, ValueError):
        return "¥0.00"


def render_cfo_report_pdf(report: dict[str, Any], *, company_name: str = "", month: str = "") -> bytes:
    """将结构化 CFO 诊断报告渲染为可打印/转发的 A4 PDF 字节流。"""
    reg_font, bold_font = resolve_fonts()
    period_label = month or str(report.get("month") or "")
    facts = report.get("facts") or {}
    company_display = company_name or str(facts.get("companyName") or "本企业")

    buf = BytesIO()
    doc = SimpleDocTemplate(
        buf,
        pagesize=A4,
        leftMargin=16 * mm,
        rightMargin=16 * mm,
        topMargin=16 * mm,
        bottomMargin=16 * mm,
        title=f"月度 CFO 经营简报 {period_label}",
        author="SoloBooks 梭罗记账",
    )

    s_title = ParagraphStyle("title", fontName=bold_font, fontSize=17, leading=22, textColor=_PRIMARY)
    s_sub = ParagraphStyle("sub", fontName=reg_font, fontSize=9.5, leading=14, textColor=_MUTED)
    s_section = ParagraphStyle("sec", fontName=bold_font, fontSize=11.5, leading=16, textColor=_PRIMARY, spaceBefore=10, spaceAfter=4)
    s_body = ParagraphStyle("body", fontName=reg_font, fontSize=9.5, leading=15, textColor=_INK)
    s_bullet = ParagraphStyle("bullet", fontName=reg_font, fontSize=9, leading=14, textColor=_MUTED, leftIndent=8)
    s_kpi_lbl = ParagraphStyle("kl", fontName=reg_font, fontSize=8.5, leading=11, textColor=_MUTED)
    s_kpi_val = ParagraphStyle("kv", fontName=bold_font, fontSize=13, leading=17, textColor=_INK)
    s_kpi_cmt = ParagraphStyle("kc", fontName=reg_font, fontSize=8, leading=11, textColor=_MUTED)
    s_disclaimer = ParagraphStyle("disc", fontName=reg_font, fontSize=8, leading=12, textColor=_MUTED, spaceBefore=12)

    story: list[Any] = []

    # ── 顶部抬头 ──────────────────────────────────────────────────────────────
    story.append(Paragraph(f"{_esc(company_display)} · 月度 CFO 经营简报", s_title))
    gen_at = str(report.get("generatedAt") or "")[:19].replace("T", " ")
    story.append(Paragraph(f"账期：{_esc(period_label)}　｜　生成时间：{_esc(gen_at)}　｜　由 SoloBooks AI 财务官生成", s_sub))
    story.append(Spacer(1, 5 * mm))

    # ── 经营健康评级横幅 ──────────────────────────────────────────────────────
    rating = str(report.get("healthRating") or "attention")
    fg_col, bg_col = _RATING_COLORS.get(rating, _RATING_COLORS["attention"])
    s_badge = ParagraphStyle("badge", fontName=bold_font, fontSize=10, leading=14, textColor=fg_col)
    s_headline = ParagraphStyle("hl", fontName=bold_font, fontSize=11, leading=15, textColor=_INK)

    banner_tbl = Table(
        [
            [Paragraph(f"【{_esc(report.get('healthLabel') or '经营复盘')}】", s_badge),
             Paragraph(_esc(report.get("headline") or ""), s_headline)],
            ["", Paragraph(_esc(report.get("executiveSummary") or report.get("diagnosis") or ""), s_body)],
        ],
        colWidths=[32 * mm, 146 * mm],
    )
    banner_tbl.setStyle(TableStyle([
        ("BACKGROUND", (0, 0), (-1, -1), bg_col),
        ("BOX", (0, 0), (-1, -1), 0.6, fg_col),
        ("VALIGN", (0, 0), (-1, -1), "TOP"),
        ("TOPPADDING", (0, 0), (-1, -1), 6),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 6),
        ("LEFTPADDING", (0, 0), (-1, -1), 8),
        ("RIGHTPADDING", (0, 0), (-1, -1), 8),
    ]))
    story.append(banner_tbl)
    story.append(Spacer(1, 4 * mm))

    # ── 4 项核心 KPI 卡片 ─────────────────────────────────────────────────────
    metrics = (report.get("keyMetrics") or [])[:4]
    if metrics:
        cells = []
        for m in metrics:
            cell_content = [
                Paragraph(_esc(m.get("label") or ""), s_kpi_lbl),
                Paragraph(_esc(m.get("value") or "—"), s_kpi_val),
                Paragraph(_esc(m.get("comment") or ""), s_kpi_cmt),
            ]
            cells.append(cell_content)
        while len(cells) < 4:
            cells.append([Paragraph("", s_kpi_lbl)])
        kpi_tbl = Table([cells], colWidths=[44.5 * mm] * 4)
        kpi_tbl.setStyle(TableStyle([
            ("BACKGROUND", (0, 0), (-1, -1), _SURFACE),
            ("GRID", (0, 0), (-1, -1), 0.5, _BORDER),
            ("VALIGN", (0, 0), (-1, -1), "TOP"),
            ("TOPPADDING", (0, 0), (-1, -1), 6),
            ("BOTTOMPADDING", (0, 0), (-1, -1), 6),
            ("LEFTPADDING", (0, 0), (-1, -1), 6),
            ("RIGHTPADDING", (0, 0), (-1, -1), 6),
        ]))
        story.append(kpi_tbl)
        story.append(Spacer(1, 3 * mm))

    # ── 权威财务快照表 ────────────────────────────────────────────────────────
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
            ("FONTSIZE", (0, 0), (-1, -1), 9),
            ("TEXTCOLOR", (0, 0), (0, -1), _MUTED),
            ("TEXTCOLOR", (2, 0), (2, -1), _MUTED),
            ("TEXTCOLOR", (1, 0), (1, -1), _INK),
            ("TEXTCOLOR", (3, 0), (3, -1), _INK),
            ("BACKGROUND", (0, 0), (0, -1), _SURFACE),
            ("BACKGROUND", (2, 0), (2, -1), _SURFACE),
            ("GRID", (0, 0), (-1, -1), 0.4, _BORDER),
            ("ALIGN", (1, 0), (1, -1), "RIGHT"),
            ("ALIGN", (3, 0), (3, -1), "RIGHT"),
            ("TOPPADDING", (0, 0), (-1, -1), 4),
            ("BOTTOMPADDING", (0, 0), (-1, -1), 4),
            ("LEFTPADDING", (0, 0), (-1, -1), 6),
            ("RIGHTPADDING", (0, 0), (-1, -1), 6),
        ]))
        story.append(snap_tbl)

    # ── 四大深度分析维度 ──────────────────────────────────────────────────────
    sections = [
        ("二、盈利归因与成本结构", report.get("profitAnalysis")),
        ("三、利润与现金流（利现桥）", report.get("cashFlowInsight")),
        ("四、往来账龄与老板垫付安全垫", report.get("workingCapitalAndAdvances")),
        ("五、税务红线与合规提醒", report.get("taxAndCompliance")),
    ]
    for title, sec in sections:
        if not isinstance(sec, dict):
            continue
        story.append(Paragraph(title, s_section))
        story.append(Paragraph(_esc(sec.get("summary") or ""), s_body))
        for hl in (sec.get("highlights") or [])[:4]:
            story.append(Paragraph(f"• {_esc(hl)}", s_bullet))

    # ── 下月行动清单 ──────────────────────────────────────────────────────────
    actions = report.get("actionPlan") or []
    if actions:
        story.append(Paragraph("六、下月优先行动清单", s_section))
        act_rows = [[
            Paragraph("优先级", ParagraphStyle("th", fontName=bold_font, fontSize=8.5, textColor=_PRIMARY)),
            Paragraph("事项与执行步骤", ParagraphStyle("th", fontName=bold_font, fontSize=8.5, textColor=_PRIMARY)),
            Paragraph("预期收益 / 规避风险", ParagraphStyle("th", fontName=bold_font, fontSize=8.5, textColor=_PRIMARY)),
        ]]
        for a in actions[:4]:
            act_rows.append([
                Paragraph(_esc(a.get("priority") or "P1"), ParagraphStyle("p", fontName=bold_font, fontSize=9, textColor=_INK)),
                Paragraph(f"<b>{_esc(a.get('title') or '')}</b><br/>{_esc(a.get('detail') or '')}", s_body),
                Paragraph(_esc(a.get("impact") or ""), s_body),
            ])
        act_tbl = Table(act_rows, colWidths=[18 * mm, 102 * mm, 58 * mm])
        act_tbl.setStyle(TableStyle([
            ("BACKGROUND", (0, 0), (-1, 0), _SURFACE),
            ("GRID", (0, 0), (-1, -1), 0.4, _BORDER),
            ("VALIGN", (0, 0), (-1, -1), "TOP"),
            ("TOPPADDING", (0, 0), (-1, -1), 5),
            ("BOTTOMPADDING", (0, 0), (-1, -1), 5),
            ("LEFTPADDING", (0, 0), (-1, -1), 6),
            ("RIGHTPADDING", (0, 0), (-1, -1), 6),
        ]))
        story.append(act_tbl)

    # ── 免责声明 ──────────────────────────────────────────────────────────────
    story.append(Paragraph(_esc(report.get("disclaimer") or ""), s_disclaimer))

    doc.build(story)
    return buf.getvalue()
