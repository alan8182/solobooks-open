# Copyright (c) 2026 芥子星辰（杭州）智能科技有限公司
# Licensed under the SoloBooks License v2.0.

"""官方「研发支出辅助账」12 列多项目导出 + 研发费用审计底稿导出（openpyxl）。

两个 build_* 函数都返回 (Workbook, filename)，不落盘；路由层负责 BytesIO +
StreamingResponse（照 routers/asset.py 的导出模式）。

口径（与「填写说明」sheet 保持一致）：
- 只列**活动凭证**：status='posted' 且 entry_type != 'reversal' 的借方研发明细行。
  被冲销原凭证（reversed）与冲销凭证都不出现——净额与总账 4301 勾稽一致，
  符合「唯一活凭证」不变量。
- 一张凭证在同一项目下多条同类明细（工资计提的工资/社保/公积金）合并为一行。
- 「合计」列一律按分项之和重算（Decimal 两位小数，只在写单元格时转 float）。
- 折旧费用 / 无形资产摊销按凭证贷方科目拆列：1602→折旧、1702→摊销
  （折旧与摊销引擎的凭证贷方唯一；手工混合凭证按金额配对，兜底折旧）。
- design + testing 合并为官方「新产品设计费等」列。
- 委托境内 / 委托境外按 rd_journal_line_details.is_overseas 拆列。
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
from services.rd_service import RD_EXPENSE_TYPES

_MONEY_FMT = "#,##0.00"
_THIN = Side(style="thin", color="B9C4D2")
_BORDER = Border(left=_THIN, right=_THIN, top=_THIN, bottom=_THIN)
_TITLE_FONT = Font(bold=True, size=14)
_META_FONT = Font(size=11)
_HEADER_FONT = Font(bold=True, size=11)
_HEADER_FILL = PatternFill("solid", fgColor="EAF1FB")

# 官方 12 列（E-L 的分项列键，顺序即列序）
OFFICIAL_HEADERS = [
    "日期", "号数", "摘要", "合计", "人员人工费用", "直接投入费用", "折旧费用",
    "无形资产摊销", "新产品设计费等", "其他相关费用",
    "委托境内机构或个人进行研发活动所发生的费用", "委托境外机构进行研发活动所发生的费用",
]
TYPE_COL_KEYS = [
    "personnel", "direct_input", "depreciation", "amortization",
    "design", "other", "outsourced_domestic", "outsourced_overseas",
]
# design/testing 在官方样式合并为「新产品设计费等」一列
_COL_KEY_BY_EXPENSE_TYPE = {
    "personnel": "personnel",
    "direct_input": "direct_input",
    "depreciation_amortization": None,  # 行级按贷方科目拆 depreciation / amortization
    "design": "design",
    "testing": "design",
    "other": "other",
    "outsourced": None,  # 行级按 is_overseas 拆 outsourced_domestic / outsourced_overseas
}
_DEPRECIATION_ACCOUNT = "1602"
_AMORTIZATION_ACCOUNT = "1702"

_TYPE_LABELS = {item["value"]: item["label"] for item in RD_EXPENSE_TYPES}
_EVIDENCE_TYPE_LABELS = {
    "initiation": "立项资料", "invoice": "发票", "receipt": "收据", "contract": "合同",
    "timesheet": "工时表", "material_issue": "领料单", "usage_log": "使用记录",
    "acceptance": "验收资料", "other": "其他证据",
}
# 项目级证据兜底映射：费用类别 → 最相关的证据类型
_EVIDENCE_BY_EXPENSE_TYPE = {
    "personnel": "timesheet",
    "direct_input": "material_issue",
    "outsourced": "contract",
}


def _safe_filename_part(text: str) -> str:
    return re.sub(r'[\\/:*?"<>|\s]+', "", str(text or ""))


def _safe_sheet_name(code: str, year: int) -> str:
    cleaned = re.sub(r'[:\\/?*\[\]]', "-", f"{code}（{year}年）")
    return (cleaned or "RD")[:31]


def _cell_money(value: Decimal | int | str | None) -> float:
    return float(money(value if value is not None else ZERO))


# ---------------------------------------------------------------- 数据装载


async def _load_live_rd_rows(
    session: AsyncSession,
    company_id: str,
    start_date: date,
    end_date: date,
    project_id: str | None = None,
) -> tuple[list[dict[str, Any]], dict[str, list[tuple[str, Decimal]]]]:
    """活动凭证的研发明细行（posted 且非冲销、借方带 rdDetail），附凭证贷方科目信息。

    credit_map: entry_id -> [(贷方科目码, 金额)]，用于折旧/摊销拆列。
    """
    query = (
        select(RdJournalLineDetail, RdProject, JournalLine, JournalEntry)
        .join(RdProject, RdProject.id == RdJournalLineDetail.project_id)
        .join(JournalLine, JournalLine.id == RdJournalLineDetail.journal_line_id)
        .join(JournalEntry, JournalEntry.id == JournalLine.journal_entry_id)
        .where(
            RdJournalLineDetail.company_id == company_id,
            JournalEntry.status == "posted",
            JournalEntry.entry_type != "reversal",
            JournalLine.direction == "debit",
            JournalEntry.occurred_on >= start_date,
            JournalEntry.occurred_on <= end_date,
        )
        .order_by(JournalEntry.occurred_on, JournalEntry.voucher_no, JournalLine.line_no)
    )
    if project_id:
        query = query.where(RdJournalLineDetail.project_id == project_id)
    rows = (await session.execute(query)).all()

    entry_ids = {entry.id for _, _, _, entry in rows}
    credit_map: dict[str, list[tuple[str, Decimal]]] = defaultdict(list)
    if entry_ids:
        credit_rows = (await session.execute(
            select(JournalLine.journal_entry_id, JournalLine.account_code, JournalLine.amount)
            .where(
                JournalLine.journal_entry_id.in_(entry_ids),
                JournalLine.direction == "credit",
            )
        )).all()
        for entry_id, account_code, amount in credit_rows:
            credit_map[entry_id].append((account_code, amount))

    items: list[dict[str, Any]] = []
    for detail, project, line, entry in rows:
        items.append({
            "entryId": entry.id,
            "date": entry.occurred_on,
            "voucherNo": entry.voucher_no or "",
            "summary": entry.summary or "",
            "projectId": project.id,
            "projectCode": project.code,
            "projectName": project.name,
            "expenseType": detail.expense_type,
            "isOverseas": bool(detail.is_overseas),
            "rdAmount": money(detail.rd_amount),
            "originalAmount": money(detail.original_amount),
            "accountCode": line.account_code,
            "accountName": line.account_name,
        })
    return items, credit_map


def _official_col_key(item: dict[str, Any], credit_map: dict[str, list[tuple[str, Decimal]]]) -> str:
    """研发明细行 → 官方 12 列的分项列键。"""
    col_key = _COL_KEY_BY_EXPENSE_TYPE[item["expenseType"]]
    if col_key:
        return col_key
    if item["expenseType"] == "outsourced":
        return "outsourced_overseas" if item["isOverseas"] else "outsourced_domestic"
    # 折旧与摊销：按凭证贷方科目拆（两引擎凭证贷方唯一；混合凭证按金额配对，兜底折旧）
    credits = credit_map.get(item["entryId"], [])
    dep_amounts = [amount for code, amount in credits if code == _DEPRECIATION_ACCOUNT]
    amort_amounts = [amount for code, amount in credits if code == _AMORTIZATION_ACCOUNT]
    if not amort_amounts:
        return "depreciation"
    if not dep_amounts:
        return "amortization"
    if any(money(amount) == item["rdAmount"] for amount in amort_amounts):
        return "amortization"
    return "depreciation"


def _group_official_rows(
    items: list[dict[str, Any]],
    credit_map: dict[str, list[tuple[str, Decimal]]],
) -> dict[tuple[str, int], dict[str, Any]]:
    """按（项目, 年度）聚合，凭证内同项目多行合并；行内按分项列求和。"""
    buckets: dict[tuple[str, int], dict[str, Any]] = {}
    for item in items:
        year = item["date"].year
        bucket = buckets.setdefault((item["projectId"], year), {
            "projectCode": item["projectCode"],
            "projectName": item["projectName"],
            "rows": {},
        })
        row = bucket["rows"].setdefault(item["entryId"], {
            "date": item["date"],
            "voucherNo": item["voucherNo"],
            "summary": item["summary"],
            "amounts": {key: ZERO for key in TYPE_COL_KEYS},
        })
        row["amounts"][_official_col_key(item, credit_map)] += item["rdAmount"]
    for bucket in buckets.values():
        bucket["rows"] = sorted(bucket["rows"].values(), key=lambda r: (r["date"], r["voucherNo"]))
    return dict(sorted(buckets.items(), key=lambda kv: (kv[1]["projectCode"], kv[0][1])))


# ---------------------------------------------------------------- 样式工具


def _merge_title(ws, row: int, last_col: int, text: str, *, font: Font | None = None) -> None:
    ws.cell(row=row, column=1, value=text).font = font or _TITLE_FONT
    ws.cell(row=row, column=1).alignment = Alignment(horizontal="left", vertical="center")
    if last_col > 1:
        ws.merge_cells(start_row=row, start_column=1, end_row=row, end_column=last_col)


def _style_header_row(ws, row: int, last_col: int) -> None:
    for cell in ws[row][:last_col]:
        cell.font = _HEADER_FONT
        cell.fill = _HEADER_FILL
        cell.border = _BORDER
        cell.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)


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


# ---------------------------------------------------------------- 官方 12 列辅助账


def _build_official_sheet(
    wb: Workbook,
    *,
    project_code: str,
    project_name: str,
    year: int,
    company_name: str,
    rows: list[dict[str, Any]],
) -> None:
    ws = wb.create_sheet(_safe_sheet_name(project_code, year))
    last_col = len(OFFICIAL_HEADERS)
    _merge_title(ws, 1, last_col, f"研发支出辅助账　{project_code}（{year}年）　{project_name}")
    _merge_title(
        ws, 2, last_col,
        f"纳税人名称：{company_name}　　金额单位：元　　属期：{year}",
        font=_META_FONT,
    )
    ws.append(OFFICIAL_HEADERS)
    header_row = 3
    _style_header_row(ws, header_row, last_col)

    totals = {key: ZERO for key in TYPE_COL_KEYS}
    for row in rows:
        amounts = row["amounts"]
        line_total = sum((amounts[key] for key in TYPE_COL_KEYS), ZERO)
        for key in TYPE_COL_KEYS:
            totals[key] += amounts[key]
        ws.append([
            str(row["date"]), row["voucherNo"], row["summary"], _cell_money(line_total),
            # 分项为零的列留空（留空视为 0，与官方模板口径一致）
            *[_cell_money(amounts[key]) if amounts[key] != ZERO else None for key in TYPE_COL_KEYS],
        ])
    grand_total = sum((totals[key] for key in TYPE_COL_KEYS), ZERO)
    ws.append([
        "合计金额", None, None, _cell_money(grand_total),
        *[_cell_money(totals[key]) if totals[key] != ZERO else None for key in TYPE_COL_KEYS],
    ])
    total_row = ws.max_row
    _style_body(ws, header_row + 1, total_row, last_col, set(range(4, last_col + 1)))
    for cell in ws[total_row][:last_col]:
        cell.font = _HEADER_FONT
    ws.merge_cells(start_row=total_row, start_column=1, end_row=total_row, end_column=3)
    ws.cell(row=total_row + 2, column=1, value="会计主管：　　　　　　　制表人：　　　　　　　制表日期：").font = _META_FONT
    _set_widths(ws, [12, 10, 28, 13, 13, 13, 11, 12, 13, 12, 18, 18])
    ws.freeze_panes = "A4"


def _build_official_summary_sheet(
    wb: Workbook,
    *,
    company_name: str,
    buckets: dict[tuple[str, int], dict[str, Any]],
) -> None:
    ws = wb.active
    ws.title = "项目汇总"
    _merge_title(ws, 1, 4, "研发支出辅助账　项目汇总（本表用于登记项目编号与项目名称）")
    _merge_title(ws, 2, 4, f"纳税人名称：{company_name}　　金额单位：元", font=_META_FONT)
    ws.append(["项目编号", "项目名称", "年度", "备注"])
    _style_header_row(ws, 3, 4)
    for (_project_id, year), bucket in buckets.items():
        ws.append([bucket["projectCode"], bucket["projectName"], year, None])
    _style_body(ws, 4, ws.max_row, 4, set())
    _set_widths(ws, [16, 40, 10, 20])


def _build_official_notes_sheet(wb: Workbook) -> None:
    ws = wb.create_sheet("填写说明")
    lines = [
        "研发支出辅助账　填写说明",
        "",
        "一、文件说明",
        "1. 本文件由 SoloBooks 依据账内研发归集明细自动生成：一个研发项目一个工作表（表名形如「RD01（2023年）」），另附「项目汇总」。",
        "2. 明细行来自已过账的研发费用凭证；冲销口径与总账一致——被冲销凭证与冲销凭证不重复列示，重记后的凭证正常列示。",
        "",
        "二、表结构（每个项目 sheet）",
        "第1行：表标题（项目编号/年度/项目名称）；第2行：纳税人名称/金额单位/属期；第3行：表头；第4行起：逐笔凭证明细；行末为「合计金额」行与签字行。",
        "",
        "三、口径说明",
        "1. 「合计」列＝该行各费用分项之和，由系统按两位小数重算，与分项精确勾稽。",
        "2. 「新产品设计费等」合并列示设计费与试验费（官方样式口径）。",
        "3. 「折旧费用」「无形资产摊销」按凭证贷方科目（累计折旧/累计摊销）自动拆列。",
        "4. 「委托境内/委托境外」按研发归集明细上的境外标志拆列；委托境外研发费用另受「不超过境内符合条件研发费用×2/3」限额约束（财税〔2015〕119号等）。",
        "",
        "四、政策依据",
        "财税〔2015〕119号、国家税务总局公告2017年第40号、财政部 税务总局 科技部公告2021年第13号等。",
    ]
    section_markers = {"一、文件说明", "二、表结构（每个项目 sheet）", "三、口径说明", "四、政策依据"}
    for index, text in enumerate(lines, start=1):
        cell = ws.cell(row=index, column=1, value=text)
        cell.alignment = Alignment(horizontal="left", vertical="top", wrap_text=True)
        if index == 1:
            cell.font = _TITLE_FONT
        elif text in section_markers:
            cell.font = _HEADER_FONT
    ws.column_dimensions["A"].width = 110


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
    """官方 12 列多项目辅助账：项目汇总 + 每项目×年度一个 sheet + 填写说明。"""
    await ensure_tenant(session, company_id, user_id)
    items, credit_map = await _load_live_rd_rows(session, company_id, start_date, end_date, project_id)
    if not items:
        raise ValueError("所选期间内没有研发费用归集明细，无法生成官方辅助账")
    buckets = _group_official_rows(items, credit_map)

    wb = Workbook()
    _build_official_summary_sheet(wb, company_name=company_name, buckets=buckets)
    for (_bucket_project_id, year), bucket in buckets.items():
        _build_official_sheet(
            wb,
            project_code=bucket["projectCode"],
            project_name=bucket["projectName"],
            year=year,
            company_name=company_name,
            rows=bucket["rows"],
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
    """已过账但未归集的 4301 借方行（审计底稿用：只看账内已过账口径）。

    4301002 资本化行按设计不挂项目（资产性质），不在「待归集」口径内——
    它在汇总审定表的资本化提示里单独亮出。
    """
    rows = (
        await session.execute(
            select(JournalLine, JournalEntry)
            .join(JournalEntry, JournalEntry.id == JournalLine.journal_entry_id)
            .outerjoin(RdJournalLineDetail, RdJournalLineDetail.journal_line_id == JournalLine.id)
            .where(
                JournalLine.company_id == company_id,
                JournalLine.direction == "debit",
                JournalLine.account_code.startswith("4301"),
                ~JournalLine.account_code.startswith("4301002"),
                JournalEntry.company_id == company_id,
                JournalEntry.status == "posted",
                JournalEntry.entry_type != "reversal",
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
        }
        for line, entry in rows
    ]


async def _load_gl_net_by_year(
    session: AsyncSession,
    company_id: str,
    start_date: date,
    end_date: date,
    *,
    account_prefix: str = "4301",
) -> dict[int, Decimal]:
    """总账借方净额（posted + reversed），与 rd_reconciliation_summary 的 GL 口径一致。"""
    rows = (await session.execute(
        select(JournalEntry.occurred_on, JournalLine.direction, JournalLine.amount)
        .join(JournalEntry, JournalEntry.id == JournalLine.journal_entry_id)
        .where(
            JournalEntry.company_id == company_id,
            JournalEntry.status.in_(("posted", "reversed")),
            JournalEntry.occurred_on >= start_date,
            JournalEntry.occurred_on <= end_date,
            JournalLine.account_code.startswith(account_prefix),
        )
    )).all()
    net_by_year: dict[int, Decimal] = defaultdict(lambda: ZERO)
    for occurred_on, direction, amount in rows:
        delta = money(amount) if direction == "debit" else -money(amount)
        net_by_year[occurred_on.year] += delta
    return dict(net_by_year)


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
    items, _credit_map = await _load_live_rd_rows(session, company_id, start_date, end_date)
    gl_net_by_year = await _load_gl_net_by_year(session, company_id, start_date, end_date)
    capitalized_net_by_year = await _load_gl_net_by_year(
        session, company_id, start_date, end_date, account_prefix="4301002"
    )
    unallocated = await _load_posted_unallocated(session, company_id, start_date, end_date)
    documents = (await session.execute(
        select(RdEvidenceDocument).where(RdEvidenceDocument.company_id == company_id)
    )).scalars().all()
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
        ws.append([f"{year}年", _cell_money(gl_total), _cell_money(ledger_total), _cell_money(difference), unalloc_count_by_year.get(year, 0)])
    ws.append(["合计", _cell_money(sums[0]), _cell_money(sums[1]), _cell_money(sums[2]), sum(unalloc_count_by_year.values())])
    _style_body(ws, 6, ws.max_row, len(headers), {2, 3, 4})
    note_row = ws.max_row + 2
    capitalized_total = sum(capitalized_net_by_year.values(), ZERO)
    if capitalized_total != ZERO:
        _conclusion_row(
            ws, note_row,
            f"注：账套存在研发支出-资本化支出（4301002）净额 {capitalized_total} 元，未纳入研发费用归集与加计扣除申报范围；"
            "如有高新技术企业申报需求需另行归集。",
            len(headers),
        )
        note_row += 1
    _conclusion_row(
        ws, note_row,
        "审计说明：账面金额取总账 4301 系列借贷净额（与系统勾稽口径一致）；归集金额取活动凭证研发明细（被冲销凭证与冲销凭证不重复列示）。",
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
            ws, ws.max_row + 2,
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
                row = voucher_rows.setdefault(item["entryId"], {
                    "date": item["date"], "voucherNo": item["voucherNo"], "summary": item["summary"],
                    "original": ZERO, "rd": ZERO,
                    "projects": defaultdict(lambda: ZERO), "projectNames": [],
                })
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
                ws.append([
                    str(row["date"]), row["voucherNo"], row["summary"],
                    _cell_money(row["original"]), account_name,
                    _audit_attachment(entry_id, project_ids, expense_type, entry_refs, project_type_refs),
                    _cell_money(row["rd"]),
                    *[_cell_money(row["projects"][code]) for code in year_projects],
                    _cell_money(verify),
                    "、".join(dict.fromkeys(row["projectNames"])),
                ])
            ws.append([
                "合计", None, None, _cell_money(total_original), account_name, None,
                _cell_money(total_rd),
                *[_cell_money(sum((row["projects"][code] for row in voucher_rows.values()), ZERO)) for code in year_projects],
                _cell_money(total_original - total_rd), None,
            ])
            _style_body(ws, 9, ws.max_row, len(headers), {4} | set(range(7, 9 + len(year_projects))))
            for cell in ws[ws.max_row][:len(headers)]:
                cell.font = _HEADER_FONT
            _conclusion_row(
                ws, ws.max_row + 2,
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
            ws.append([
                str(row["date"]), row["voucherNo"], row["summary"],
                row["accountCode"], row["accountName"], _cell_money(row["amount"]), "研发费用行尚未归集到项目",
            ])
        ws.append(["合计", None, None, None, None, _cell_money(total), None])
        _style_body(ws, 6, ws.max_row, len(headers), {6})
        _conclusion_row(
            ws, ws.max_row + 2,
            "审计结论：以上凭证研发费用行尚未归集到研发项目，需补充归集后再纳入辅助账与加计扣除申报范围。",
            len(headers),
        )
        _set_widths(ws, [12, 10, 30, 14, 26, 13, 30])

    name_part = _safe_filename_part(company_name) or "账套"
    filename = f"研发费用审计底稿_{name_part}_{start_date.strftime('%Y%m%d')}_{end_date.strftime('%Y%m%d')}.xlsx"
    return wb, filename
