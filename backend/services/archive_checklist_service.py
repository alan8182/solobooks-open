# Copyright (c) 2026 芥子星辰（杭州）智能科技有限公司
# Licensed under the SoloBooks License v2.0.

"""单据归档清单服务：按业务场景与 2026 现行财税档案口径核验凭证原件完备度。

核心政策依据：
- 财会〔2020〕6号：《关于规范电子会计凭证报销入账归档的通知》
- 财会〔2024〕12号 / 财会〔2025〕9号：《电子凭证会计数据标准》推广应用（数电票 XML 原件）
- 国家税务总局公告2018年第28号：《企业所得税税前扣除凭证管理办法》
- 财政部 税务总局公告2026年第10号：2026-01-01 至 2027-12-31 按次纳税起征点提高至 1000 元
- 财政部 国家档案局令第79号：《会计档案管理办法》（凭证 30 年、银行对账单 10 年）

合规状态口径（用户确认）：
- compliant：所有必传槽位齐备，且无未补原件/回单或税务风险提示；
- missing：缺少法定/税前扣除必传凭证（如大额无票费用支出）；
- questionable：
  1) 已录发票号但未上传 XML/OFD/PDF 电子原件 → 「建议补原件」；
  2) 已关联银行流水/对公资金变动但未上传银行电子回单 → 「建议补回单」；
  3) 必传槽位已齐但缺少高风险证据链佐证（如大额无形外包缺合同）或存在风险标签。
"""
from __future__ import annotations

import csv
import hashlib
import io
import json
import os
import re
import zipfile
from datetime import datetime, timezone
from decimal import Decimal
from typing import Any, Callable

from sqlalchemy import select

from db.models import Attachment
from db.session import session_scope
from services.attachment_storage_service import (
    ATTACHMENTS_DIR,
    _statement_ids_by_entries,
    parked_count as parked_invoice_count,
    resolve_entry_attachments,
)
from services.bank_receipt_service import list_bank_receipts
from services.invoice_tracking import effective_document_status
from services.tax_rules import sanitize_risk_tags

SMALL_EXPENSE_THRESHOLD_2026 = Decimal("1000")
SMALL_EXPENSE_THRESHOLD_LEGACY = Decimal("500")
HIGH_VALUE_SERVICE_THRESHOLD = Decimal("5000")

INVOICE_FILE_TYPES = {"einvoice_xml", "einvoice_ofd", "einvoice_pdf"}
PAYMENT_PROOF_TYPES = {"bank_receipt", "payment_screenshot"}
TAX_FISCAL_TYPES = {"bank_receipt", "tax_payment_cert", "fiscal_receipt"}

_INTERNAL_CLOSING_KEYWORDS = (
    "期末损益结转",
    "损益结转",
    "结转损益",
    "结转本年利润",
    "免征增值税",
    "结转未交增值税",
    "计提增值税",
    "计提附加税",
    "计提所得税",
    "计提折旧",
    "累计折旧",
    "无形资产摊销",
    "待摊费用摊销",
    "计提工资",
    "计提社保",
    "计提公积金",
    "期初余额",
)

_BANK_NATIVE_KEYWORDS = (
    "利息收入",
    "银行结息",
    "银行手续费",
    "账户管理费",
    "微额验证",
    "打款验证",
    "微信支付结算",
    "支付宝结算",
    "其他平台结算",
    "汇来米结算",
    "微信支付提现",
    "支付宝提现",
    "内部转账",
    "资金划转",
    "往来退款",
    "往来暂付",
    "往来款",
    "归还股东垫付",
    "报销垫付款",
    "股东垫付报销",
    "股东借款",
    "股东投入",
    "注册资本",
    "实收资本",
)

_PAYROLL_KEYWORDS = (
    "发放工资",
    "工资发放",
    "代发工资",
    "年终奖",
    "社保",
    "公积金",
)

_TAX_FISCAL_KEYWORDS = (
    "缴税",
    "税款",
    "印花税",
    "残保金",
    "增值税缴纳",
    "所得税缴纳",
    "个税缴纳",
    "个人所得税",
    "附加税",
    "工商",
    "行政事业性收费",
    "财政票据",
)

_FOREIGN_KEYWORDS = (
    "aws",
    "openai",
    "anthropic",
    "claude",
    "cursor",
    "github",
    "vercel",
    "cloudflare",
    "stripe",
    "google cloud",
    "gcp",
    "azure",
    "figma",
    "notion",
    "apple",
    "境外",
    "海外",
    "国际结算",
    "美元",
    "美金",
    "usd",
)

_STAFF_REIMB_KEYWORDS = (
    "员工报销",
    "差旅",
    "交通费",
    "餐费",
    "招待费",
    "福利费",
    "报销",
)

_INTANGIBLE_SERVICE_KEYWORDS = (
    "外包",
    "咨询",
    "技术服务",
    "开发服务",
    "设计服务",
    "劳务",
    "推广",
    "营销策划",
)

_BOSS_ADVANCE_KEYWORDS = (
    "老板垫付",
    "股东垫付",
    "个人垫付",
)


def small_expense_threshold(period_or_date: str | None) -> Decimal:
    """2026-01-01 起按次纳税起征点上调为 1000 元（财税公告2026年第10号）；此前为 500 元。"""
    text = str(period_or_date or "").strip()
    if len(text) >= 4 and text[:4].isdigit() and int(text[:4]) >= 2026:
        return SMALL_EXPENSE_THRESHOLD_2026
    return SMALL_EXPENSE_THRESHOLD_LEGACY


def _voucher_account_codes(entry: dict[str, Any]) -> tuple[set[str], set[str]]:
    voucher = entry.get("voucherLines") or {}
    debit_codes = {
        str(line.get("accountCode") or "").strip()
        for line in (voucher.get("debit") or [])
        if str(line.get("accountCode") or "").strip()
    }
    credit_codes = {
        str(line.get("accountCode") or "").strip()
        for line in (voucher.get("credit") or [])
        if str(line.get("accountCode") or "").strip()
    }
    return debit_codes, credit_codes


def _has_prefix(codes: set[str], prefixes: tuple[str, ...]) -> bool:
    return any(code.startswith(prefixes) for code in codes)


def _slot(
    key: str,
    label: str,
    *,
    required: bool,
    status: str,
    upload_kind: str,
    satisfied_by: str = "",
    hint: str = "",
    suggested_doc_type: str = "",
) -> dict[str, Any]:
    return {
        "key": key,
        "label": label,
        "required": required,
        "status": status,  # satisfied | missing | recommended
        "satisfiedBy": satisfied_by or None,
        "hint": hint or None,
        "uploadKind": upload_kind,  # invoice_xml | bank_receipt | voucher_attachment
        "suggestedDocType": suggested_doc_type or None,
    }


def _detect_scenario(
    entry: dict[str, Any],
    doc_types: set[str],
    has_bank_link: bool,
    amt: Decimal,
    threshold: Decimal,
) -> tuple[str, str, str]:
    """识别凭证业务场景，返回 (scenario_code, scenario_label, policy_basis)。"""
    entry_id = str(entry.get("id") or "")
    entry_type = str(entry.get("entryType") or "")
    category = str(entry.get("category") or "")
    title = str(entry.get("title") or "")
    direction = str(entry.get("direction") or "")
    payer = str(entry.get("payer") or "")
    invoice_no = str(entry.get("invoiceNumber") or "").strip()
    doc_status = effective_document_status(entry) or str(entry.get("billingStatus") or "no_document")
    combined = f"{category} {title}"
    combined_lower = combined.lower()
    debit_codes, credit_codes = _voucher_account_codes(entry)

    # 1. 内部结转 / 折旧摊销 / 计提 / 期初
    if (
        entry_id.startswith("closing-pnl-")
        or entry.get("isClosingTransfer")
        or entry_type in ("closing", "opening")
        or any(k in combined for k in _INTERNAL_CLOSING_KEYWORDS)
    ):
        return "internal_closing", "内部结转/计提", "财会〔2020〕6号 · 内部自制记账凭证"

    # 2. 工资发放与社保公积金
    if (
        any(k in combined for k in _PAYROLL_KEYWORDS)
        or (_has_prefix(debit_codes, ("2211",)) and _has_prefix(credit_codes, ("1002", "1001")))
    ):
        return "payroll_social", "工资社保发放", "国税公告2018年第28号第8条 · 内部凭证+付款回单"

    # 3. 税费缴纳与政府非税
    if (
        any(k in combined for k in _TAX_FISCAL_KEYWORDS)
        or (_has_prefix(debit_codes, ("2221",)) and _has_prefix(credit_codes, ("1002",)))
    ):
        return "tax_fiscal", "税费/政务缴纳", "国税公告2018年第28号第10条 · 完税凭证/回单"

    # 4. 银行原生业务、资金划转、往来还款、股东注资/借款
    if (
        direction in ("transfer", "owner_transfer")
        or any(k in combined for k in _BANK_NATIVE_KEYWORDS)
    ):
        return "bank_native", "银行原生/资金往来", "财政部令第79号 · 银行回单归档"

    # 5. 收入类（区分已开票销售收入 vs 无票零售/平台汇总收入）
    is_income = (
        direction == "income"
        or "收入" in category
        or "月度汇总" in title
        or _has_prefix(credit_codes, ("5001", "5051"))
    )
    if is_income:
        if invoice_no or (doc_types & INVOICE_FILE_TYPES) or doc_status in ("has_invoice", "issued"):
            return "invoiced_income", "已开票销售收入", "财会〔2025〕9号 · 数电票 XML 原件"
        return "unbilled_income", "无票/平台汇总收入", "财政部令第79号 · 银行回单/平台账单"

    # 6. 境外服务 / SaaS 支出
    if "foreign_invoice" in doc_types or any(k in combined_lower for k in _FOREIGN_KEYWORDS):
        return "foreign_expense", "境外服务/SaaS支出", "国税公告2018年第28号第11条 · 境外Invoice+付款凭证"

    # 7. 老板垫付开销
    if (
        payer == "boss_personal"
        or any(k in combined for k in _BOSS_ADVANCE_KEYWORDS)
        or (_has_prefix(credit_codes, ("2241",)) and "垫付" in combined)
    ):
        return "boss_advance", "老板垫付开销", "国税公告2018年第28号第7条 · 公司抬头票+支付记录"

    # 8. 员工费用报销
    if any(k in combined for k in _STAFF_REIMB_KEYWORDS) and "股东垫付" not in combined:
        return "staff_reimbursement", "员工费用报销", "国税公告2018年第28号第7条 · 发票+报销单+付款回单"

    # 9. 小额零星支出（金额在起征点以内且无已开票标记）
    if abs(amt) <= threshold and not invoice_no and not (doc_types & INVOICE_FILE_TYPES):
        return (
            "small_expense",
            f"小额支出（≤{int(threshold)}元）",
            f"财税公告2026年第10号 · 按次起征点 {int(threshold)} 元",
        )

    # 10. 对公采购 / 一般成本费用支出
    return "general_expense", "对公采购/费用支出", "国税公告2018年第28号第9条 · 合规发票+资金回单"


def classify_archive_entry(
    entry: dict[str, Any],
    attachments: list[dict[str, Any]],
    amt: Decimal,
    *,
    has_linked_bank_statement: bool = False,
    month: str = "",
) -> dict[str, Any]:
    """按场景与真实附件类型核验单条凭证的归档状态，返回完整结构化结论。"""
    doc_types = {str(att.get("documentType") or "") for att in attachments if att.get("documentType")}
    attachment_count = len(attachments)
    invoice_no = str(entry.get("invoiceNumber") or "").strip()
    doc_status = effective_document_status(entry) or str(entry.get("billingStatus") or "no_document")
    category = str(entry.get("category") or "")
    title = str(entry.get("title") or "")
    combined = f"{category} {title}"
    debit_codes, credit_codes = _voucher_account_codes(entry)

    # 判断该凭证是否涉及对公银行账户资金变动
    involves_bank = (
        has_linked_bank_statement
        or _has_prefix(debit_codes, ("1002",))
        or _has_prefix(credit_codes, ("1002",))
        or str(entry.get("billingStatus") or "") == "reconciled"
    )

    date_anchor = str(entry.get("occurDate") or entry.get("date") or month or "")
    threshold = small_expense_threshold(date_anchor)
    scenario_code, scenario_label, policy_basis = _detect_scenario(
        entry, doc_types, involves_bank, amt, threshold
    )

    has_xml = "einvoice_xml" in doc_types
    has_invoice_file = bool(doc_types & INVOICE_FILE_TYPES)
    has_bank_receipt = "bank_receipt" in doc_types
    has_payment_proof = bool(doc_types & PAYMENT_PROOF_TYPES)
    has_reimbursement = "reimbursement_form" in doc_types
    has_payroll = "payroll_sheet" in doc_types
    has_contract = "contract" in doc_types
    has_tax_cert = bool(doc_types & TAX_FISCAL_TYPES)
    has_foreign_inv = "foreign_invoice" in doc_types or has_invoice_file
    has_other_receipt = bool(doc_types & {"other_receipt", "other"})

    slots: list[dict[str, Any]] = []
    compliance = "合规"
    compliance_status = "compliant"
    reason = ""
    missing_xml = False
    missing_bank_receipt = False

    if scenario_code == "internal_closing":
        compliance = "无需外部单据"
        compliance_status = "compliant"
        reason = "内部结转/计提凭证，系统自制，无需外部单据"

    elif scenario_code == "invoiced_income":
        if has_xml:
            slots.append(_slot("invoice", "发票 XML 原件", required=True, status="satisfied",
                               upload_kind="invoice_xml", satisfied_by="XML 原件"))
        elif has_invoice_file:
            slots.append(_slot("invoice", "发票电子版式", required=True, status="satisfied",
                               upload_kind="invoice_xml", satisfied_by="PDF/OFD 版式",
                               hint="建议补充数电票 XML 原件（财会〔2025〕9号）"))
            missing_xml = True
        elif invoice_no or doc_status in ("has_invoice", "issued"):
            slots.append(_slot("invoice", "发票 XML 原件", required=False, status="recommended",
                               upload_kind="invoice_xml",
                               hint="已录发票号，建议批量上传数电票 XML 原件"))
            missing_xml = True
        else:
            slots.append(_slot("invoice", "销项发票原件", required=True, status="missing",
                               upload_kind="invoice_xml", hint="请上传销项发票 XML 原件"))

        if involves_bank:
            if has_bank_receipt:
                slots.append(_slot("bank_receipt", "银行收款回单", required=False, status="satisfied",
                                   upload_kind="bank_receipt", satisfied_by="银行回单"))
            else:
                slots.append(_slot("bank_receipt", "银行收款回单", required=False, status="recommended",
                                   upload_kind="bank_receipt", hint="建议批量上传银行收款回单"))
                missing_bank_receipt = True

        if any(s["status"] == "missing" for s in slots):
            compliance, compliance_status = "待补", "missing"
            reason = "缺销项发票原件，请批量上传数电票 XML"
        elif missing_xml:
            compliance, compliance_status = "建议补原件", "questionable"
            reason = "已录发票号但未归档 XML 原件，建议批量上传数电票 XML（财会〔2025〕9号）"
        elif missing_bank_receipt:
            compliance, compliance_status = "建议补回单", "questionable"
            reason = "已有发票原件，建议补传银行收款回单完善资金证据链"
        else:
            compliance, compliance_status = "合规", "compliant"
            reason = f"已归档 {attachment_count} 份原件，单据齐备"

    elif scenario_code == "unbilled_income":
        if has_bank_receipt or has_other_receipt or has_payment_proof:
            slots.append(_slot("bank_receipt", "收款回单/平台账单", required=False, status="satisfied",
                               upload_kind="bank_receipt", satisfied_by="已附原件"))
            compliance, compliance_status = "合规", "compliant"
            reason = f"已归档收款回单/平台账单（{attachment_count} 份）"
        else:
            slots.append(_slot("bank_receipt", "收款回单/平台账单", required=False, status="recommended",
                               upload_kind="bank_receipt",
                               hint="收入按流水/平台账单申报，建议补传银行回单或平台月结账单",
                               suggested_doc_type="other_receipt"))
            missing_bank_receipt = True
            compliance, compliance_status = "建议补回单", "questionable"
            reason = "收入按银行流水/平台账单申报，建议补传银行回单或平台月结单"

    elif scenario_code == "payroll_social":
        if has_bank_receipt:
            slots.append(_slot("bank_receipt", "银行代发/扣款回单", required=False, status="satisfied",
                               upload_kind="bank_receipt", satisfied_by="银行回单"))
        else:
            slots.append(_slot("bank_receipt", "银行代发/扣款回单", required=False, status="recommended",
                               upload_kind="bank_receipt", hint="建议批量上传银行代发工资或社保扣款回单"))
            missing_bank_receipt = True

        if has_payroll:
            slots.append(_slot("payroll", "工资表/社保明细", required=False, status="satisfied",
                               upload_kind="voucher_attachment", satisfied_by="工资表",
                               suggested_doc_type="payroll_sheet"))
        else:
            slots.append(_slot("payroll", "工资表/社保明细", required=False, status="recommended",
                               upload_kind="voucher_attachment", hint="建议补充签核工资表或社保缴费明细",
                               suggested_doc_type="payroll_sheet"))

        if missing_bank_receipt:
            compliance, compliance_status = "建议补回单", "questionable"
            reason = "建议补传银行代发/扣款回单及工资表归档"
        elif not has_payroll:
            compliance, compliance_status = "建议补原件", "questionable"
            reason = "已有银行回单，建议补充工资表/社保明细作为内部扣除凭证"
        else:
            compliance, compliance_status = "合规", "compliant"
            reason = f"已归档银行回单与工资表（共 {attachment_count} 份）"

    elif scenario_code == "tax_fiscal":
        if has_tax_cert:
            slots.append(_slot("tax_cert", "扣税回单/完税证明", required=False, status="satisfied",
                               upload_kind="bank_receipt",
                               satisfied_by="完税/回单", suggested_doc_type="tax_payment_cert"))
            compliance, compliance_status = "合规", "compliant"
            reason = f"已归档扣税回单/完税证明（{attachment_count} 份）"
        else:
            slots.append(_slot("tax_cert", "扣税回单/完税证明", required=False, status="recommended",
                               upload_kind="bank_receipt",
                               hint="建议补传银行 TIPS 扣税回单或电子完税证明",
                               suggested_doc_type="tax_payment_cert"))
            missing_bank_receipt = True
            compliance, compliance_status = "建议补回单", "questionable"
            reason = "建议补传银行扣税回单或电子完税证明"

    elif scenario_code == "bank_native":
        if has_bank_receipt or attachment_count > 0:
            slots.append(_slot("bank_receipt", "银行电子回单", required=False, status="satisfied",
                               upload_kind="bank_receipt", satisfied_by="银行回单"))
            compliance, compliance_status = "合规", "compliant"
            reason = f"已归档银行电子回单（{attachment_count} 份）"
        else:
            slots.append(_slot("bank_receipt", "银行电子回单", required=False, status="recommended",
                               upload_kind="bank_receipt", hint="建议批量上传银行电子回单归档"))
            missing_bank_receipt = True
            compliance, compliance_status = "建议补回单", "questionable"
            reason = "银行流水已对账，建议批量上传银行电子回单归档"

    elif scenario_code == "foreign_expense":
        if has_foreign_inv:
            slots.append(_slot("foreign_invoice", "境外形式发票(Invoice)", required=True, status="satisfied",
                               upload_kind="voucher_attachment", satisfied_by="境外发票",
                               suggested_doc_type="foreign_invoice"))
        else:
            slots.append(_slot("foreign_invoice", "境外形式发票(Invoice)", required=True, status="missing",
                               upload_kind="voucher_attachment", hint="请上传境外平台下载的 Invoice / Receipt",
                               suggested_doc_type="foreign_invoice"))

        if has_payment_proof:
            slots.append(_slot("payment", "付款回单/扣款账单", required=False, status="satisfied",
                               upload_kind="bank_receipt", satisfied_by="付款凭证"))
        else:
            slots.append(_slot("payment", "付款回单/扣款账单", required=False, status="recommended",
                               upload_kind="bank_receipt", hint="建议补传银行购汇回单或信用卡扣款截图",
                               suggested_doc_type="payment_screenshot"))
            missing_bank_receipt = True

        if not has_foreign_inv:
            compliance, compliance_status = "待补", "missing"
            reason = "缺境外形式发票（Invoice/Receipt），请补传以支持税前扣除"
        elif missing_bank_receipt:
            compliance, compliance_status = "建议补回单", "questionable"
            reason = "已有境外 Invoice，建议补传付款回单/扣款截图"
        else:
            compliance, compliance_status = "合规", "compliant"
            reason = f"已归档境外 Invoice 与付款凭证（{attachment_count} 份）"

    elif scenario_code == "boss_advance":
        if has_xml:
            slots.append(_slot("invoice", "公司抬头发票 XML", required=True, status="satisfied",
                               upload_kind="invoice_xml", satisfied_by="XML 原件"))
        elif has_invoice_file:
            slots.append(_slot("invoice", "公司抬头发票原件", required=True, status="satisfied",
                               upload_kind="invoice_xml", satisfied_by="PDF/OFD 版式"))
            missing_xml = True
        elif invoice_no or doc_status in ("has_invoice", "issued"):
            slots.append(_slot("invoice", "公司抬头发票 XML", required=False, status="recommended",
                               upload_kind="invoice_xml", hint="已录发票号，建议补传数电票 XML 原件"))
            missing_xml = True
        else:
            slots.append(_slot("invoice", "公司抬头合规发票", required=True, status="missing",
                               upload_kind="invoice_xml", hint="老板垫付须取得公司抬头合规发票"))

        if has_payment_proof:
            slots.append(_slot("payment", "个人支付截图", required=False, status="satisfied",
                               upload_kind="voucher_attachment", satisfied_by="支付记录",
                               suggested_doc_type="payment_screenshot"))
        else:
            slots.append(_slot("payment", "个人支付截图", required=False, status="recommended",
                               upload_kind="voucher_attachment",
                               hint="建议附老板个人支付截图，防范还款被认定分红",
                               suggested_doc_type="payment_screenshot"))

        if any(s["status"] == "missing" for s in slots):
            compliance, compliance_status = "待补", "missing"
            reason = "缺公司抬头合规发票（老板垫付无票汇算需纳税调增，请补传发票原件）"
        elif missing_xml:
            compliance, compliance_status = "建议补原件", "questionable"
            reason = "已录发票号，建议补传数电票 XML 原件及老板个人支付截图"
        elif not has_payment_proof:
            compliance, compliance_status = "建议补原件", "questionable"
            reason = "已有发票原件，建议补传老板个人支付截图完善垫付证据链"
        else:
            compliance, compliance_status = "合规", "compliant"
            reason = f"已归档发票与个人支付记录（{attachment_count} 份）"

    elif scenario_code == "staff_reimbursement":
        if has_xml:
            slots.append(_slot("invoice", "合规发票 XML", required=True, status="satisfied",
                               upload_kind="invoice_xml", satisfied_by="XML 原件"))
        elif has_invoice_file:
            slots.append(_slot("invoice", "合规发票原件", required=True, status="satisfied",
                               upload_kind="invoice_xml", satisfied_by="PDF/OFD 版式"))
            missing_xml = True
        elif invoice_no or doc_status in ("has_invoice", "issued"):
            slots.append(_slot("invoice", "合规发票 XML", required=False, status="recommended",
                               upload_kind="invoice_xml", hint="已录发票号，建议补传数电票 XML 原件"))
            missing_xml = True
        else:
            slots.append(_slot("invoice", "合规发票原件", required=True, status="missing",
                               upload_kind="invoice_xml", hint="员工报销须附合规发票"))

        if has_reimbursement:
            slots.append(_slot("reimbursement", "报销审批单", required=False, status="satisfied",
                               upload_kind="voucher_attachment", satisfied_by="报销单",
                               suggested_doc_type="reimbursement_form"))
        else:
            slots.append(_slot("reimbursement", "报销审批单", required=False, status="recommended",
                               upload_kind="voucher_attachment", hint="建议附报销审批单或费用明细",
                               suggested_doc_type="reimbursement_form"))

        if involves_bank:
            if has_payment_proof:
                slots.append(_slot("bank_receipt", "员工打款回单", required=False, status="satisfied",
                                   upload_kind="bank_receipt", satisfied_by="付款回单"))
            else:
                slots.append(_slot("bank_receipt", "员工打款回单", required=False, status="recommended",
                                   upload_kind="bank_receipt", hint="建议补传公户转给员工的银行回单"))
                missing_bank_receipt = True

        if any(s["status"] == "missing" for s in slots):
            compliance, compliance_status = "待补", "missing"
            reason = "缺报销发票原件，请补传合规发票"
        elif missing_xml:
            compliance, compliance_status = "建议补原件", "questionable"
            reason = "已录发票号，建议补传数电票 XML 原件"
        elif missing_bank_receipt:
            compliance, compliance_status = "建议补回单", "questionable"
            reason = "已有发票原件，建议补传支付给员工的银行回单"
        else:
            compliance, compliance_status = "合规", "compliant"
            reason = f"已归档报销单据（{attachment_count} 份）"

    elif scenario_code == "small_expense":
        if has_other_receipt or doc_status == "has_receipt":
            slots.append(_slot("receipt", "收款凭据/发票", required=True, status="satisfied",
                               upload_kind="voucher_attachment", satisfied_by="收款凭据",
                               suggested_doc_type="other_receipt"))
            if has_payment_proof:
                slots.append(_slot("payment", "付款回单/截图", required=False, status="satisfied",
                                   upload_kind="bank_receipt", satisfied_by="付款记录"))
                compliance, compliance_status = "合规", "compliant"
                reason = f"小额支出已附收款凭据与付款记录（{attachment_count} 份）"
            else:
                slots.append(_slot("payment", "付款回单/截图", required=False, status="recommended",
                                   upload_kind="bank_receipt", hint="建议补传付款回单或支付截图",
                                   suggested_doc_type="payment_screenshot"))
                missing_bank_receipt = involves_bank
                compliance, compliance_status = "建议补回单", "questionable"
                reason = "已有收款凭据，建议补传付款回单或支付截图"
        else:
            slots.append(_slot("receipt", "发票或个人收款凭据", required=True, status="missing",
                               upload_kind="invoice_xml",
                               hint=f"向个人零星采购 ≤{int(threshold)} 元可传个人收款凭据；向单位采购仍须发票",
                               suggested_doc_type="other_receipt"))
            if involves_bank and not has_bank_receipt:
                slots.append(_slot("bank_receipt", "银行付款回单", required=False, status="recommended",
                                   upload_kind="bank_receipt", hint="建议补传银行付款回单"))
                missing_bank_receipt = True
            compliance, compliance_status = "待补", "missing"
            reason = (
                f"缺发票或个人收款凭据（{int(threshold)} 元以下向个人零星采购可凭载明姓名/身份证号的收款凭据+付款记录入账；向企业采购仍须发票）"
            )

    else:  # general_expense
        if has_xml:
            slots.append(_slot("invoice", "发票 XML 原件", required=True, status="satisfied",
                               upload_kind="invoice_xml", satisfied_by="XML 原件"))
        elif has_invoice_file:
            slots.append(_slot("invoice", "发票电子版式", required=True, status="satisfied",
                               upload_kind="invoice_xml", satisfied_by="PDF/OFD 版式",
                               hint="建议补充数电票 XML 原件"))
            missing_xml = True
        elif invoice_no or doc_status in ("has_invoice", "issued"):
            slots.append(_slot("invoice", "发票 XML 原件", required=False, status="recommended",
                               upload_kind="invoice_xml", hint="已录发票号，建议批量上传数电票 XML 原件"))
            missing_xml = True
        elif doc_status == "has_receipt" and has_other_receipt:
            slots.append(_slot("invoice", "合规发票/外部凭证", required=True, status="satisfied",
                               upload_kind="voucher_attachment", satisfied_by="外部凭证"))
        else:
            slots.append(_slot("invoice", "合规发票原件", required=True, status="missing",
                               upload_kind="invoice_xml",
                               hint=f"超 {int(threshold)} 元无票支出汇算清缴前须纳税调增"))

        if involves_bank:
            if has_bank_receipt:
                slots.append(_slot("bank_receipt", "银行付款回单", required=False, status="satisfied",
                                   upload_kind="bank_receipt", satisfied_by="银行回单"))
            else:
                slots.append(_slot("bank_receipt", "银行付款回单", required=False, status="recommended",
                                   upload_kind="bank_receipt", hint="建议批量上传银行付款回单"))
                missing_bank_receipt = True

        needs_contract = (
            abs(amt) >= HIGH_VALUE_SERVICE_THRESHOLD
            and any(k in combined for k in _INTANGIBLE_SERVICE_KEYWORDS)
        )
        if needs_contract:
            if has_contract:
                slots.append(_slot("contract", "合同与交付物", required=False, status="satisfied",
                                   upload_kind="voucher_attachment", satisfied_by="合同/协议",
                                   suggested_doc_type="contract"))
            else:
                slots.append(_slot("contract", "合同与交付物", required=False, status="recommended",
                                   upload_kind="voucher_attachment",
                                   hint="≥5000 元无形技术/咨询/外包服务，建议补传合同与交付成果防范虚开风险",
                                   suggested_doc_type="contract"))

        if any(s["status"] == "missing" for s in slots):
            compliance, compliance_status = "待补", "missing"
            reason = f"缺合规发票（超 {int(threshold)} 元无票支出汇算清缴前需纳税调增，请补传发票 XML 或原件）"
        elif missing_xml:
            compliance, compliance_status = "建议补原件", "questionable"
            reason = "已录发票号但未归档 XML 原件，建议批量上传数电票 XML（财会〔2025〕9号）"
        elif missing_bank_receipt:
            compliance, compliance_status = "建议补回单", "questionable"
            reason = "已有发票原件，建议批量上传银行付款回单完善资金证据链"
        elif needs_contract and not has_contract:
            compliance, compliance_status = "建议补原件", "questionable"
            reason = "大额技术/咨询/外包支出，建议补传服务合同及交付验收记录（国税公告2018年第28号第7条）"
        else:
            compliance, compliance_status = "合规", "compliant"
            reason = f"已归档 {attachment_count} 份原件，证据链完整"

    # 风险标签降级（若原本完全合规但带税务风险标签，标为存疑）
    risk = None
    tags = sanitize_risk_tags(entry.get("riskTags", []))
    if tags:
        risk = tags[0] if isinstance(tags, list) else str(tags)
        if compliance_status == "compliant" and risk:
            compliance_status = "questionable"
            compliance = "存疑"

    return {
        "scenarioCode": scenario_code,
        "scenarioLabel": scenario_label,
        "policyBasis": policy_basis,
        "compliance": compliance,
        "complianceStatus": compliance_status,
        "missingReason": reason,
        "riskTag": risk,
        "attachmentCount": attachment_count,
        "hasOriginalXml": has_xml,
        "hasBankReceipt": has_bank_receipt,
        "attachedDocTypes": sorted(doc_types),
        "evidenceSlots": slots,
        "missingXml": missing_xml,
        "missingBankReceipt": missing_bank_receipt,
    }


async def _period_bank_statement_rows(company_id: str, month: str) -> list[Attachment]:
    """查询覆盖指定月份的月度银行标准对账单 ORM 行（期间级档案，保管 10 年）。"""
    target_month = month[:7]
    async with session_scope() as session:
        rows = (
            await session.execute(
                select(Attachment)
                .where(
                    Attachment.company_id == company_id,
                    Attachment.status == "active",
                    Attachment.document_type == "bank_statement_pdf",
                )
                .order_by(Attachment.created_at.desc(), Attachment.id.desc())
            )
        ).scalars().all()
    matched: list[Attachment] = []
    for row in rows:
        parsed = row.parsed_json if isinstance(row.parsed_json, dict) else {}
        periods = parsed.get("periods") if isinstance(parsed.get("periods"), list) else []
        if row.period == target_month or target_month in [str(p) for p in periods]:
            matched.append(row)
    return matched


async def _period_bank_statements(company_id: str, month: str) -> list[dict[str, Any]]:
    """查询覆盖指定月份的月度银行标准对账单 PDF（期间级档案，保管 10 年）。"""
    rows = await _period_bank_statement_rows(company_id, month)
    return [{"id": row.id, "fileName": row.file_name} for row in rows]


async def build_archive_checklist(
    company_id: str,
    month: str,
    entries: list[dict[str, Any]],
) -> dict[str, Any]:
    """构建单月完整单据归档清单（逐笔槽位核验 + 期间公共档案 + 未匹配暂存计数）。"""
    entry_ids = [str(e.get("id")) for e in entries if e.get("id")]
    grouped_attachments = await resolve_entry_attachments(company_id, entry_ids, include_void=False) if entry_ids else {}
    stmt_map = await _statement_ids_by_entries(company_id, entry_ids) if entry_ids else {}

    items: list[dict[str, Any]] = []
    compliant = 0
    missing = 0
    questionable = 0
    compliant_amount = Decimal("0")
    missing_amount = Decimal("0")
    questionable_amount = Decimal("0")
    total_amount = Decimal("0")
    missing_xml_count = 0
    missing_bank_receipt_count = 0

    for entry in entries:
        entry_id = str(entry.get("id") or "")
        billing = effective_document_status(entry) or entry.get("billingStatus", "no_document")
        amt = Decimal(str(entry.get("amount") or 0))
        total_amount += abs(amt)

        raw_atts = grouped_attachments.get(entry_id, []) if entry_id else []
        att_list = [
            {
                "id": item["row"].id,
                "documentType": item["row"].document_type,
                "fileName": item["row"].file_name,
                "relation": item["relation"],
            }
            for item in raw_atts
        ]
        has_bank_link = bool(stmt_map.get(entry_id)) if entry_id else False

        verdict = classify_archive_entry(
            entry,
            att_list,
            amt,
            has_linked_bank_statement=has_bank_link,
            month=month,
        )
        status = verdict["complianceStatus"]
        if status == "compliant":
            compliant += 1
            compliant_amount += abs(amt)
        elif status == "missing":
            missing += 1
            missing_amount += abs(amt)
        else:
            questionable += 1
            questionable_amount += abs(amt)

        if verdict["missingXml"]:
            missing_xml_count += 1
        if verdict["missingBankReceipt"]:
            missing_bank_receipt_count += 1

        voucher_no = entry.get("voucher_no") or entry.get("voucherNo") or entry.get("voucherRef")
        items.append({
            "id": entry_id or None,
            "voucherNo": str(voucher_no) if voucher_no else None,
            "date": entry.get("date") or entry.get("occurDate") or entry.get("time", ""),
            "summary": entry.get("title", ""),
            "amount": amt,
            "direction": entry.get("direction"),
            "category": entry.get("category"),
            "docType": billing,
            "invoiceNumber": entry.get("invoiceNumber"),
            "invoiceType": entry.get("invoiceType"),
            "compliance": verdict["compliance"],
            "complianceStatus": status,
            "riskTag": verdict["riskTag"],
            "attachmentCount": verdict["attachmentCount"],
            "missingReason": verdict["missingReason"],
            "note": entry.get("explanation", ""),
            "scenarioCode": verdict["scenarioCode"],
            "scenarioLabel": verdict["scenarioLabel"],
            "policyBasis": verdict["policyBasis"],
            "hasOriginalXml": verdict["hasOriginalXml"],
            "hasBankReceipt": verdict["hasBankReceipt"],
            "attachedDocTypes": verdict["attachedDocTypes"],
            "evidenceSlots": verdict["evidenceSlots"],
        })

    # 期间级档案：月度银行标准对账单 PDF + 暂存待匹配原件计数
    period_stmts = await _period_bank_statements(company_id, month)
    parked_inv = await parked_invoice_count(company_id)
    parked_bank_res = await list_bank_receipts(company_id, parked=True)
    parked_bank = int(parked_bank_res.get("total") or 0)

    threshold = small_expense_threshold(month)
    return {
        "month": month,
        "items": items,
        "compliantCount": compliant,
        "missingCount": missing,
        "questionableCount": questionable,
        "totalCount": len(items),
        "compliantAmount": compliant_amount,
        "missingAmount": missing_amount,
        "questionableAmount": questionable_amount,
        "totalAmount": total_amount,
        "missingXmlCount": missing_xml_count,
        "missingBankReceiptCount": missing_bank_receipt_count,
        "parkedInvoiceCount": parked_inv,
        "parkedBankReceiptCount": parked_bank,
        "periodDocuments": [
            {
                "key": "bank_statement_pdf",
                "label": "月度银行标准对账单（保管 10 年）",
                "status": "archived" if period_stmts else "missing",
                "count": len(period_stmts),
                "files": period_stmts,
            }
        ],
        "policyMeta": {
            "smallExpenseThreshold": threshold,
            "policyBasis": [
                "财会〔2020〕6号",
                "财会〔2025〕9号",
                "国税公告2018年第28号",
                "财税公告2026年第10号",
                "财政部令第79号",
            ],
        },
    }


_DOC_TYPE_PREFIX: dict[str, str] = {
    "einvoice_xml": "发票XML",
    "einvoice_ofd": "发票OFD",
    "einvoice_pdf": "发票PDF",
    "bank_receipt": "银行回单",
    "bank_statement_pdf": "银行对账单",
    "payment_screenshot": "支付截图",
    "reimbursement_form": "报销单",
    "payroll_sheet": "工资表",
    "contract": "合同协议",
    "tax_payment_cert": "完税证明",
    "fiscal_receipt": "财政票据",
    "foreign_invoice": "境外发票",
    "other_receipt": "收款凭据",
    "other": "其他附件",
}


def _safe_segment(text: str, *, max_len: int = 40, fallback: str = "未命名") -> str:
    """将凭证摘要/文件名清洗为跨平台安全的 ZIP 路径片段。"""
    cleaned = re.sub(r'[\\/:*?"<>|\r\n\t]+', "_", str(text or "").strip())
    cleaned = re.sub(r"\s+", " ", cleaned).strip(". ")
    if not cleaned:
        return fallback
    if len(cleaned) > max_len:
        cleaned = cleaned[:max_len].rstrip(". ")
    return cleaned or fallback


def _unique_arcname(used: set[str], folder: str, file_name: str) -> str:
    """保证同目录下文件名不重名覆盖。"""
    stem, ext = os.path.splitext(file_name)
    candidate = f"{folder}/{file_name}"
    if candidate not in used:
        used.add(candidate)
        return candidate
    idx = 2
    while True:
        alt = f"{folder}/{stem}_{idx}{ext}"
        if alt not in used:
            used.add(alt)
            return alt
        idx += 1


def _slot_summary_text(slots: list[dict[str, Any]]) -> str:
    if not slots:
        return "无需外部单据"
    parts = []
    for s in slots:
        mark = "✓" if s.get("status") == "satisfied" else ("✕" if s.get("status") == "missing" else "○")
        parts.append(f"{mark}{s.get('label') or ''}")
    return " / ".join(parts)


def _default_json_serializer(obj: Any) -> Any:
    if isinstance(obj, Decimal):
        return str(obj)
    return str(obj)


def pack_archive_zip(
    month: str,
    checklist: dict[str, Any],
    entry_files_map: dict[str, list[dict[str, Any]]],
    period_statement_files: list[dict[str, Any]],
    file_reader: Callable[[dict[str, Any]], bytes],
    *,
    company_name: str = "",
) -> tuple[bytes, dict[str, Any]]:
    """纯函数组装当期电子会计档案 ZIP 包（可独立单测）。

    目录结构：
    单据归档包_{month}/
      ├── 00_归档清单_{month}.csv          # UTF-8 BOM 明细台账
      ├── 00_归档清单_{month}.json         # 含 SHA-256 校验值与包内路径的元数据
      ├── 01_凭证原件/{凭证号}_{日期}_{摘要}/[{单据类型}]_{原文件名}
      ├── 02_月度银行对账单/{原文件名}
      └── README_归档说明.txt              # 归档摘要、统计、完整性校验告警与政策依据
    """
    root_dir = f"单据归档包_{_safe_segment(month, max_len=20, fallback='archive')}"
    used_arcnames: set[str] = set()
    integrity_warnings: list[dict[str, Any]] = []
    manifest_items: list[dict[str, Any]] = []
    packed_voucher_files = 0
    packed_statement_files = 0

    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        csv_buf = io.StringIO()
        writer = csv.writer(csv_buf)
        writer.writerow([
            "凭证号",
            "日期",
            "摘要",
            "业务场景",
            "金额",
            "发票号",
            "证据链槽位",
            "合规状态",
            "归档原件数",
            "包内原件路径",
            "政策依据",
            "归档说明",
        ])

        items = checklist.get("items") or []
        for idx, item in enumerate(items, start=1):
            entry_id = str(item.get("id") or "")
            voucher_no = _safe_segment(str(item.get("voucherNo") or f"V{idx:03d}"), max_len=24, fallback=f"V{idx:03d}")
            date_part = _safe_segment(str(item.get("date") or month)[:10], max_len=16, fallback=month)
            summary_part = _safe_segment(str(item.get("summary") or "未命名凭证"), max_len=32, fallback="未命名凭证")
            entry_folder = f"{root_dir}/01_凭证原件/{voucher_no}_{date_part}_{summary_part}"

            archived_files_meta: list[dict[str, Any]] = []
            archived_paths_for_csv: list[str] = []

            for att in entry_files_map.get(entry_id, []):
                raw_name = os.path.basename(str(att.get("fileName") or "attachment.bin"))
                doc_type = str(att.get("documentType") or "other")
                prefix = _DOC_TYPE_PREFIX.get(doc_type, "附件")
                safe_fname = _safe_segment(raw_name, max_len=80, fallback="attachment.bin")
                # 保留扩展名
                _, orig_ext = os.path.splitext(raw_name)
                if orig_ext and not safe_fname.lower().endswith(orig_ext.lower()):
                    safe_fname = f"{safe_fname}{orig_ext}"
                target_name = f"[{prefix}]_{safe_fname}"
                expected_sha = str(att.get("contentSha256") or "")

                try:
                    payload = file_reader(att)
                except Exception as exc:  # noqa: BLE001 —— 单文件缺失不阻断整包导出
                    integrity_warnings.append({
                        "scope": "voucher",
                        "voucherNo": item.get("voucherNo") or voucher_no,
                        "entryId": entry_id,
                        "attachmentId": att.get("id"),
                        "fileName": raw_name,
                        "reason": str(exc),
                    })
                    continue

                actual_sha = hashlib.sha256(payload).hexdigest()
                if expected_sha and actual_sha != expected_sha:
                    integrity_warnings.append({
                        "scope": "voucher",
                        "voucherNo": item.get("voucherNo") or voucher_no,
                        "entryId": entry_id,
                        "attachmentId": att.get("id"),
                        "fileName": raw_name,
                        "reason": f"SHA-256 完整性校验不一致（登记 {expected_sha[:12]}… / 实际 {actual_sha[:12]}…）",
                    })
                    continue

                arcname = _unique_arcname(used_arcnames, entry_folder, target_name)
                zf.writestr(arcname, payload)
                packed_voucher_files += 1
                rel_path = arcname[len(root_dir) + 1:]
                archived_paths_for_csv.append(rel_path)
                archived_files_meta.append({
                    "id": att.get("id"),
                    "fileName": raw_name,
                    "documentType": doc_type,
                    "relation": att.get("relation") or "direct",
                    "archivePath": rel_path,
                    "sizeBytes": len(payload),
                    "sha256": actual_sha,
                    "verified": True,
                })

            writer.writerow([
                item.get("voucherNo") or "",
                item.get("date") or "",
                item.get("summary") or "",
                item.get("scenarioLabel") or item.get("category") or "",
                str(item.get("amount") or "0"),
                item.get("invoiceNumber") or "",
                _slot_summary_text(item.get("evidenceSlots") or []),
                item.get("compliance") or "",
                len(archived_files_meta),
                " ; ".join(archived_paths_for_csv),
                item.get("policyBasis") or "",
                item.get("missingReason") or "",
            ])

            manifest_items.append({
                "id": entry_id or None,
                "voucherNo": item.get("voucherNo"),
                "date": item.get("date"),
                "summary": item.get("summary"),
                "scenarioCode": item.get("scenarioCode"),
                "scenarioLabel": item.get("scenarioLabel"),
                "amount": str(item.get("amount") or "0"),
                "invoiceNumber": item.get("invoiceNumber"),
                "compliance": item.get("compliance"),
                "complianceStatus": item.get("complianceStatus"),
                "policyBasis": item.get("policyBasis"),
                "missingReason": item.get("missingReason"),
                "evidenceSlots": item.get("evidenceSlots") or [],
                "archivedFiles": archived_files_meta,
            })

        # 02_月度银行对账单（期间级档案，保管 10 年）
        statement_meta: list[dict[str, Any]] = []
        stmt_folder = f"{root_dir}/02_月度银行对账单"
        for st in period_statement_files:
            raw_name = os.path.basename(str(st.get("fileName") or f"{month}_bank_statement.pdf"))
            safe_fname = _safe_segment(raw_name, max_len=80, fallback=f"{month}_bank_statement.pdf")
            _, orig_ext = os.path.splitext(raw_name)
            if orig_ext and not safe_fname.lower().endswith(orig_ext.lower()):
                safe_fname = f"{safe_fname}{orig_ext}"
            expected_sha = str(st.get("contentSha256") or "")
            try:
                payload = file_reader(st)
            except Exception as exc:  # noqa: BLE001
                integrity_warnings.append({
                    "scope": "period_statement",
                    "attachmentId": st.get("id"),
                    "fileName": raw_name,
                    "reason": str(exc),
                })
                continue

            actual_sha = hashlib.sha256(payload).hexdigest()
            if expected_sha and actual_sha != expected_sha:
                integrity_warnings.append({
                    "scope": "period_statement",
                    "attachmentId": st.get("id"),
                    "fileName": raw_name,
                    "reason": f"SHA-256 完整性校验不一致（登记 {expected_sha[:12]}… / 实际 {actual_sha[:12]}…）",
                })
                continue

            arcname = _unique_arcname(used_arcnames, stmt_folder, safe_fname)
            zf.writestr(arcname, payload)
            packed_statement_files += 1
            rel_path = arcname[len(root_dir) + 1:]
            statement_meta.append({
                "id": st.get("id"),
                "fileName": raw_name,
                "documentType": "bank_statement_pdf",
                "archivePath": rel_path,
                "sizeBytes": len(payload),
                "sha256": actual_sha,
                "verified": True,
            })

        exported_at = datetime.now(timezone.utc).isoformat()
        total_count = int(checklist.get("totalCount") or len(items))
        compliant_count = int(checklist.get("compliantCount") or 0)
        questionable_count = int(checklist.get("questionableCount") or 0)
        missing_count = int(checklist.get("missingCount") or 0)
        archive_rate = round((compliant_count / total_count) * 100) if total_count else 0

        # 写入 00_归档清单_{month}.csv（UTF-8 BOM，Excel 双击直开不乱码）
        zf.writestr(
            f"{root_dir}/00_归档清单_{month}.csv",
            ("\ufeff" + csv_buf.getvalue()).encode("utf-8"),
        )

        # 写入 00_归档清单_{month}.json（含 SHA-256 校验值）
        manifest = {
            "schemaVersion": "solobooks-archive-v1",
            "companyName": company_name,
            "month": month,
            "exportedAt": exported_at,
            "summary": {
                "totalVouchers": total_count,
                "compliantCount": compliant_count,
                "questionableCount": questionable_count,
                "missingCount": missing_count,
                "archiveRatePercent": archive_rate,
                "packedVoucherFiles": packed_voucher_files,
                "packedStatementFiles": packed_statement_files,
                "totalPackedFiles": packed_voucher_files + packed_statement_files,
                "integrityWarningCount": len(integrity_warnings),
            },
            "policyMeta": checklist.get("policyMeta") or {},
            "periodBankStatements": statement_meta,
            "integrityWarnings": integrity_warnings,
            "items": manifest_items,
        }
        zf.writestr(
            f"{root_dir}/00_归档清单_{month}.json",
            json.dumps(manifest, ensure_ascii=False, indent=2, default=_default_json_serializer).encode("utf-8"),
        )

        # 写入 README_归档说明.txt
        readme_lines = [
            f"梭罗记账 · 电子会计档案归档包（{month}）",
            "=" * 56,
            f"企业名称：{company_name or '（未设置）'}",
            f"会计期间：{month}",
            f"导出时间：{exported_at}",
            "",
            "【一、归档概览】",
            f"- 本期凭证总数：{total_count} 笔",
            f"- 完全合规：{compliant_count} 笔（完备归档率 {archive_rate}%）",
            f"- 建议补原件/回单：{questionable_count} 笔",
            f"- 待补必传单据：{missing_count} 笔",
            f"- 已打包凭证原件：{packed_voucher_files} 份（目录：01_凭证原件/）",
            f"- 已打包月度银行对账单：{packed_statement_files} 份（目录：02_月度银行对账单/）",
            "",
            "【二、目录结构说明】",
            f"- 00_归档清单_{month}.csv   ：Excel 可直接打开的归档核对表",
            f"- 00_归档清单_{month}.json  ：含每份原件 SHA-256 指纹与包内路径的校验清册",
            "- 01_凭证原件/             ：按「凭证号_日期_摘要」分目录存放全部关联原件",
            "- 02_月度银行对账单/       ：当期银行标准对账单 PDF（保管期限 10 年）",
            "",
            "【三、政策依据与保管期限】",
            "- 财会〔2020〕6号：《关于规范电子会计凭证报销入账归档的通知》",
            "- 财会〔2025〕9号：数电票以含税务机关数字签名的 XML 作为电子原件归档",
            "- 国家税务总局公告2018年第28号：《企业所得税税前扣除凭证管理办法》",
            "- 财政部 税务总局公告2026年第10号：2026-2027 按次纳税起征点 1000 元",
            "- 财政部、国家档案局令第79号：原始凭证与记账凭证保管 30 年，银行对账单保管 10 年",
        ]
        if integrity_warnings:
            readme_lines.extend([
                "",
                f"【四、原件完整性告警（共 {len(integrity_warnings)} 项，已跳过未打包）】",
            ])
            for w in integrity_warnings:
                readme_lines.append(
                    f"- [{w.get('scope')}] {w.get('voucherNo') or ''} {w.get('fileName')}: {w.get('reason')}"
                )
        zf.writestr(f"{root_dir}/README_归档说明.txt", "\n".join(readme_lines).encode("utf-8"))

    stats = {
        "packedFiles": packed_voucher_files + packed_statement_files,
        "packedVoucherFiles": packed_voucher_files,
        "packedStatementFiles": packed_statement_files,
        "warnings": integrity_warnings,
    }
    return buf.getvalue(), stats


async def build_archive_package_zip(
    company_id: str,
    month: str,
    entries: list[dict[str, Any]],
    *,
    company_name: str = "",
) -> tuple[bytes, dict[str, Any]]:
    """构建当期完整电子会计档案 ZIP 包（含清单、凭证原件与月度银行对账单）。"""
    checklist = await build_archive_checklist(company_id, month, entries)
    entry_ids = [str(e.get("id")) for e in entries if e.get("id")]
    grouped = await resolve_entry_attachments(company_id, entry_ids, include_void=False) if entry_ids else {}

    entry_files_map: dict[str, list[dict[str, Any]]] = {}
    for eid, att_items in grouped.items():
        entry_files_map[eid] = [
            {
                "id": item["row"].id,
                "fileName": item["row"].file_name,
                "documentType": item["row"].document_type,
                "storedName": item["row"].stored_name,
                "contentSha256": item["row"].content_sha256,
                "relation": item["relation"],
            }
            for item in att_items
        ]

    stmt_rows = await _period_bank_statement_rows(company_id, month)
    period_statement_files = [
        {
            "id": row.id,
            "fileName": row.file_name,
            "documentType": row.document_type,
            "storedName": row.stored_name,
            "contentSha256": row.content_sha256,
        }
        for row in stmt_rows
    ]

    company_dir = ATTACHMENTS_DIR / company_id[:12]

    def _read_disk_file(att: dict[str, Any]) -> bytes:
        stored_name = str(att.get("storedName") or "")
        path = company_dir / stored_name
        if not stored_name or not path.exists():
            raise FileNotFoundError("存储卷中未找到该原件文件")
        return path.read_bytes()

    return pack_archive_zip(
        month,
        checklist,
        entry_files_map,
        period_statement_files,
        _read_disk_file,
        company_name=company_name,
    )
