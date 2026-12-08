# Copyright (c) 2026 芥子星辰（杭州）智能科技有限公司
# Licensed under the SoloBooks License v2.0.

"""官方「2021版研发支出辅助账」14 列多项目导出 + 17 列汇总表 + 研发费用审计底稿导出（openpyxl）。

口径（与国家税务总局公告2021年第28号附件1、附件2填写说明保持一致）：
- 汇总表：按属期覆盖年度生成「汇总表（YYYY）」，17 列 + 4 个汇总行，含第 7.2 列
  10% 其他相关费用合并限额、第 8.2 列 80% 委托境内、第 8.4 列 2/3 委托境外限额，
  以及资本化项目按比例分摊；数字直接取自 rd_deduction_service。
- 明细辅助账：按 (项目, 支出类型[费用化/资本化], 年度) 生成 14 列工作表，只列
  活动凭证（status='posted' 且 entry_type != 'reversal' 的借方研发明细行）。
- 同一项目先后经历费用化与资本化阶段时，分别独立设置辅助账；跨年资本化项目若
  以前年度已有资本化归集，首行增加「期初余额」并计入「合计金额」。
- 审计底稿与总账勾稽共享 rd_auxiliary_data 口径（排除期末损益结转与无形资产资本化
  结转凭证；待归集列表仅列标准/暂估凭证的借方行）。
"""

from __future__ import annotations

import re
from collections import defaultdict
from datetime import date
from decimal import Decimal
from typing import Any

from openpyxl import Workbook
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.utils import get_column_letter
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from core.money import ZERO, money
from db.models import JournalEntry, JournalLine, RdEvidenceDocument, RdJournalLineDetail, RdProject
from services.accounting_core_service import RD_ACCOUNT_NAMES, ensure_tenant
from services.rd_auxiliary_data import (
    TYPE_COL_KEYS,
    capitalized_ended_projects,
    gl_rd_net,
    load_live_rd_rows,
    official_col_key,
    project_completion,
)
from services.rd_deduction_service import build_deduction_summary
from services.rd_service import RD_EXPENSE_TYPES

_MONEY_FMT = "#,##0.00"
_THIN = Side(style="thin", color="B9C4D2")
_BORDER = Border(left=_THIN, right=_THIN, top=_THIN, bottom=_THIN)
_TITLE_FONT = Font(bold=True, size=14)
_META_FONT = Font(size=11)
_HEADER_FONT = Font(bold=True, size=11)
_HEADER_FILL = PatternFill("solid", fgColor="EAF1FB")

# 附件1：2021版研发支出辅助账 14 列（A-N）
OFFICIAL_DETAIL_COL_COUNT = 14
# 附件2：2021版研发支出辅助账汇总表 17 列（A-Q）
SUMMARY_COL_COUNT = 17
SUMMARY_AMOUNT_FIELDS = [
    "allowedTotal",
    "personnel",
    "directInput",
    "depreciation",
    "amortization",
    "design",
    "firstFiveSubtotal",
    "otherRelated",
    "otherRelatedAdjusted",
    "outsourcedDomestic",
    "outsourcedDomesticAllowed",
    "outsourcedOverseas",
    "outsourcedOverseasAdjusted",
]

_TYPE_LABELS = {item["value"]: item["label"] for item in RD_EXPENSE_TYPES}
_EVIDENCE_TYPE_LABELS = {
    "initiation": "立项资料",
    "invoice": "发票",
    "receipt": "收据",
    "contract": "合同",
    "timesheet": "工时表",
    "material_issue": "领料单",
    "usage_log": "使用记录",
    "acceptance": "验收资料",
    "other": "其他证据",
}
_EVIDENCE_BY_EXPENSE_TYPE = {
    "personnel": "timesheet",
    "direct_input": "material_issue",
    "outsourced": "contract",
}


def _safe_filename_part(text: str) -> str:
    return re.sub(r'[\\/:*?"<>|\s]+', "", str(text or ""))


def _safe_sheet_name(code: str, year: int, *, stage: str = "expensed") -> str:
    suffix = f"-资本化（{year}年）" if stage == "capitalized" else f"（{year}年）"
    raw_code = re.sub(r'[:\\/?*\[\]]', "-", str(code or "RD"))
    max_code_len = max(1, 31 - len(suffix))
    return f"{raw_code[:max_code_len]}{suffix}"[:31]


def _cell_money(value: Decimal | int | float | str | None) -> float | None:
    if value is None:
        return None
    return float(money(value))


# ---------------------------------------------------------------- 数据归集


def _group_official_buckets(
    all_items: list[dict[str, Any]],
    credit_map: dict[str, list[tuple[str, Decimal]]],
    *,
    start_date: date,
    end_date: date,
    ended_map: dict[str, date],
) -> dict[tuple[str, str, int], dict[str, Any]]:
    """按 (项目, 支出阶段, 年度) 分桶；资本化项目含以前年度期初余额。"""
    buckets: dict[tuple[str, str, int], dict[str, Any]] = {}

    # 收集属期内有发生的行
    for item in all_items:
        if item["date"] < start_date or item["date"] > end_date:
            continue
        year = item["date"].year
        key = (item["projectId"], item["stage"], year)
        bucket = buckets.setdefault(
            key,
            {
                "projectId": item["projectId"],
                "projectCode": item["projectCode"],
                "projectName": item["projectName"],
                "stage": item["stage"],
                "year": year,
                "rows": {},
                "openingLineAmount": ZERO,
                "openingAmounts": {k: ZERO for k in TYPE_COL_KEYS},
            },
        )
        row = bucket["rows"].setdefault(
            item["entryId"],
            {
                "date": item["date"],
                "voucherNo": item["voucherNo"],
                "summary": item["summary"],
                "lineAmount": ZERO,
                "amounts": {k: ZERO for k in TYPE_COL_KEYS},
            },
        )
        row["lineAmount"] += item["lineAmount"]
        row["amounts"][official_col_key(item, credit_map)] += item["rdAmount"]

    # 若项目在属期内形成自研无形资产，但当年无新资本化发生（全部在前几年发生），仍补出资本化辅助账以便与汇总表核对
    for project_id, acq_date in ended_map.items():
        year = acq_date.year
        key = (project_id, "capitalized", year)
        if key in buckets:
            continue
        prior_cap = [
            item
            for item in all_items
            if item["projectId"] == project_id and item["stage"] == "capitalized" and item["date"].year < year
        ]
        if prior_cap:
            sample = prior_cap[0]
            buckets[key] = {
                "projectId": project_id,
                "projectCode": sample["projectCode"],
                "projectName": sample["projectName"],
                "stage": "capitalized",
                "year": year,
                "rows": {},
                "openingLineAmount": ZERO,
                "openingAmounts": {k: ZERO for k in TYPE_COL_KEYS},
            }

    # 为资本化辅助账计算以前年度期初余额
    for (project_id, stage, year), bucket in buckets.items():
        if stage == "capitalized":
            for item in all_items:
                if (
                    item["projectId"] == project_id
                    and item["stage"] == "capitalized"
                    and item["date"].year < year
                ):
                    bucket["openingLineAmount"] += item["lineAmount"]
                    bucket["openingAmounts"][official_col_key(item, credit_map)] += item["rdAmount"]
        bucket["rows"] = sorted(bucket["rows"].values(), key=lambda r: (r["date"], r["voucherNo"]))

    return dict(
        sorted(
            buckets.items(),
            key=lambda kv: (kv[1]["projectCode"], 0 if kv[1]["stage"] == "expensed" else 1, kv[1]["year"]),
        )
    )


# ---------------------------------------------------------------- 样式工具


def _merge_title(ws, row: int, last_col: int, text: str, *, font: Font | None = None) -> None:
    ws.cell(row=row, column=1, value=text).font = font or _TITLE_FONT
    ws.cell(row=row, column=1).alignment = Alignment(horizontal="left", vertical="center")
    if last_col > 1:
        ws.merge_cells(start_row=row, start_column=1, end_row=row, end_column=last_col)


def _style_header_range(ws, min_row: int, max_row: int, last_col: int) -> None:
    for row in ws.iter_rows(min_row=min_row, max_row=max_row, max_col=last_col):
        for cell in row:
            cell.font = _HEADER_FONT
            cell.fill = _HEADER_FILL
            cell.border = _BORDER
            cell.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)


def _style_header_row(ws, row: int, last_col: int) -> None:
    _style_header_range(ws, row, row, last_col)


def _style_body(ws, first_row: int, last_row: int, last_col: int, money_cols: set[int]) -> None:
    for row in ws.iter_rows(min_row=first_row, max_row=last_row, max_col=last_col):
        for cell in row:
            cell.border = _BORDER
            if cell.column in money_cols and isinstance(cell.value, (int, float, Decimal)):
                cell.number_format = _MONEY_FMT
                cell.alignment = Alignment(horizontal="right", vertical="center")


def _set_widths(ws, widths: list[int]) -> None:
    for index, width in enumerate(widths, start=1):
        ws.column_dimensions[get_column_letter(index)].width = width


# ---------------------------------------------------------------- 附件1：14 列官方辅助账


def _build_official_detail_sheet(
    wb: Workbook,
    *,
    project_code: str,
    project_name: str,
    completion: str,
    stage: str,
    year: int,
    year_start: date,
    year_end: date,
    company_name: str,
    bucket: dict[str, Any],
) -> None:
    ws = wb.create_sheet(_safe_sheet_name(project_code, year, stage=stage))
    last_col = OFFICIAL_DETAIL_COL_COUNT
    expenditure_type = "资本化" if stage == "capitalized" else "费用化"

    _merge_title(ws, 1, last_col, f"2021版研发支出辅助账（{year}年）")
    _merge_title(
        ws,
        2,
        last_col,
        f"项目编号：{project_code}　　项目名称：{project_name}　　"
        f"完成情况：{completion}　　支出类型：{expenditure_type}　　金额单位：元",
        font=_META_FONT,
    )
    _merge_title(
        ws,
        3,
        last_col,
        f"纳税人名称：{company_name}　　属期：{year_start.isoformat()} 至 {year_end.isoformat()}",
        font=_META_FONT,
    )

    # R4-R6 三行合并表头（14 列 A-N）
    ws.cell(4, 1, "凭证信息")
    ws.merge_cells("A4:D4")
    ws.cell(4, 5, "会计凭证记载金额")
    ws.merge_cells("E4:E6")
    ws.cell(4, 6, "税法规定的归集金额")
    ws.merge_cells("F4:F6")
    ws.cell(4, 7, "费用明细（税法规定）")
    ws.merge_cells("G4:N4")

    for col, label in enumerate(("日期", "种类", "号数", "摘要"), start=1):
        ws.cell(5, col, label)
        ws.merge_cells(start_row=5, start_column=col, end_row=6, end_column=col)

    for col, label in enumerate(
        ("人员人工费用", "直接投入费用", "折旧费用", "无形资产摊销", "新产品设计费等", "其他相关费用"),
        start=7,
    ):
        ws.cell(5, col, label)
        ws.merge_cells(start_row=5, start_column=col, end_row=6, end_column=col)

    ws.cell(5, 13, "委托研发费用")
    ws.merge_cells("M5:N5")
    ws.cell(6, 13, "委托境内机构或个人进行研发活动所发生的费用")
    ws.cell(6, 14, "委托境外机构进行研发活动所发生的费用")
    _style_header_range(ws, 4, 6, last_col)
    ws.row_dimensions[4].height = 24
    ws.row_dimensions[5].height = 24
    ws.row_dimensions[6].height = 36

    totals = {key: ZERO for key in TYPE_COL_KEYS}
    line_amount_total = ZERO

    # 跨年资本化项目若存在以前年度余额，首行展示「期初余额」
    opening_amounts: dict[str, Decimal] = bucket["openingAmounts"]
    opening_rd_total = sum((opening_amounts[k] for k in TYPE_COL_KEYS), ZERO)
    opening_line_amount: Decimal = bucket["openingLineAmount"]
    if stage == "capitalized" and (opening_rd_total != ZERO or opening_line_amount != ZERO):
        line_amount_total += opening_line_amount
        for key in TYPE_COL_KEYS:
            totals[key] += opening_amounts[key]
        ws.append(
            [
                "期初余额",
                None,
                None,
                "以前年度资本化支出结转",
                _cell_money(opening_line_amount),
                _cell_money(opening_rd_total),
                *[_cell_money(opening_amounts[k]) if opening_amounts[k] != ZERO else None for k in TYPE_COL_KEYS],
            ]
        )

    for row in bucket["rows"]:
        amounts = row["amounts"]
        rd_total = sum((amounts[key] for key in TYPE_COL_KEYS), ZERO)
        line_amt = money(row["lineAmount"])
        line_amount_total += line_amt
        for key in TYPE_COL_KEYS:
            totals[key] += amounts[key]
        ws.append(
            [
                str(row["date"]),
                "记",
                row["voucherNo"],
                row["summary"],
                _cell_money(line_amt),
                _cell_money(rd_total),
                *[_cell_money(amounts[key]) if amounts[key] != ZERO else None for key in TYPE_COL_KEYS],
            ]
        )

    grand_rd_total = sum((totals[key] for key in TYPE_COL_KEYS), ZERO)
    ws.append(
        [
            "合计金额",
            None,
            None,
            None,
            _cell_money(line_amount_total),
            _cell_money(grand_rd_total),
            *[_cell_money(totals[key]) if totals[key] != ZERO else None for key in TYPE_COL_KEYS],
        ]
    )
    total_row = ws.max_row
    _style_body(ws, 7, total_row, last_col, set(range(5, last_col + 1)))
    for cell in ws[total_row][:last_col]:
        cell.font = _HEADER_FONT
    ws.merge_cells(start_row=total_row, start_column=1, end_row=total_row, end_column=4)
    ws.cell(row=total_row + 2, column=1, value="会计主管：　　　　　　　录入人：").font = _META_FONT
    _set_widths(ws, [12, 7, 16, 26, 16, 16, 13, 13, 11, 12, 13, 12, 18, 18])
    ws.freeze_panes = "A7"


# ---------------------------------------------------------------- 附件2：17 列汇总表


def _summary_amount_cells(row_dict: dict[str, Any]) -> list[float | None]:
    return [_cell_money(row_dict.get(field)) for field in SUMMARY_AMOUNT_FIELDS]


def _build_official_summary_sheet(
    ws,
    *,
    summary: dict[str, Any],
    year: int,
) -> None:
    ws.title = f"汇总表（{year}）"
    last_col = SUMMARY_COL_COUNT
    _merge_title(ws, 1, last_col, "2021版研发支出辅助账汇总表")
    _merge_title(
        ws,
        2,
        last_col,
        f"纳税人识别号（统一社会信用代码）：{summary['taxId']}　　"
        f"纳税人名称：{summary['companyName']}　　"
        f"属期：{summary['startDate']} 至 {summary['endDate']}　　金额单位：元",
        font=_META_FONT,
    )

    # R3-R5 表头（17 列 A-Q）
    for col, label in enumerate(
        ("项目编号", "项目名称", "完成情况", "支出类型", "允许加计扣除金额合计"),
        start=1,
    ):
        ws.cell(3, col, label)
        ws.merge_cells(start_row=3, start_column=col, end_row=5, end_column=col)

    for col, label in enumerate(
        ("人员人工费用", "直接投入费用", "折旧费用", "无形资产摊销", "新产品设计费等", "前五项小计"),
        start=6,
    ):
        ws.cell(3, col, label)
        ws.merge_cells(start_row=3, start_column=col, end_row=4, end_column=col)

    ws.cell(3, 12, "其他相关费用及限额")
    ws.merge_cells("L3:M3")
    ws.cell(4, 12, "其他相关费用合计")
    ws.cell(4, 13, "经限额调整后的其他相关费用")

    ws.cell(3, 14, "委托研发费用及限额")
    ws.merge_cells("N3:Q3")
    ws.cell(4, 14, "委托境内机构或个人进行研发活动所发生的费用")
    ws.cell(4, 15, "允许加计扣除的委托境内机构或个人进行研发活动所发生的费用")
    ws.cell(4, 16, "委托境外机构进行研发活动所发生的费用")
    ws.cell(4, 17, "经限额调整后的委托境外机构进行研发活动所发生的费用")

    col_numbers = ["1", "2", "3", "4", "5", "6", "7.1", "7.2", "8.1", "8.2", "8.3", "8.4"]
    for idx, num_label in enumerate(col_numbers, start=6):
        ws.cell(5, idx, num_label)

    _style_header_range(ws, 3, 5, last_col)
    ws.row_dimensions[3].height = 24
    ws.row_dimensions[4].height = 42
    ws.row_dimensions[5].height = 20

    for row in summary["rows"]:
        ws.append(
            [
                row["projectCode"],
                row["projectName"],
                row["completion"],
                row["expenditureType"],
                *_summary_amount_cells(row),
            ]
        )

    summary_rows = [
        ("资本化金额小计", summary["capitalizedSubtotal"], True),
        ("费用化金额小计", summary["expensedSubtotal"], True),
        ("    其中：其他事项", summary["otherItems"], False),
        ("金额合计", summary["total"], True),
    ]
    bold_row_indices: list[int] = []
    for label, data_dict, is_bold in summary_rows:
        ws.append([label, None, None, None, *_summary_amount_cells(data_dict)])
        row_idx = ws.max_row
        ws.merge_cells(start_row=row_idx, start_column=1, end_row=row_idx, end_column=4)
        if is_bold:
            bold_row_indices.append(row_idx)

    _style_body(ws, 6, ws.max_row, last_col, set(range(5, last_col + 1)))
    for row_idx in bold_row_indices:
        for cell in ws[row_idx][:last_col]:
            cell.font = _HEADER_FONT

    footer_row = ws.max_row + 1
    _merge_title(ws, footer_row, last_col, "法定代表人（签章）：", font=_META_FONT)
    _set_widths(ws, [14, 24, 10, 10, 16, 13, 13, 11, 12, 13, 13, 14, 16, 18, 18, 18, 18])
    ws.freeze_panes = "E6"


def _build_official_notes_sheet(wb: Workbook) -> None:
    ws = wb.create_sheet("填写说明")
    lines = [
        "2021版研发支出辅助账及汇总表　填写说明",
        "",
        "一、文件说明",
        "1. 本文件依据财税〔2015〕119号及国家税务总局公告2021年第28号自动生成，包含「汇总表（YYYY）」与各项目年度辅助账。",
        "2. 明细行来自已过账的研发费用凭证；冲销口径与总账一致——被冲销凭证与冲销凭证不重复列示，重记后的凭证正常列示。",
        "3. 同一研发项目先后经历费用化与资本化阶段的，按支出类型分别生成费用化辅助账与资本化辅助账（表名后缀「-资本化」）。",
        "",
        "二、资本化项目进入汇总表口径",
        "1. 跨年资本化项目若存在以前年度资本化支出，辅助账首行以「期初余额」列示，并汇入「合计金额」。",
        "2. 资本化项目在属期内形成自研无形资产（取得凭证已过账）的年度，以累计资本化金额进入对应年度「汇总表（YYYY）」，完成情况标记为「已结束」。",
        "",
        "三、两项限额及汇总表计算规则（国税总局公告2021年第28号）",
        "1. 第6列「前五项小计」＝第1列＋第2列＋第3列＋第4列＋第5列。",
        "2. 第7.2列「经限额调整后的其他相关费用」：金额合计行＝min(第7.1列合计, 第6列合计×10%/(1−10%))；资本化项目按7.1占比分摊，费用化项目行留空。",
        "3. 第8.2列「允许加计扣除的委托境内研发费用」＝第8.1列×80%。",
        "4. 第8.4列「经限额调整后的委托境外研发费用」：金额合计行＝min((第6列＋7.2＋8.2)×2/3, 第8.3列×80%)；资本化项目按8.3占比分摊，费用化项目行留空。",
        "5. 「允许加计扣除金额合计」＝第6列＋7.2＋8.2＋8.4；「金额合计」＝「资本化金额小计」＋「费用化金额小计」。",
        "6. 「其中：其他事项」行当前默认按 0 填列；如有离岗研发人员股权激励等不能归集到具体项目的支出，请按实际金额手工补录后重新计算。",
        "",
        "四、与 A107012 申报表衔接",
        "将汇总表「金额合计」行全部栏次、以及「资本化金额小计」「费用化金额小计」对应的「允许加计扣除金额合计」填入《研发费用加计扣除优惠明细表》（A107012）相应栏次。",
        "",
        "五、政策依据",
        "财税〔2015〕119号、国家税务总局公告2017年第40号、财政部 税务总局 科技部公告2021年第13号、国家税务总局公告2021年第28号等。",
    ]
    section_markers = {
        "一、文件说明",
        "二、资本化项目进入汇总表口径",
        "三、两项限额及汇总表计算规则（国税总局公告2021年第28号）",
        "四、与 A107012 申报表衔接",
        "五、政策依据",
    }
    for index, text in enumerate(lines, start=1):
        cell = ws.cell(row=index, column=1, value=text)
        cell.alignment = Alignment(horizontal="left", vertical="top", wrap_text=True)
        if index == 1:
            cell.font = _TITLE_FONT
        elif text in section_markers:
            cell.font = _HEADER_FONT
    ws.column_dimensions["A"].width = 115


async def build_official_auxiliary_workbook(
    session: AsyncSession,
    *,
    company_id: str,
    user_id: str,
    start_date: date,
    end_date: date,
    project_id: str | None,
    company_name: str,
) -> tuple[Workbook, str]:
    """官方 2021 版多项目辅助账：汇总表（YYYY） + 每项目×阶段×年度一 sheet + 填写说明。"""
    await ensure_tenant(session, company_id, user_id)
    all_items, credit_map = await load_live_rd_rows(session, company_id, None, end_date, project_id)
    ended_map = await capitalized_ended_projects(session, company_id, start_date, end_date)
    buckets = _group_official_buckets(
        all_items, credit_map, start_date=start_date, end_date=end_date, ended_map=ended_map
    )
    if not buckets:
        raise ValueError("所选期间内没有研发费用归集明细，无法生成官方辅助账")

    project_rows = (
        await session.execute(select(RdProject).where(RdProject.company_id == company_id))
    ).scalars().all()
    project_map = {p.id: p for p in project_rows}

    years = sorted({year for (_pid, _stage, year) in buckets})
    wb = Workbook()

    # 汇总表（按所覆盖年度每年一张）
    for idx, year in enumerate(years):
        y_start = max(start_date, date(year, 1, 1))
        y_end = min(end_date, date(year, 12, 31))
        summary = await build_deduction_summary(session, company_id, user_id, y_start, y_end)
        if not summary["companyName"] and company_name:
            summary["companyName"] = company_name
        ws = wb.active if idx == 0 else wb.create_sheet()
        _build_official_summary_sheet(ws, summary=summary, year=year)

    # 明细辅助账（项目 × 支出阶段 × 年度）
    for (proj_id, stage, year), bucket in buckets.items():
        y_start = max(start_date, date(year, 1, 1))
        y_end = min(end_date, date(year, 12, 31))
        proj = project_map.get(proj_id)
        completion = project_completion(proj, stage, y_end, ended_map) if proj else "未结束"
        _build_official_detail_sheet(
            wb,
            project_code=bucket["projectCode"],
            project_name=bucket["projectName"],
            completion=completion,
            stage=stage,
            year=year,
            year_start=y_start,
            year_end=y_end,
            company_name=company_name,
            bucket=bucket,
        )

    _build_official_notes_sheet(wb)
    name_part = _safe_filename_part(company_name) or "账套"
    filename = f"研发支出辅助账_{name_part}_{start_date.strftime('%Y%m%d')}_{end_date.strftime('%Y%m%d')}.xlsx"
    return wb, filename


# ---------------------------------------------------------------- 审计底稿


async def _load_posted_unallocated(
    session: AsyncSession,
    company_id: str,
    start_date: date,
    end_date: date,
) -> list[dict[str, Any]]:
    """已过账但未归集的 4301 借方行（与 unallocated_rd_lines 口径一致，只看标准/暂估凭证借方）。"""
    rows = (
        await session.execute(
            select(JournalLine, JournalEntry)
            .join(JournalEntry, JournalEntry.id == JournalLine.journal_entry_id)
            .outerjoin(RdJournalLineDetail, RdJournalLineDetail.journal_line_id == JournalLine.id)
            .where(
                JournalLine.company_id == company_id,
                JournalLine.direction == "debit",
                JournalLine.account_code.startswith("4301"),
                JournalEntry.company_id == company_id,
                JournalEntry.status == "posted",
                JournalEntry.entry_type.in_(("standard", "accrual")),
                JournalEntry.occurred_on >= start_date,
                JournalEntry.occurred_on <= end_date,
                RdJournalLineDetail.journal_line_id.is_(None),
            )
            .order_by(JournalEntry.occurred_on, JournalEntry.voucher_no, JournalLine.line_no)
        )
    ).all()
    return [
        {
            "date": entry.occurred_on,
            "voucherNo": entry.voucher_no or "",
            "summary": entry.summary or "",
            "accountCode": line.account_code,
            "accountName": line.account_name,
            "amount": money(line.amount),
            "stage": "capitalized" if str(line.account_code or "").startswith("4301002") else "expensed",
        }
        for line, entry in rows
    ]


def _evidence_maps(
    documents: list[RdEvidenceDocument],
) -> tuple[dict[str, list[str]], dict[tuple[str, str], list[str]]]:
    entry_refs: dict[str, list[str]] = defaultdict(list)
    project_type_refs: dict[tuple[str, str], list[str]] = defaultdict(list)
    for document in documents:
        ref = (
            document.reference_no
            or (document.file_url or "").rsplit("/", 1)[-1]
            or _EVIDENCE_TYPE_LABELS.get(document.document_type, "其他证据")
        )
        if document.journal_entry_id:
            entry_refs[document.journal_entry_id].append(ref)
        project_type_refs[(document.project_id, document.document_type)].append(ref)
    return entry_refs, project_type_refs


def _audit_attachment(
    entry_id: str,
    project_ids: list[str],
    expense_type: str,
    entry_refs: dict[str, list[str]],
    project_type_refs: dict[tuple[str, str], list[str]],
) -> str:
    refs = list(entry_refs.get(entry_id, []))
    if not refs:
        wanted = _EVIDENCE_BY_EXPENSE_TYPE.get(expense_type, "invoice")
        for project_id in project_ids:
            refs.extend(project_type_refs.get((project_id, wanted), []))
    return "、".join(dict.fromkeys(refs))[:120]


def _audit_sheet_head(ws, *, title: str, company_name: str, period_label: str) -> None:
    ws.cell(row=1, column=1, value=title).font = _TITLE_FONT
    ws.cell(row=1, column=6, value="索引：").font = _META_FONT
    ws.cell(row=2, column=6, value="页次：").font = _META_FONT
    ws.cell(row=3, column=1, value=f"被审计单位：{company_name}").font = _META_FONT
    ws.cell(row=3, column=5, value=f"编制时间：{date.today().isoformat()}").font = _META_FONT
    ws.cell(row=4, column=1, value=period_label).font = _META_FONT
    ws.cell(row=4, column=5, value="复核人：").font = _META_FONT


def _conclusion_row(ws, row: int, text: str, last_col: int) -> None:
    cell = ws.cell(row=row, column=1, value=text)
    cell.font = _META_FONT
    cell.alignment = Alignment(horizontal="left", vertical="top", wrap_text=True)
    ws.merge_cells(start_row=row, start_column=1, end_row=row, end_column=last_col)


def _account_name_for(expense_type: str, items: list[dict[str, Any]]) -> str:
    """检查表「对应科目」：优先取该类明细行实际科目名，缺省用映射表。"""
    for item in items:
        if item.get("accountName"):
            return item["accountName"]
    return RD_ACCOUNT_NAMES.get(expense_type, "")


async def build_audit_papers_workbook(
    session: AsyncSession,
    *,
    company_id: str,
    user_id: str,
    start_date: date,
    end_date: date,
    company_name: str,
) -> tuple[Workbook, str]:
    """研发费用审计底稿：汇总审定表 + 按费用类别审定表/科目检查表 + 待归集凭证检查表。"""
    await ensure_tenant(session, company_id, user_id)
    period_label = f"审计时段：{start_date.isoformat()} 至 {end_date.isoformat()}"
    items, _credit_map = await load_live_rd_rows(session, company_id, start_date, end_date)
    gl_net_by_year = await gl_rd_net(session, company_id, start_date, end_date, by_year=True)
    capitalized_net_by_year = await gl_rd_net(
        session, company_id, start_date, end_date, account_prefix="4301002", by_year=True
    )
    assert isinstance(gl_net_by_year, dict) and isinstance(capitalized_net_by_year, dict)
    unallocated = await _load_posted_unallocated(session, company_id, start_date, end_date)
    documents = (
        await session.execute(select(RdEvidenceDocument).where(RdEvidenceDocument.company_id == company_id))
    ).scalars().all()
    entry_refs, project_type_refs = _evidence_maps(list(documents))
    years = sorted(
        {item["date"].year for item in items}
        | set(gl_net_by_year)
        | {row["date"].year for row in unallocated}
    )

    wb = Workbook()

    # ---- Sheet 1 汇总审定表 ----
    ws = wb.active
    ws.title = "研发费用汇总审定表"
    _audit_sheet_head(ws, title="研发费用汇总审定表", company_name=company_name, period_label=period_label)
    headers = ["年度", "账面金额（总账4301净额）", "归集金额（辅助账合计）", "差异", "待归集凭证笔数"]
    ws.append(headers)
    _style_header_row(ws, 5, len(headers))
    ledger_by_year: dict[int, Decimal] = defaultdict(lambda: ZERO)
    for item in items:
        ledger_by_year[item["date"].year] += item["rdAmount"]
    unalloc_count_by_year: dict[int, int] = defaultdict(int)
    for row in unallocated:
        unalloc_count_by_year[row["date"].year] += 1
    sums = [ZERO, ZERO, ZERO]
    for year in years:
        gl_total = money(gl_net_by_year.get(year, ZERO))
        ledger_total = money(ledger_by_year.get(year, ZERO))
        difference = gl_total - ledger_total
        sums[0] += gl_total
        sums[1] += ledger_total
        sums[2] += difference
        ws.append(
            [
                f"{year}年",
                _cell_money(gl_total),
                _cell_money(ledger_total),
                _cell_money(difference),
                unalloc_count_by_year.get(year, 0),
            ]
        )
    ws.append(
        [
            "合计",
            _cell_money(sums[0]),
            _cell_money(sums[1]),
            _cell_money(sums[2]),
            sum(unalloc_count_by_year.values()),
        ]
    )
    _style_body(ws, 6, ws.max_row, len(headers), {2, 3, 4})
    note_row = ws.max_row + 2
    capitalized_total = sum(capitalized_net_by_year.values(), ZERO)
    capitalized_unalloc = sum((row["amount"] for row in unallocated if row["stage"] == "capitalized"), ZERO)
    if capitalized_unalloc != ZERO:
        _conclusion_row(
            ws,
            note_row,
            f"注：存在待归集研发支出-资本化支出（4301002）{capitalized_unalloc} 元，尚未归集到研发项目，未纳入研发费用归集与加计扣除申报范围。",
            len(headers),
        )
        note_row += 1
    elif capitalized_total != ZERO:
        _conclusion_row(
            ws,
            note_row,
            f"注：账套存在研发支出-资本化支出（4301002）净额 {capitalized_total} 元，需在形成自研无形资产年度进入加计扣除汇总表。",
            len(headers),
        )
        note_row += 1
    _conclusion_row(
        ws,
        note_row,
        "审计说明：账面金额取总账 4301 系列借贷净额（已排除期末损益结转与无形资产资本化结转凭证）；归集金额取活动凭证研发明细（被冲销凭证与冲销凭证不重复列示）。",
        len(headers),
    )
    _set_widths(ws, [12, 24, 24, 14, 16])

    # ---- 按费用类别：审定表 + 检查表 ----
    type_rows: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for item in items:
        type_rows[item["expenseType"]].append(item)

    for expense_type in (item["value"] for item in RD_EXPENSE_TYPES):
        type_items = type_rows.get(expense_type, [])
        if not type_items:
            continue
        label = _TYPE_LABELS[expense_type]
        account_name = _account_name_for(expense_type, type_items)

        # 审定表
        ws = wb.create_sheet(f"{label}审定表")
        _audit_sheet_head(ws, title=f"研发费用－{label}审定表", company_name=company_name, period_label=period_label)
        ws.append(["年度", "账面金额", "审定数"])
        _style_header_row(ws, 5, 3)
        by_year: dict[int, dict[str, Decimal]] = defaultdict(lambda: {"original": ZERO, "rd": ZERO})
        by_year_project: dict[int, dict[str, Decimal]] = defaultdict(lambda: defaultdict(lambda: ZERO))
        project_names: dict[str, str] = {}
        for item in type_items:
            year = item["date"].year
            by_year[year]["original"] += item["originalAmount"]
            by_year[year]["rd"] += item["rdAmount"]
            by_year_project[year][item["projectCode"]] += item["rdAmount"]
            project_names[item["projectCode"]] = item["projectName"]
        totals = {"original": ZERO, "rd": ZERO}
        for year in sorted(by_year):
            totals["original"] += by_year[year]["original"]
            totals["rd"] += by_year[year]["rd"]
            ws.append([f"{year}年", _cell_money(by_year[year]["original"]), _cell_money(by_year[year]["rd"])])
        ws.append(["合计", _cell_money(totals["original"]), _cell_money(totals["rd"])])
        _style_body(ws, 6, ws.max_row, 3, {2, 3})
        detail_start = ws.max_row + 2
        ws.cell(row=detail_start, column=1, value="　各年明细汇总如下：").font = _META_FONT
        ws.append(["年度", "项目编号", "项目名称", "汇总金额"])
        _style_header_row(ws, detail_start + 1, 4)
        for year in sorted(by_year_project):
            for code in sorted(by_year_project[year]):
                ws.append([f"{year}年", code, project_names[code], _cell_money(by_year_project[year][code])])
        _style_body(ws, detail_start + 2, ws.max_row, 4, {4})
        adjust_start = ws.max_row + 2
        ws.cell(row=adjust_start, column=1, value="调整分录还原情况（由审计人员根据调整情况填列）").font = _META_FONT
        ws.append(["年度", "原核算科目", "金额", "调整分录：借", "调整分录：贷", "备注"])
        _style_header_row(ws, adjust_start + 1, 6)
        for _ in range(3):
            ws.append([None] * 6)
        _style_body(ws, adjust_start + 2, adjust_start + 4, 6, set())
        _conclusion_row(
            ws,
            ws.max_row + 2,
            f"审计结论：经审计，所归集{label}数据与企业账面及辅助账核对，审定金额 {totals['rd']} 元。",
            6,
        )
        _set_widths(ws, [14, 18, 34, 16, 16, 16])

        # 科目检查表（按年度）
        for year in sorted({item["date"].year for item in type_items}):
            year_items = [item for item in type_items if item["date"].year == year]
            ws = wb.create_sheet(f"{year}检查表-{label}")
            _audit_sheet_head(ws, title="科目检查情况表", company_name=company_name, period_label=f"审计时间：{year}年")
            ws.cell(row=5, column=1, value=f"测试项目：研发支出－{label}").font = _META_FONT
            ws.cell(row=6, column=1, value="样本选取标准与规模：取得该年度全部研发费用凭证，逐笔核对").font = _META_FONT
            ws.cell(row=7, column=1, value="实施：将各项目辅助账明细按凭证反透视汇总，与账面金额核对并复核各项目分摊金额").font = _META_FONT
            year_projects = sorted({item["projectCode"] for item in year_items})
            headers = ["日期", "凭证字号", "摘要", "账面金额", "对应科目", "附件", "确认的研发费用金额"]
            headers += [f"{code}确认金额" for code in year_projects]
            headers += ["验证", "账上项目名称"]
            ws.append(headers)
            _style_header_row(ws, 8, len(headers))
            voucher_rows: dict[str, dict[str, Any]] = {}
            for item in year_items:
                row = voucher_rows.setdefault(
                    item["entryId"],
                    {
                        "date": item["date"],
                        "voucherNo": item["voucherNo"],
                        "summary": item["summary"],
                        "original": ZERO,
                        "rd": ZERO,
                        "projects": defaultdict(lambda: ZERO),
                        "projectNames": [],
                    },
                )
                row["original"] += item["originalAmount"]
                row["rd"] += item["rdAmount"]
                row["projects"][item["projectCode"]] += item["rdAmount"]
                row["projectNames"].append(item["projectName"])
            total_original, total_rd = ZERO, ZERO
            for entry_id, row in voucher_rows.items():
                project_ids = sorted(row["projects"])
                total_original += row["original"]
                total_rd += row["rd"]
                verify = row["original"] - row["rd"]
                ws.append(
                    [
                        str(row["date"]),
                        row["voucherNo"],
                        row["summary"],
                        _cell_money(row["original"]),
                        account_name,
                        _audit_attachment(entry_id, project_ids, expense_type, entry_refs, project_type_refs),
                        _cell_money(row["rd"]),
                        *[_cell_money(row["projects"][code]) for code in year_projects],
                        _cell_money(verify),
                        "、".join(dict.fromkeys(row["projectNames"])),
                    ]
                )
            ws.append(
                [
                    "合计",
                    None,
                    None,
                    _cell_money(total_original),
                    account_name,
                    None,
                    _cell_money(total_rd),
                    *[_cell_money(sum((row["projects"][code] for row in voucher_rows.values()), ZERO)) for code in year_projects],
                    _cell_money(total_original - total_rd),
                    None,
                ]
            )
            _style_body(ws, 9, ws.max_row, len(headers), {4} | set(range(7, 9 + len(year_projects))))
            for cell in ws[ws.max_row][: len(headers)]:
                cell.font = _HEADER_FONT
            _conclusion_row(
                ws,
                ws.max_row + 2,
                f"审计结论：经审计，{year}年{label}确认金额合计 {total_rd} 元，各项目分摊核对无误。",
                len(headers),
            )
            _set_widths(ws, [12, 10, 26, 13, 22, 18, 16] + [12] * len(year_projects) + [10, 26])

    # ---- 待归集凭证检查表 ----
    if unallocated:
        ws = wb.create_sheet("待归集凭证检查表")
        _audit_sheet_head(ws, title="待归集凭证检查表", company_name=company_name, period_label=period_label)
        headers = ["日期", "凭证字号", "摘要", "科目编码", "科目名称", "金额", "说明"]
        ws.append(headers)
        _style_header_row(ws, 5, len(headers))
        total = ZERO
        for row in unallocated:
            total += row["amount"]
            note = "资本化支出尚未归集到研发项目" if row["stage"] == "capitalized" else "研发费用行尚未归集到项目"
            ws.append(
                [
                    str(row["date"]),
                    row["voucherNo"],
                    row["summary"],
                    row["accountCode"],
                    row["accountName"],
                    _cell_money(row["amount"]),
                    note,
                ]
            )
        ws.append(["合计", None, None, None, None, _cell_money(total), None])
        _style_body(ws, 6, ws.max_row, len(headers), {6})
        _conclusion_row(
            ws,
            ws.max_row + 2,
            "审计结论：以上凭证研发支出行尚未归集到研发项目，需补充归集后再纳入辅助账与加计扣除申报范围。",
            len(headers),
        )
        _set_widths(ws, [12, 10, 30, 14, 26, 13, 30])

    name_part = _safe_filename_part(company_name) or "账套"
    filename = f"研发费用审计底稿_{name_part}_{start_date.strftime('%Y%m%d')}_{end_date.strftime('%Y%m%d')}.xlsx"
    return wb, filename
