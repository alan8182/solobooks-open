# Copyright (c) 2026 芥子星辰（杭州）智能科技有限公司
# Licensed under the SoloBooks License v2.0.

"""发票/单据跟踪的统一谓词。

`billingStatus` 同时承担银行对账（reconciled）和开票/单据结论两种语义。
本模块把「开票/单据结论」抽成独立字段 `invoiceTrackingStatus`，读取时优先新字段、
缺失时回落旧的 billingStatus；银行对账状态永远不当作开票结论。

待办（todo_service）和发票工作台（receivable/purchase_invoice_service）都必须
调用这里的谓词，避免两套口径。
"""
from __future__ import annotations

import re
from decimal import Decimal
from typing import Any, Dict, Iterable, List, Optional, Set

from config import TODO_SMALL_AMOUNT_THRESHOLD
from core.money import ZERO, money

INVOICE_TRACKING_FIELD = "invoiceTrackingStatus"
INVOICE_TRACKING_VALUES = frozenset(
    {"no_document", "no_invoice", "has_invoice", "issued", "has_receipt"}
)
# 仅收入使用的开票结论（has_receipt 只用于支出单据）
INCOME_INVOICE_STATUSES = frozenset({"no_document", "no_invoice", "has_invoice", "issued"})
DOCUMENT_STATUSES = INVOICE_TRACKING_VALUES
# 不属于增值税应税项目/境外支出的合规外部凭证（国家税务总局公告2018年第28号）
COMPLIANT_EXPENSE_DOCUMENT_KINDS = frozenset({
    "fiscal_receipt",
    "tax_payment_cert",
    "foreign_invoice",
})

# ponytail: 平台提现、银行结息、注资及往来款不属于增值税应税销售收入，静默豁免开票确认，避免误导无财务背景老板
NON_INVOICING_INCOME_CATEGORIES: Set[str] = {
    "微信支付结算",
    "支付宝结算",
    "其他平台结算",
    "平台提现结算",
    "利息收入",
    "股东投入",
    "老板投入",
    "资本公积",
    "收到退税",
    "税费返还",
    "其他应付款",
    "其他应收款",
    "往来款",
    "营业外收入",
    "政府补助",
    "捐赠收益",
    "盘盈收益",
}
NON_INVOICING_ACCOUNT_PREFIXES = ("1012", "5603", "4001", "4002", "2241", "1221")
NON_INVOICING_TITLE_RE = re.compile(r"提现到账|平台提现|银行结息|存款利息|股东投入|股东注资|退税")

# 无发票义务的支出分类：税费、罚没、银行利息/汇兑、薪酬社保、内部划转与营业外损失均不需要供应商发票。
# 银行手续费不在此列：它属于增值税应税服务，银行可开具电子发票，须提醒用户补票（≥10 元，
# 由 TODO_SMALL_AMOUNT_THRESHOLD 兜底静默小额尾差）。
TAX_PAYMENT_EXPENSE_CATEGORIES: Set[str] = {"税费缴纳", "所得税费用"}
PENALTY_EXPENSE_CATEGORIES: Set[str] = {"罚款支出", "税收滞纳金"}
NON_OPERATING_LOSS_CATEGORIES: Set[str] = {
    "营业外支出", "捐赠支出", "赞助支出", "非流动资产处置净损失", "盘亏损失",
    "坏账损失", "存货毁损报废损失", "长期债券投资损失", "长期股权投资损失", "自然灾害损失",
}
BANK_FINANCE_EXPENSE_CATEGORIES: Set[str] = {
    "利息费用", "汇兑损益", "现金折扣",
}
PAYROLL_EXPENSE_CATEGORIES: Set[str] = {"工资薪金", "工资发放", "社保公积金", "住房公积金"}
INTERNAL_TRANSFER_EXPENSE_CATEGORIES: Set[str] = {
    "股东取现", "老板取现", "微信支付结算", "支付宝结算", "其他平台结算", "平台提现结算", "往来退款",
}

_NON_INVOICE_EXPENSE_RULES = (
    (
        PENALTY_EXPENSE_CATEGORIES,
        ("5711010", "5711011"),
        "属于税务或行政罚款/滞纳金，税务机关不另开增值税发票，凭银行回单或处罚决定书留存即可，已自动豁免补票",
    ),
    (
        TAX_PAYMENT_EXPENSE_CATEGORIES,
        ("2221", "5801", "5403"),
        "属于依法缴纳税款（增值税/附加税/所得税等），凭银行扣款回单或完税证明即可入账，无需向税务局索要发票",
    ),
    (
        NON_OPERATING_LOSS_CATEGORIES,
        ("5711",),
        "属于营业外支出或公益捐赠/资产损失等非采购支出，凭银行回单或收据/批文留存即可，已自动豁免补票",
    ),
    (
        # 仅豁免利息/汇兑/现金折扣；5603002 手续费不在内，需取得银行开具的增值税发票。
        BANK_FINANCE_EXPENSE_CATEGORIES,
        ("5603001", "5603003", "5603004"),
        "属于银行借款利息/汇兑差额/现金折扣，通常凭银行结息单或回单入账，已自动豁免补票",
    ),
    (
        PAYROLL_EXPENSE_CATEGORIES,
        ("2211",),
        "属于工资发放或社保公积金缴纳，凭工资表与银行/税务扣款回单入账，无需取得供应商发票",
    ),
    (
        INTERNAL_TRANSFER_EXPENSE_CATEGORIES,
        ("1012",),
        "属于内部资金划转、往来退款或股东取现，不属于采购商品或服务支出，无需发票",
    ),
)


def _amount(value: Any) -> Decimal:
    try:
        return money(value or ZERO)
    except (TypeError, ValueError):
        return ZERO


def normalize_supplier_name(value: Any) -> str:
    """规范化供应商/对方单位文本：去首尾空白、全角括号转半角、压缩连续空格。"""
    text = str(value or "").strip()
    if not text:
        return ""
    text = text.replace("（", "(").replace("）", ")")
    return re.sub(r"\s+", " ", text).strip()


def effective_invoice_status(entry: Dict[str, Any]) -> str:
    """返回有效的开票结论；`reconciled` 只表示对账，不作为开票结论。"""
    tracking = str(entry.get(INVOICE_TRACKING_FIELD) or entry.get("invoice_tracking_status") or "").strip()
    if tracking:
        return tracking
    legacy = str(entry.get("billingStatus") or "").strip()
    return legacy if legacy in INVOICE_TRACKING_VALUES else ""


def effective_document_status(entry: Dict[str, Any]) -> str:
    """支出单据结论（含 has_receipt）；语义与 effective_invoice_status 相同。"""
    return effective_invoice_status(entry)


def has_compliant_expense_document(entry: Dict[str, Any]) -> bool:
    """支出是否已取得合规扣除凭证：发票、财政非税票据/完税证明/境外账单或有效收据结论。"""
    kind = str(entry.get("documentKind") or "").strip()
    if kind == "informal_receipt":
        return False
    status = effective_document_status(entry)
    if status in {"has_invoice", "has_receipt", "issued"}:
        return True
    if kind in COMPLIANT_EXPENSE_DOCUMENT_KINDS:
        return True
    return bool(str(entry.get("invoiceNumber") or "").strip())


def inferred_document_status(entry: Dict[str, Any]) -> str:
    """推断应随银行对账保留的开票/单据结论，避免 billingStatus=reconciled 抹掉凭证状态。"""
    status = effective_invoice_status(entry)
    if status:
        return status
    kind = str(entry.get("documentKind") or "").strip()
    source = str(entry.get("source") or "").strip()
    if kind == "informal_receipt":
        return "no_invoice"
    if kind in COMPLIANT_EXPENSE_DOCUMENT_KINDS:
        return "has_receipt"
    if source == "receipt_import":
        return "has_receipt"
    if source == "invoice_import" or entry.get("invoiceNumber"):
        return "has_invoice"
    return ""


def has_document(entry: Dict[str, Any]) -> bool:
    status = effective_document_status(entry)
    if status in {"issued", "has_invoice", "has_receipt", "no_invoice"}:
        return True
    return bool(entry.get("invoiceType") or entry.get("invoice_type") or entry.get("invoiceNumber"))


def has_invoice(entry: Dict[str, Any]) -> bool:
    status = effective_invoice_status(entry)
    if status in {"issued", "has_invoice"}:
        return True
    return bool(entry.get("invoiceType") or entry.get("invoice_type") or entry.get("invoiceNumber"))


def silent_non_invoice_income_reason(entry: Dict[str, Any]) -> Optional[str]:
    """若该笔收入属于内部资金划转/结息/注资等非开票收入，返回静默处理原因；否则返回 None。"""
    category = str(entry.get("category") or "").strip()
    account_code = str(entry.get("accountCode") or "").strip()
    title = str(entry.get("title") or entry.get("merchant") or "").strip()
    if (
        category in ("微信支付结算", "支付宝结算", "其他平台结算", "平台提现结算")
        or account_code.startswith("1012")
        or re.search(r"提现到账|平台提现", title)
    ):
        return "属于第三方支付平台提现到银行卡的内部资金划转，并非新增销售收入，已自动豁免开票确认"
    if (
        category == "利息收入"
        or account_code.startswith("5603")
        or re.search(r"银行结息|存款利息", title)
    ):
        return "属于银行存款结息收入，无需向银行开具发票，已自动静默核验"
    if category == "收回客户欠款":
        return "属于收回客户前期应收欠款，不重复确认收入，无需再确认开票"
    if (
        category in NON_INVOICING_INCOME_CATEGORIES
        or account_code.startswith(NON_INVOICING_ACCOUNT_PREFIXES)
        or NON_INVOICING_TITLE_RE.search(title)
    ):
        return "属于非经营性往来或资本金流入，不属于应税销售收入，已自动豁免开票确认"
    return None


def silent_non_invoice_expense_reason(entry: Dict[str, Any]) -> Optional[str]:
    """若该笔支出属于税费/罚款/银行利息或汇兑/薪酬社保/内部划转等无需发票事项，返回豁免原因；
    银行手续费属于增值税应税服务，不豁免，需提醒补开银行发票。"""
    category = str(entry.get("category") or "").strip()
    account_code = str(entry.get("accountCode") or "").strip()
    source_type = str(entry.get("sourceType") or "").strip()
    # 工资模块生成的凭证（计提/发放/社保公积金/个税）是法定薪酬支出，凭工资表、
    # 申报记录和银行回单入账，不存在供应商发票。不能只靠 category 判断：
    # 工资凭证统一记「人力成本」，而手工录入的临时劳务费也可能用同一分类，
    # 后者仍需要合同/发票，所以这里只豁免工资模块的来源指纹。
    if source_type.startswith("salary_"):
        return "属于工资模块生成的计提/发放/社保公积金/个税凭证，凭工资表、申报记录与银行回单入账，无需供应商发票"
    if source_type.startswith("annual_bonus_"):
        return "属于年终奖模块生成的计提/发放/个税凭证，凭年终奖发放表、申报记录与银行回单入账，无需供应商发票"
    for categories, prefixes, reason in _NON_INVOICE_EXPENSE_RULES:
        if category in categories or account_code.startswith(prefixes):
            return reason
    return None


def _excluded_entry_ids(entries: Iterable[Dict[str, Any]]) -> Set[str]:
    """冲销链、红字全额抵消、结账/期初等不参与开票/补票派生的凭证。"""
    from services.invoice_service import find_full_red_invoice_offset_entry_ids

    entry_list = list(entries)
    reversed_ids = {
        str(entry.get("reversalOf") or "")
        for entry in entry_list
        if str(entry.get("entryType") or "") == "reversal"
    } - {""}
    red_offset_ids = find_full_red_invoice_offset_entry_ids(entry_list)
    return reversed_ids | red_offset_ids


def _base_excluded(entry: Dict[str, Any], excluded_ids: Set[str]) -> bool:
    entry_id = str(entry.get("id") or "")
    if not entry_id:
        return True
    if str(entry.get("entryType") or "") in ("reversal", "opening", "closing"):
        return True
    if entry.get("isClosingTransfer"):
        return True
    return entry_id in excluded_ids


def derive_missing_document_candidates(
    entries: Iterable[Dict[str, Any]],
    linked_invoice_entry_ids: Optional[Set[str]] = None,
) -> List[Dict[str, Any]]:
    """与「补充票据」待办同口径的缺票支出。

    排除：税费/工资/银行利息/内部划转等免票支出、小额支出、已绑定有效发票的凭证、
    invoice_import/invoice_payment/receipt_import 来源，以及冲销/结账/期初。
    """
    linked_ids = linked_invoice_entry_ids or set()
    entry_list = list(entries)
    excluded_ids = _excluded_entry_ids(entry_list)
    threshold = Decimal(str(TODO_SMALL_AMOUNT_THRESHOLD))
    candidates: List[Dict[str, Any]] = []
    for entry in entry_list:
        if _base_excluded(entry, excluded_ids):
            continue
        entry_id = str(entry.get("id") or "")
        direction = str(entry.get("direction") or "")
        source = str(entry.get("source") or "")
        amount = _amount(entry.get("amount"))
        if direction != "expense":
            continue
        if source in ("invoice_import", "invoice_payment", "receipt_import"):
            continue
        if entry_id in linked_ids:
            continue
        if has_document(entry):
            continue
        if abs(amount) < threshold:
            continue
        if silent_non_invoice_expense_reason(entry):
            continue
        candidates.append(entry)
    return candidates


def derive_income_invoice_candidates(
    entries: Iterable[Dict[str, Any]],
    linked_invoice_entry_ids: Optional[Set[str]] = None,
) -> List[Dict[str, Any]]:
    """与「开票状态确认」待办同口径的待开票收入。"""
    linked_ids = linked_invoice_entry_ids or set()
    entry_list = list(entries)
    excluded_ids = _excluded_entry_ids(entry_list)
    threshold = Decimal(str(TODO_SMALL_AMOUNT_THRESHOLD))
    candidates: List[Dict[str, Any]] = []
    for entry in entry_list:
        if _base_excluded(entry, excluded_ids):
            continue
        entry_id = str(entry.get("id") or "")
        direction = str(entry.get("direction") or "")
        source = str(entry.get("source") or "")
        amount = _amount(entry.get("amount"))
        if direction != "income" or source == "invoice_payment":
            continue
        if entry_id in linked_ids:
            continue
        if has_invoice(entry):
            continue
        if effective_invoice_status(entry) == "no_invoice":
            continue
        if abs(amount) < threshold:
            continue
        if silent_non_invoice_income_reason(entry):
            continue
        candidates.append(entry)
    return candidates


def derive_linkable_purchase_invoices(
    entries: Iterable[Dict[str, Any]],
    matched_entry_ids: Optional[Set[str]] = None,
) -> List[Dict[str, Any]]:
    """与「发票待付款/报销」待办同口径的可关联进项发票池。"""
    matched_ids = matched_entry_ids or set()
    entry_list = list(entries)
    excluded_ids = _excluded_entry_ids(entry_list)
    candidates: List[Dict[str, Any]] = []
    for entry in entry_list:
        if _base_excluded(entry, excluded_ids):
            continue
        entry_id = str(entry.get("id") or "")
        direction = str(entry.get("direction") or "")
        source = str(entry.get("source") or "")
        payer = str(entry.get("payer") or "")
        if direction != "expense" or source not in ("invoice_import", "receipt_import"):
            continue
        if entry_id in matched_ids:
            continue
        is_archive_only = bool(entry.get("is_archive_only") or entry.get("isArchiveOnly"))
        invoice_is_posted = str(entry.get("voucherStatus") or "") == "posted"
        if is_archive_only and not invoice_is_posted:
            continue
        advancement_confirmed = (
            payer == "boss_personal"
            or payer == "shareholder_personal"
            or payer.startswith("employee_personal")
            or payer.startswith("shareholder_personal")
        )
        if advancement_confirmed:
            continue
        if str(entry.get("billingStatus") or "") == "reconciled":
            continue
        candidates.append(entry)
    return candidates
