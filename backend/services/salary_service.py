# Copyright (c) 2026 芥子星辰（杭州）智能科技有限公司
# Licensed under the SoloBooks License v2.0.

"""Employee Salary and Social Security database service."""
from __future__ import annotations

import os
import re
import json
import calendar
import itertools
from collections import defaultdict
from datetime import datetime, timezone
from decimal import Decimal
from fractions import Fraction
from typing import Any, Dict, List, Optional

from services.company_entity_service import get_company_entity_type, pays_corporate_income_tax
from services.database import get_conn
from services.json_utils import json_dumps
from services.entry_service import save_entry
from services.llm import _uid
from core.money import CENT, ZERO, MoneyError, money, money_text, rate

SALARY_MONEY_FIELDS = {
    "base_salary", "social_security_base", "bonus", "allowance", "deduction",
    "personal_social_security", "personal_tax", "company_social_security",
    "personal_social_insurance", "personal_housing_fund",
    "company_social_insurance", "company_housing_fund",
    "net_salary", "total_cost", "special_additional_deduction",
}
NULLABLE_SALARY_MONEY_FIELDS = {"housing_fund_base"}

# 凭证来源指纹：计提/发放/缴社保/缴个税各一个，崩溃重试时凭指纹找回已建凭证，
# 避免"凭证已入账但工资表状态未更新"场景下重复入账（两段式写入的恢复机制）。
SOURCE_ACCRUAL = "salary_accrual"
SOURCE_PAY = "salary_pay"
SOURCE_SS = "salary_social"
SOURCE_HF = "salary_housing_fund"
SOURCE_TAX = "salary_iit"

ACTIVE_VOUCHER_STATUSES = {"posted", "pending_review"}

# ---------------------------------------------------------------------------
# 工资分录科目（与 data/chart_of_accounts.json 保持一致）
#
# 凭证闭环：G=应发工资, P=个人社保公积金, T=个人个税, C=单位社保公积金, net=G-P-T
#   计提  借 5602001/5602016/5602017/430100101  贷 221101/221102/221105/221104/2221012
#   发放  借 221101                    贷 1002
#   缴社保 借 221102 + 221104          贷 1002
#   缴公积金 借 221105 + 221104        贷 1002
#   缴个税 借 2221012                  贷 1002
# 个人代扣项是负债而非公司债权，使用 221104 应付职工薪酬-代扣社保公积金
# （个人社保与个人公积金的合并代扣口径，缴纳时分别与 221102/221105 同侧清账）。
# 221102 只承载单位社保，单位公积金单独走 221105；费用侧同理拆 5602016/5602017。
# ---------------------------------------------------------------------------
ACCT_ADMIN_SALARY = ("5602001", "管理人员职工薪酬")
ACCT_ADMIN_SOCIAL = ("5602016", "管理费用-单位社保")
ACCT_ADMIN_HOUSING = ("5602017", "管理费用-住房公积金")
# 名称必须等于 chart_of_accounts.json 里的定义（子科目名自带直接父级前缀）
ACCT_RD_PERSONNEL = ("430100101", "研发支出-费用化支出-人员人工")
ACCT_PAYROLL_SALARY = ("221101", "应付职工薪酬-工资")
ACCT_PAYROLL_COMPANY_SS = ("221102", "应付职工薪酬-单位社保")
ACCT_PAYROLL_HOUSING = ("221105", "应付职工薪酬-住房公积金")
ACCT_SS_WITHHELD = ("221104", "应付职工薪酬-代扣社保公积金")
ACCT_IIT_PAYABLE = ("2221012", "应交税费-应交个人所得税")
ACCT_BANK = ("1002", "银行存款")


def _line(account: tuple[str, str], amount: Decimal, *, rd: Optional[dict[str, Any]] = None) -> dict[str, Any]:
    """构造一条凭证分录行。金额向上取整到分，避免四舍五入尾差。"""
    line: dict[str, Any] = {
        "accountCode": account[0],
        "accountName": account[1],
        "amount": money(amount),
    }
    if rd:
        line["rdDetail"] = rd
    return line


def _split_pool(pool: Decimal, weights: List[Decimal]) -> List[Decimal]:
    """把一笔金额按权重拆成整数分，保证拆分结果合计精确等于 pool。

    逐项独立四舍五入会溢出：5000.00 × 33.3333% × 3 = 5000.01，多出的 1 分会
    把管理费用摊销压成负数、被 ``> ZERO`` 丢弃，最终借贷不平、整月无法计提。
    这里用最大余数法（Hamilton）：先按精确比例取整分，余数按小数部分从大到小
    （并列时索引小的优先）逐分补足，Σshares ≡ pool 恒成立。
    """
    total_cents = int((money(pool) / CENT).to_integral_value())
    if total_cents <= 0 or not weights:
        return [ZERO for _ in weights]
    fraction_weights = [Fraction(str(weight)) for weight in weights]
    total_weight = sum(fraction_weights, Fraction(0))
    if total_weight <= 0:
        return [ZERO for _ in weights]
    exact = [Fraction(total_cents) * weight / total_weight for weight in fraction_weights]
    shares = [int(value) for value in exact]
    remainder = total_cents - sum(shares)
    for index in sorted(
        range(len(weights)),
        key=lambda i: (-(exact[i] - shares[i]), i),
    )[:remainder]:
        shares[index] += 1
    return [Decimal(share).scaleb(-2).quantize(CENT) for share in shares]


def _fingerprint(kind: str, sheet_id: str, generation: int = 0) -> str:
    base = f"{kind}-{sheet_id}"
    return base if generation <= 0 else f"{base}-g{generation}"


async def _find_entry_by_source(company_id: str, source_type: str, external_key: str) -> Optional[Dict[str, Any]]:
    """按来源指纹找回已存在的凭证（id + status）。"""
    from sqlalchemy import select

    from db.models import JournalEntry, SourceTransaction
    from db.session import session_scope

    async with session_scope() as session:
        source_id = (
            await session.execute(
                select(SourceTransaction.id).where(
                    SourceTransaction.company_id == company_id,
                    SourceTransaction.source_type == source_type,
                    SourceTransaction.external_key == external_key,
                )
            )
        ).scalar_one_or_none()
        if not source_id:
            return None
        row = (
            await session.execute(
                select(JournalEntry.id, JournalEntry.status).where(
                    JournalEntry.company_id == company_id,
                    JournalEntry.source_transaction_id == source_id,
                )
            )
        ).first()
        if not row:
            return None
        return {"id": str(row[0]), "status": str(row[1])}


async def _entry_status(company_id: str, entry_id: Optional[str]) -> Optional[str]:
    if not entry_id:
        return None
    from sqlalchemy import select

    from db.models import JournalEntry
    from db.session import session_scope

    async with session_scope() as session:
        return (
            await session.execute(
                select(JournalEntry.status).where(
                    JournalEntry.company_id == company_id, JournalEntry.id == entry_id
                )
            )
        ).scalar_one_or_none()


async def _entry_statuses(company_id: str, entry_ids: list[Optional[str]]) -> dict[str, str]:
    ids = {str(entry_id) for entry_id in entry_ids if entry_id}
    if not ids:
        return {}
    from sqlalchemy import select

    from db.models import JournalEntry
    from db.session import session_scope

    async with session_scope() as session:
        rows = (
            await session.execute(
                select(JournalEntry.id, JournalEntry.status).where(
                    JournalEntry.company_id == company_id,
                    JournalEntry.id.in_(ids),
                )
            )
        ).all()
    return {str(row[0]): str(row[1]) for row in rows}


def _record_payment_vids(rec: Dict[str, Any]) -> list[str]:
    """读取单条工资记录关联的全部发放凭证 ID（兼容单列与 JSON 数组多笔拆单）。"""
    vids: list[str] = []
    raw_multi = rec.get("payment_voucher_ids")
    if isinstance(raw_multi, list):
        vids.extend(str(x).strip() for x in raw_multi if str(x or "").strip())
    elif isinstance(raw_multi, str) and raw_multi.strip():
        try:
            parsed = json.loads(raw_multi)
            if isinstance(parsed, list):
                vids.extend(str(x).strip() for x in parsed if str(x or "").strip())
        except ValueError:
            pass
    single = str(rec.get("payment_voucher_id") or "").strip()
    if single and single not in vids:
        vids.insert(0, single)
    return list(dict.fromkeys(vids))


def _format_record_payment_vids(vids: list[str]) -> tuple[Optional[str], Optional[str]]:
    """把活跃凭证 ID 列表编码为 (payment_voucher_id, payment_voucher_ids)。

    单笔保持 payment_voucher_ids 为 None，兼容既有单笔核销结构与 SQL JOIN。
    """
    clean = list(dict.fromkeys(str(v).strip() for v in vids if str(v or "").strip()))
    if not clean:
        return None, None
    return clean[0], (json.dumps(clean, ensure_ascii=False) if len(clean) > 1 else None)


async def _entry_payroll_debit_totals(company_id: str, entry_ids: list[Optional[str]]) -> dict[str, Decimal]:
    """查询发放凭证借记 221101 的真实金额（用于多笔拆单与部分冲销的准确核对）。"""
    ids = {str(entry_id) for entry_id in entry_ids if entry_id}
    if not ids:
        return {}
    from sqlalchemy import func, select
    from db.models import JournalLine
    from db.session import session_scope

    async with session_scope() as session:
        rows = (
            await session.execute(
                select(JournalLine.journal_entry_id, func.coalesce(func.sum(JournalLine.amount), 0))
                .where(
                    JournalLine.company_id == company_id,
                    JournalLine.journal_entry_id.in_(ids),
                    JournalLine.account_code == ACCT_PAYROLL_SALARY[0],
                    JournalLine.direction == "debit",
                )
                .group_by(JournalLine.journal_entry_id)
            )
        ).all()
    return {str(row[0]): money(row[1] or ZERO) for row in rows if money(row[1] or ZERO) > ZERO}


def _compute_record_payment_state(
    rec: Dict[str, Any],
    statuses: Dict[str, str],
    debit_totals: Dict[str, Decimal],
) -> tuple[list[str], Decimal, Decimal, bool]:
    """计算单条工资记录的有效发放凭证、已发金额、剩余未发金额及是否全额发放。"""
    rec_net = money(rec.get("net_salary") or ZERO)
    active_vids = [
        vid for vid in _record_payment_vids(rec)
        if statuses.get(vid) in ACTIVE_VOUCHER_STATUSES
    ]
    if not active_vids:
        return [], ZERO, max(rec_net, ZERO), rec_net <= ZERO
    is_legacy_single = len(active_vids) == 1 and not rec.get("payment_voucher_ids")
    if is_legacy_single:
        vid = active_vids[0]
        paid_amt = debit_totals[vid] if vid in debit_totals else rec_net
    else:
        paid_amt = ZERO
        for vid in active_vids:
            paid_amt = money(paid_amt + (debit_totals[vid] if vid in debit_totals else ZERO))
    paid_capped = min(paid_amt, rec_net) if rec_net > ZERO else paid_amt
    remaining = max(money(rec_net - paid_capped), ZERO)
    return active_vids, paid_capped, remaining, remaining == ZERO


def _generation(sheet: Dict[str, Any], column: str) -> int:
    try:
        return max(int(sheet.get(column) or 0), 0)
    except (TypeError, ValueError):
        return 0


async def _bump_generation(conn, sheet: Dict[str, Any], column: str) -> None:
    allowed = {
        "accrual_generation", "payment_generation", "ss_generation",
        "tax_generation", "hf_generation",
    }
    if column not in allowed:
        raise ValueError("invalid salary generation column")
    next_value = _generation(sheet, column) + 1
    await conn.execute(
        f"UPDATE salary_sheets SET {column} = ? WHERE id = ?",
        (next_value, sheet["id"]),
    )
    sheet[column] = next_value


def _housing_fund_amounts(
    base: Any,
    rates: Optional[dict[str, Decimal]] = None,
    *,
    housing_fund_base: Any = None,
) -> tuple[Decimal, Decimal]:
    """按账套费率算 (个人公积金, 单位公积金)。"""
    rates = rates or default_payroll_rates()
    base_amount = _effective_housing_fund_base(base, housing_fund_base)
    return (
        money(base_amount * rates["housingPersonal"]),
        money(base_amount * rates["housingCompany"]),
    )


# ---------------------------------------------------------------------------
# 账套级社保公积金费率
#
# config 里的 SOCIAL_*/HF_* 是全局 env，只能表达一套口径；但公积金比例随城市和
# 单位而定（杭州 5%~12%，常见 8%/12%）。若费率与实际不符，代扣合计拆分出来的
# 「缴公积金」凭证会少算、「缴社保」凭证会多算，与银行扣款对不上。
# 因此费率优先取账套档案 payload.payrollRates，缺省才回落 config。
# ---------------------------------------------------------------------------
PAYROLL_RATE_KEYS = ("socialPersonal", "socialCompany", "housingPersonal", "housingCompany")

# 全国主要省市社保标准费率（单位 / 个人）
PROVINCE_PAYROLL_RATES: dict[str, dict[str, Any]] = {
    "浙江": {
        "socialCompany": Decimal("0.262"),  # 养老16% + 医疗9.5% + 失业0.5% + 工伤0.2%
        "socialPersonal": Decimal("0.105"), # 养老8% + 医疗2% + 失业0.5%
        "name": "浙江省标准（含杭州、宁波等）",
    },
    "江苏": {
        "socialCompany": Decimal("0.242"),  # 养老16% + 医疗7% + 失业0.5% + 工伤0.7%
        "socialPersonal": Decimal("0.105"), # 养老8% + 医疗2% + 失业0.5%
        "name": "江苏省标准（含南京、苏州等）",
    },
    "北京": {
        "socialCompany": Decimal("0.265"),  # 养老16% + 医疗9.8% + 失业0.5% + 工伤0.2%
        "socialPersonal": Decimal("0.105"), # 养老8% + 医疗2% + 失业0.5%
        "name": "北京市标准",
    },
    "上海": {
        "socialCompany": Decimal("0.267"),  # 养老16% + 医疗10% + 失业0.5% + 工伤0.2%
        "socialPersonal": Decimal("0.105"), # 养老8% + 医疗2% + 失业0.5%
        "name": "上海市标准",
    },
    "广东": {
        "socialCompany": Decimal("0.227"),  # 养老16% + 医疗6% + 失业0.5% + 工伤0.2%
        "socialPersonal": Decimal("0.105"), # 养老8% + 医疗2% + 失业0.5%
        "name": "广东省标准",
    },
    "广州": {
        "socialCompany": Decimal("0.2285"), # 养老16% + 医疗6.85% + 失业0.2% + 工伤0.2%
        "socialPersonal": Decimal("0.102"), # 养老8% + 医疗2% + 失业0.2%
        "name": "广州市标准",
    },
    "深圳": {
        "socialCompany": Decimal("0.216"),  # 养老16% + 医疗5% + 失业0.4% + 工伤0.2%
        "socialPersonal": Decimal("0.102"), # 养老8% + 医疗2% + 失业0.2%
        "name": "深圳市标准",
    },
}

REGION_KEYWORDS = [
    ("深圳", "深圳"),
    ("广州", "广州"),
    ("杭州", "浙江"), ("宁波", "浙江"), ("温州", "浙江"), ("嘉兴", "浙江"),
    ("湖州", "浙江"), ("绍兴", "浙江"), ("金华", "浙江"), ("衢州", "浙江"),
    ("舟山", "浙江"), ("台州", "浙江"), ("丽水", "浙江"), ("浙江", "浙江"),
    ("北京", "北京"),
    ("上海", "上海"),
    ("南京", "江苏"), ("苏州", "江苏"), ("无锡", "江苏"), ("常州", "江苏"),
    ("南通", "江苏"), ("徐州", "江苏"), ("江苏", "江苏"),
    ("广东", "广东"), ("佛山", "广东"), ("东莞", "广东"), ("珠海", "广东"),
]


def match_region_from_company(company_payload: Any) -> Optional[str]:
    """从公司 payload (name, address, region, province, city 等) 匹配所在省市区域。"""
    if not isinstance(company_payload, dict):
        return None
    search_text = " ".join([
        str(company_payload.get("region") or ""),
        str(company_payload.get("province") or ""),
        str(company_payload.get("city") or ""),
        str(company_payload.get("address") or ""),
        str(company_payload.get("name") or ""),
    ])
    for keyword, region_key in REGION_KEYWORDS:
        if keyword in search_text:
            return region_key
    return None


def default_payroll_rates(region_or_company: Any = None) -> dict[str, Decimal]:
    """读取默认社保公积金比例。

    如果提供了公司 payload 或地域关键词，按注册地匹配标准费率（如浙江预设 26.2% / 10.5%）；
    未匹配到时回落系统基准（config 口径）。
    """
    from config import (
        HF_COMPANY_RATE,
        HF_PERSONAL_RATE,
        SOCIAL_COMPANY_RATE,
        SOCIAL_PERSONAL_RATE,
    )

    region_key = None
    if isinstance(region_or_company, str):
        for keyword, rk in REGION_KEYWORDS:
            if keyword in region_or_company:
                region_key = rk
                break
    elif isinstance(region_or_company, dict):
        region_key = match_region_from_company(region_or_company)

    if region_key and region_key in PROVINCE_PAYROLL_RATES:
        matched = PROVINCE_PAYROLL_RATES[region_key]
        return {
            "socialPersonal": matched["socialPersonal"],
            "socialCompany": matched["socialCompany"],
            "housingPersonal": rate(str(HF_PERSONAL_RATE)),
            "housingCompany": rate(str(HF_COMPANY_RATE)),
        }

    return {
        "socialPersonal": rate(str(SOCIAL_PERSONAL_RATE)),
        "socialCompany": rate(str(SOCIAL_COMPANY_RATE)),
        "housingPersonal": rate(str(HF_PERSONAL_RATE)),
        "housingCompany": rate(str(HF_COMPANY_RATE)),
    }


def _merge_payroll_rates(raw: Any, defaults: Optional[dict[str, Decimal]] = None) -> dict[str, Decimal]:
    """把账套档案里的费率覆盖到默认口径上；非法值静默忽略（保留默认）。"""
    merged = dict(defaults or default_payroll_rates())
    if isinstance(raw, str):
        try:
            raw = json.loads(raw or "{}")
        except (TypeError, ValueError):
            raw = {}
    if not isinstance(raw, dict):
        return merged
    for key in PAYROLL_RATE_KEYS:
        if raw.get(key) is None:
            continue
        try:
            value = rate(str(raw[key]))
        except ValueError:
            continue
        # 比例必须落在 [0, 1]；0 表示该险种不缴（如无公积金）
        if ZERO <= value <= Decimal("1"):
            merged[key] = value
    return merged


async def load_payroll_rates(conn, company_id: str) -> dict[str, Decimal]:
    """读账套级社保公积金费率，未自定义时优先按注册地预设（如浙江 26.2%/10.5%），缺省回落系统基准。"""
    cursor = await conn.execute(
        "SELECT payload FROM auth_companies WHERE company_id = ?", (company_id,)
    )
    row = await cursor.fetchone()
    if not row:
        return default_payroll_rates()
    payload = row["payload"]
    if isinstance(payload, str):
        try:
            payload = json.loads(payload or "{}")
        except (TypeError, ValueError):
            payload = {}
    if not isinstance(payload, dict):
        return default_payroll_rates()
    defaults = default_payroll_rates(payload)
    custom_rates = payload.get("payrollRates")
    if custom_rates:
        return _merge_payroll_rates(custom_rates, defaults=defaults)
    return defaults


async def get_payroll_rates(company_id: str) -> dict[str, Any]:
    await _ensure_db_ready()
    conn = await get_conn()
    try:
        cursor = await conn.execute(
            "SELECT payload FROM auth_companies WHERE company_id = ?", (company_id,)
        )
        row = await cursor.fetchone()
        payload = {}
        if row and row["payload"]:
            try:
                payload = json.loads(row["payload"]) if isinstance(row["payload"], str) else row["payload"]
            except (TypeError, ValueError):
                payload = {}
        defaults = default_payroll_rates(payload)
        custom_rates = payload.get("payrollRates") if isinstance(payload, dict) else None
        if custom_rates:
            rates = _merge_payroll_rates(custom_rates, defaults=defaults)
        else:
            rates = defaults
    finally:
        await conn.close()

    matched_region = match_region_from_company(payload) if isinstance(payload, dict) else None
    region_desc = PROVINCE_PAYROLL_RATES[matched_region]["name"] if matched_region in PROVINCE_PAYROLL_RATES else "系统默认基准"

    return {
        "rates": {key: str(value) for key, value in rates.items()},
        "defaults": {key: str(value) for key, value in defaults.items()},
        "isCustomized": custom_rates is not None,
        "region": matched_region or "default",
        "regionDesc": region_desc,
    }


async def save_payroll_rates(company_id: str, updates: dict[str, Any]) -> dict[str, Any]:
    """保存账套级费率；只接受 PAYROLL_RATE_KEYS 内的键。"""
    await _ensure_db_ready()
    conn = await get_conn()
    try:
        cursor = await conn.execute(
            "SELECT payload FROM auth_companies WHERE company_id = ?", (company_id,)
        )
        row = await cursor.fetchone()
        if not row:
            raise ValueError("账套不存在")
        payload = row["payload"]
        if isinstance(payload, str):
            try:
                payload = json.loads(payload or "{}")
            except (TypeError, ValueError):
                payload = {}
        if not isinstance(payload, dict):
            payload = {}

        current = _merge_payroll_rates(
            payload.get("payrollRates"), defaults=default_payroll_rates(payload)
        )
        merged = dict(current)
        for key in PAYROLL_RATE_KEYS:
            if updates.get(key) is None:
                continue
            try:
                value = rate(str(updates[key]))
            except ValueError as exc:
                raise ValueError("费率格式无效，请填写 0~1 之间的小数") from exc
            if not (ZERO <= value <= Decimal("1")):
                raise ValueError("费率必须落在 0~1 之间（如 8% 填 0.08）")
            merged[key] = value

        payload["payrollRates"] = {key: str(value) for key, value in merged.items()}
        payload["updated_at"] = _now_iso()
        await conn.execute(
            "UPDATE auth_companies SET payload = ?, updated_at = ? WHERE company_id = ?",
            (json_dumps(payload), payload["updated_at"], company_id),
        )
        await conn.commit()
    finally:
        await conn.close()
    return await get_payroll_rates(company_id)


TAX_RATES_VL_PROMPT = """你是一个专业的中国财税与社保公积金专家。
请仔细识别用户上传的税务局社保核定表/缴费明细截图中的表格每一行：
表格通常包含：费种、征收品目、征收子目、缴费基数、费率等列。

请仔细对齐每一行的【征收品目】与最后一列的【费率】：
- 区分是单位缴还是职工个人缴（看征收品目或征收子目中是否有"单位缴纳"或"个人/职工缴纳"）
- 提取最后一列的真实费率（如 16.0000% 为 0.16，8.0000% 为 0.08，9.5000% 为 0.095，2.0000% 为 0.02，0.5000% 为 0.005，0.2000% 为 0.002）。切勿将其他列的数字看错。

请严格返回以下 JSON 格式（不要包含任何 markdown 代码块标记以外的文字）：
{
  "province": "浙江省",
  "items": [
    {"name": "企业职工基本养老保险费", "payer": "company", "rate": 0.16, "ratePercent": "16%"},
    {"name": "企业职工基本养老保险费", "payer": "personal", "rate": 0.08, "ratePercent": "8%"},
    {"name": "失业保险费", "payer": "company", "rate": 0.005, "ratePercent": "0.5%"},
    {"name": "失业保险费", "payer": "personal", "rate": 0.005, "ratePercent": "0.5%"},
    {"name": "基本医疗保险费", "payer": "company", "rate": 0.095, "ratePercent": "9.5%"},
    {"name": "基本医疗保险费", "payer": "personal", "rate": 0.02, "ratePercent": "2%"},
    {"name": "工伤保险费", "payer": "company", "rate": 0.002, "ratePercent": "0.2%"}
  ],
  "socialCompany": 0.262,
  "socialPersonal": 0.105,
  "housingCompany": 0.0,
  "housingPersonal": 0.0,
  "summary": "单位社保合计 26.2%（养老16% + 医疗9.5% + 失业0.5% + 工伤0.2%），个人社保合计 10.5%（养老8% + 医疗2% + 失业0.5%）"
}
"""


async def parse_tax_rates_screenshot(
    image_data_url: str,
    user_id: Optional[str] = None,
    company_id: Optional[str] = None,
) -> Dict[str, Any]:
    """通过多模态视觉模型直接识别税务局社保核定表/缴费明细截图。"""
    import asyncio
    from services.llm import chat_vision_json

    result = await asyncio.to_thread(
        chat_vision_json,
        TAX_RATES_VL_PROMPT,
        image_data_url,
        # 模型名由 QWEN_VL_MODEL 决定，禁止硬编码：生产切到 DeepSeek 等供应商时
        # 写死 qwen-vl-ocr 会直接 400（模型不存在）。
        max_tokens=2048,
        scene="tax_rates_ocr",
        user_id=user_id,
        company_id=company_id,
    )
    if not isinstance(result, dict):
        raise ValueError("模型未返回合法的识别结果")

    items = result.get("items") or []
    social_company = float(result.get("socialCompany") or 0)
    social_personal = float(result.get("socialPersonal") or 0)
    housing_company = float(result.get("housingCompany") or 0)
    housing_personal = float(result.get("housingPersonal") or 0)
    summary = str(result.get("summary") or "")
    province = str(result.get("province") or "通用")

    return {
        "success": True,
        "province": province,
        "socialCompany": round(social_company, 4),
        "socialPersonal": round(social_personal, 4),
        "housingCompany": round(housing_company, 4),
        "housingPersonal": round(housing_personal, 4),
        "summary": summary,
        "items": items,
    }


async def recalculate_draft_withholdings(
    company_id: str,
    month: str,
    *,
    employee_ids: Optional[list[str]] = None,
    ignore_non_draft: bool = False,
) -> Dict[str, Any]:
    """按账套费率或员工最新档案重算草稿工资表的社保、公积金与累计预扣个税并回写实发/成本。

    改了比例、缴费基数或专项附加扣除但工资表里存的还是旧数时，个税与「缴公积金/缴社保」金额仍然是错的。
    已计提/已发放的月份一律不动（凭证已入账，要改必须先冲销计提）。
    传入 employee_ids 时仅重算指定员工行（含个税，不动其他员工），同时跨全表所有行汇总新的公积金合计数。
    """
    await _ensure_db_ready()
    conn: Any = None
    sheet_id: Optional[str] = None
    iit_items: list[Dict[str, Any]] = []
    try:
        conn = await get_conn()
        await _assert_salary_month_in_book_range(conn, company_id, month)
        cursor = await conn.execute(
            "SELECT * FROM salary_sheets WHERE company_id = ? AND month = ?",
            (company_id, month),
        )
        row = await cursor.fetchone()
        if not row:
            if ignore_non_draft:
                return {}
            raise ValueError("该月工资表不存在")
        sheet = await _sync_sheet_lifecycle(conn, dict(row))
        if str(sheet.get("status") or "draft") != "draft":
            if ignore_non_draft:
                return await get_or_create_salary_sheet(company_id, month)
            raise ValueError("已计提的工资表不能按新比例重算，请先冲销计提凭证")

        sheet_id = str(sheet["id"])
        rates = await load_payroll_rates(conn, company_id)
        cursor = await conn.execute(
            "SELECT sr.id, sr.employee_id, sr.base_salary, sr.bonus, sr.allowance, sr.deduction, "
            "sr.personal_tax, sr.personal_housing_fund, sr.company_housing_fund, "
            "e.social_security_base, e.housing_fund_base "
            "FROM salary_records sr JOIN employees e ON e.id = sr.employee_id "
            "WHERE sr.sheet_id = ?",
            (sheet_id,),
        )
        records = [dict(r) for r in await cursor.fetchall()]
        target_emp_ids = {str(eid) for eid in employee_ids} if employee_ids else None
        now = _now_iso()
        tot_p_hf = ZERO
        tot_c_hf = ZERO
        for record in records:
            if target_emp_ids is not None and str(record["employee_id"]) not in target_emp_ids:
                if record.get("personal_housing_fund") is not None and record.get("company_housing_fund") is not None:
                    tot_p_hf = money(tot_p_hf + money(record["personal_housing_fund"], allow_negative=False))
                    tot_c_hf = money(tot_c_hf + money(record["company_housing_fund"], allow_negative=False))
                else:
                    _, p_hf, _, c_hf = calculate_initial_withholdings(
                        record["social_security_base"],
                        rates,
                        housing_fund_base=record.get("housing_fund_base"),
                    )
                    tot_p_hf = money(tot_p_hf + p_hf)
                    tot_c_hf = money(tot_c_hf + c_hf)
                continue

            p_si, p_hf, c_si, c_hf = calculate_initial_withholdings(
                record["social_security_base"],
                rates,
                housing_fund_base=record.get("housing_fund_base"),
            )
            pers_ss = money(p_si + p_hf)
            comp_ss = money(c_si + c_hf)
            tot_p_hf = money(tot_p_hf + p_hf)
            tot_c_hf = money(tot_c_hf + c_hf)
            gross = money(
                money(record["base_salary"])
                + money(record["bonus"])
                + money(record["allowance"])
                - money(record["deduction"])
            )
            net = money(gross - pers_ss - money(record["personal_tax"]))
            cost = money(gross + comp_ss)
            await conn.execute(
                "UPDATE salary_records SET personal_social_security = ?, "
                "company_social_security = ?, net_salary = ?, total_cost = ?, "
                "personal_housing_fund = ?, company_housing_fund = ?, updated_at = ? "
                "WHERE id = ? AND sheet_id = ?",
                (pers_ss, comp_ss, net, cost, p_hf, c_hf, now, record["id"], sheet_id),
            )
            iit_items.append({
                "employeeId": str(record["employee_id"]),
                "gross": max(gross, ZERO),
                "withheld": max(pers_ss, ZERO),
            })
        await conn.execute(
            "UPDATE salary_sheets SET personal_housing_fund_total = ?, "
            "company_housing_fund_total = ?, updated_at = ? WHERE id = ?",
            (tot_p_hf, tot_c_hf, now, sheet_id),
        )
        await conn.commit()
    finally:
        if conn is not None:
            await conn.close()
            conn = None

    if sheet_id and iit_items:
        # 外层连接已释放，再走累计预扣个税重算，避免 SQLite 双连接锁库
        await _apply_auto_iit_and_carry_rd_allocations(
            company_id,
            month,
            sheet_id,
            None,
            iit_items,
            [],
        )
    return await get_or_create_salary_sheet(company_id, month)


async def sync_draft_sheet_roster(
    company_id: str,
    month: str,
    *,
    employee_ids: Optional[list[str]] = None,
    ignore_non_draft: bool = False,
) -> Dict[str, Any]:
    """把花名册最新档案同步进指定月份的草稿工资表。

    - 基本工资、姓名先对齐花名册，随后由 ``recalculate_draft_withholdings``
      按最新基数重算五险一金、个税、实发与总成本；
    - 奖金、补助、考勤扣款保留草稿里的人工值，不做覆盖；
    - 花名册已归档、或入职日期晚于该月的员工，从草稿中移除（只删草稿行）；
    - 花名册有、工资表缺失的在职员工按上月承接规则补行；
    - 已计提/已发放的月份一律不动（凭证已入账，需先冲销计提）。
    """
    await _ensure_db_ready()
    conn = await get_conn()
    removed_ids: list[str] = []
    try:
        await _assert_salary_month_in_book_range(conn, company_id, month)
        cursor = await conn.execute(
            "SELECT * FROM salary_sheets WHERE company_id = ? AND month = ?",
            (company_id, month),
        )
        sheet_row = await cursor.fetchone()
        if not sheet_row:
            if ignore_non_draft:
                return {}
            raise ValueError("该月工资表不存在")
        sheet = await _sync_sheet_lifecycle(conn, dict(sheet_row))
        if str(sheet.get("status") or "draft") != "draft":
            if ignore_non_draft:
                return await get_or_create_salary_sheet(company_id, month)
            raise ValueError("已计提的工资表不能按花名册刷新，请先冲销计提凭证")
        sheet_id = str(sheet["id"])
        target = {str(eid) for eid in employee_ids} if employee_ids else None

        cursor = await conn.execute(
            "SELECT * FROM employees WHERE company_id = ?",
            (company_id,),
        )
        employees = {str(emp["id"]): dict(emp) for emp in await cursor.fetchall()}

        cursor = await conn.execute(
            "SELECT * FROM salary_records WHERE sheet_id = ?",
            (sheet_id,),
        )
        records = [dict(rec) for rec in await cursor.fetchall()]
        existing_ids = {str(rec["employee_id"]) for rec in records}
        now = _now_iso()

        # 1) 既有行：对齐姓名/基本工资；已离职或未到入职月的从草稿移除
        for record in records:
            eid = str(record["employee_id"])
            if target is not None and eid not in target:
                continue
            emp = employees.get(eid)
            if emp is None or not bool(emp.get("is_active")) or not _employed_in_month(emp, month):
                await conn.execute(
                    "DELETE FROM salary_records WHERE id = ? AND sheet_id = ?",
                    (record["id"], sheet_id),
                )
                removed_ids.append(eid)
                continue
            new_name = str(emp.get("name") or record.get("employee_name") or "")
            new_base = money(emp.get("base_salary") or ZERO, allow_negative=False)
            if (
                new_name != str(record.get("employee_name") or "")
                or money(record.get("base_salary") or ZERO, allow_negative=False) != new_base
            ):
                await conn.execute(
                    "UPDATE salary_records SET employee_name = ?, base_salary = ?, updated_at = ? "
                    "WHERE id = ? AND sheet_id = ?",
                    (new_name, new_base, now, record["id"], sheet_id),
                )

        # 2) 花名册有、工资表缺失的在职员工按上月承接规则补行（幂等）
        rates = await load_payroll_rates(conn, company_id)
        prev_records: Dict[str, Dict[str, Any]] = {}
        cursor_prev = await conn.execute(
            "SELECT id FROM salary_sheets WHERE company_id = ? AND month < ? ORDER BY month DESC LIMIT 1",
            (company_id, month),
        )
        prev_row = await cursor_prev.fetchone()
        if prev_row:
            cursor_prev_recs = await conn.execute(
                "SELECT * FROM salary_records WHERE sheet_id = ?",
                (prev_row["id"],),
            )
            prev_records = {
                str(rec["employee_id"]): dict(rec) for rec in await cursor_prev_recs.fetchall()
            }
        for eid, emp in employees.items():
            if target is not None and eid not in target:
                continue
            if eid in existing_ids:
                continue
            if not bool(emp.get("is_active")) or not _employed_in_month(emp, month):
                continue
            (
                base_sal, bonus, allowance, deduction,
                pers_ss, comp_ss, pers_tax, _gross,
                pers_hf, comp_hf, _pers_si, _comp_si,
                net_sal, tot_cost,
            ) = _carry_forward_or_init_record(emp, prev_records.get(eid), rates)
            rec_id = f"srec-{_uid()}"
            await conn.execute(
                "INSERT INTO salary_records (id, sheet_id, employee_id, employee_name, base_salary, bonus, allowance, deduction, personal_social_security, personal_tax, company_social_security, net_salary, total_cost, personal_housing_fund, company_housing_fund, created_at, updated_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    rec_id, sheet_id, eid, emp["name"], base_sal, bonus, allowance, deduction,
                    pers_ss, pers_tax, comp_ss, net_sal, tot_cost, pers_hf, comp_hf, now, now,
                ),
            )
        await conn.execute("UPDATE salary_sheets SET updated_at = ? WHERE id = ?", (now, sheet_id))

        await conn.commit()
    finally:
        await conn.close()

    if removed_ids:
        # 研发工时分配若仍挂在校外员工上，计提会直接报错；随草稿行一起清掉。
        await _delete_rd_allocations_for_employees(company_id, month, removed_ids)

    return await recalculate_draft_withholdings(
        company_id,
        month,
        employee_ids=employee_ids,
        ignore_non_draft=ignore_non_draft,
    )


async def _delete_rd_allocations_for_employees(
    company_id: str,
    month: str,
    employee_ids: list[str],
) -> None:
    """删除指定月份、指定员工的研发工时分配（草稿行被移除后的清理）。"""
    if not employee_ids:
        return
    from sqlalchemy import delete

    from db.models import RdSalaryAllocation
    from db.session import session_scope

    async with session_scope() as session:
        await session.execute(
            delete(RdSalaryAllocation).where(
                RdSalaryAllocation.company_id == company_id,
                RdSalaryAllocation.month == month,
                RdSalaryAllocation.employee_id.in_([str(eid) for eid in employee_ids]),
            )
        )


async def _roster_sync_diff(
    conn,
    company_id: str,
    month: str,
    records: list[Dict[str, Any]],
) -> Dict[str, Any]:
    """比对草稿工资表与花名册，返回待同步的变更、补入与移除清单（只读）。"""
    rates = await load_payroll_rates(conn, company_id)
    cursor = await conn.execute(
        "SELECT * FROM employees WHERE company_id = ?",
        (company_id,),
    )
    employees = {str(emp["id"]): dict(emp) for emp in await cursor.fetchall()}

    changes: list[Dict[str, Any]] = []
    removals: list[Dict[str, Any]] = []
    covered: set[str] = set()
    for record in records:
        eid = str(record["employee_id"])
        emp = employees.get(eid)
        if emp is None or not bool(emp.get("is_active")) or not _employed_in_month(emp, month):
            reason = "已离职归档" if emp is not None and not bool(emp.get("is_active")) else "不在本月在职范围"
            removals.append({
                "employeeId": eid,
                "employeeName": str(record.get("employee_name") or ""),
                "reason": reason,
            })
            continue
        covered.add(eid)
        fields: list[Dict[str, str]] = []
        from_name = str(record.get("employee_name") or "")
        to_name = str(emp.get("name") or "")
        if from_name != to_name:
            fields.append({"key": "employee_name", "label": "姓名", "from": from_name, "to": to_name})
        from_base = money(record.get("base_salary") or ZERO, allow_negative=False)
        to_base = money(emp.get("base_salary") or ZERO, allow_negative=False)
        if from_base != to_base:
            fields.append({
                "key": "base_salary", "label": "基本工资",
                "from": money_text(from_base), "to": money_text(to_base),
            })
        p_si, p_hf, c_si, c_hf = calculate_initial_withholdings(
            emp.get("social_security_base") or ZERO,
            rates,
            housing_fund_base=emp.get("housing_fund_base"),
        )
        expected_personal = money(p_si + p_hf)
        expected_company = money(c_si + c_hf)
        current_personal = money(record.get("personal_social_security") or ZERO, allow_negative=False)
        current_company = money(record.get("company_social_security") or ZERO, allow_negative=False)
        if current_personal != expected_personal:
            fields.append({
                "key": "personal_social_security", "label": "个人五险一金",
                "from": money_text(current_personal), "to": money_text(expected_personal),
            })
        if current_company != expected_company:
            fields.append({
                "key": "company_social_security", "label": "单位五险一金",
                "from": money_text(current_company), "to": money_text(expected_company),
            })
        if fields:
            changes.append({
                "employeeId": eid,
                "employeeName": to_name or from_name,
                "fields": fields,
            })

    additions = [
        {"employeeId": eid, "employeeName": str(emp.get("name") or "")}
        for eid, emp in employees.items()
        if eid not in covered
        and bool(emp.get("is_active"))
        and _employed_in_month(emp, month)
    ]
    return {
        "changes": changes,
        "additions": additions,
        "removals": removals,
        "total": len(changes) + len(additions) + len(removals),
    }


def _roster_structural_count(diff: Dict[str, Any]) -> int:
    """只把姓名/基本工资/增删行算作「结构变化」，人工微调五险一金不算陈旧。"""
    structural = len(diff.get("additions") or []) + len(diff.get("removals") or [])
    for change in diff.get("changes") or []:
        if any(f.get("key") in {"employee_name", "base_salary"} for f in change.get("fields") or []):
            structural += 1
    return structural


async def _compute_roster_sync_summary(
    conn, sheet: Dict[str, Any], records: list[Dict[str, Any]]
) -> Optional[Dict[str, Any]]:
    """草稿工资表相对花名册的陈旧摘要：结构变化数，用于提示「按花名册刷新」。"""
    if str(sheet.get("status") or "draft") != "draft":
        return None
    company_id = str(sheet["company_id"])
    month = str(sheet["month"])
    start = await _book_start_month(conn, company_id)
    if start and month[:7] < start:
        return None
    diff = await _roster_sync_diff(conn, company_id, month, records)
    count = _roster_structural_count(diff)
    return {"stale": count > 0, "count": count}


async def preview_roster_sync(company_id: str, month: str) -> Dict[str, Any]:
    """只读预览：本月草稿工资表按花名册刷新时会发生哪些变化。"""
    await _ensure_db_ready()
    conn = await get_conn()
    try:
        await _assert_salary_month_in_book_range(conn, company_id, month)
        cursor = await conn.execute(
            "SELECT * FROM salary_sheets WHERE company_id = ? AND month = ?",
            (company_id, month),
        )
        sheet_row = await cursor.fetchone()
        if not sheet_row:
            return {
                "canSync": False,
                "status": "missing",
                "reason": "该月工资表尚未创建",
                "changes": [], "additions": [], "removals": [], "total": 0,
            }
        sheet = await _sync_sheet_lifecycle(conn, dict(sheet_row))
        status = str(sheet.get("status") or "draft")
        if status != "draft":
            return {
                "canSync": False,
                "status": status,
                "reason": "已计提或已发放的工资表不能按花名册刷新，请先冲销计提凭证",
                "changes": [], "additions": [], "removals": [], "total": 0,
            }
        cursor_recs = await conn.execute(
            "SELECT * FROM salary_records WHERE sheet_id = ?",
            (sheet["id"],),
        )
        records = [dict(rec) for rec in await cursor_recs.fetchall()]
        diff = await _roster_sync_diff(conn, company_id, month, records)
        return {"canSync": True, "status": status, **diff}
    finally:
        await conn.close()


async def remove_employee_from_draft_sheet(
    company_id: str, month: str, employee_id: str
) -> str:
    """离职归档时从指定月份草稿工资表移除该员工行；非草稿不动。

    返回 ``removed`` / ``not_in_sheet`` / ``not_draft`` / ``read_only`` / ``no_sheet``，
    供前端给出「已从本月草稿移除」或「本月已计提未改动」的明确提示。
    """
    await _ensure_db_ready()
    conn = await get_conn()
    removed = False
    result = "no_sheet"
    try:
        start = await _book_start_month(conn, company_id)
        if start and month[:7] < start:
            return "read_only"
        cursor = await conn.execute(
            "SELECT * FROM salary_sheets WHERE company_id = ? AND month = ?",
            (company_id, month),
        )
        sheet_row = await cursor.fetchone()
        if not sheet_row:
            result = "no_sheet"
        else:
            sheet = await _sync_sheet_lifecycle(conn, dict(sheet_row))
            if str(sheet.get("status") or "draft") != "draft":
                result = "not_draft"
            else:
                deleted = await conn.execute(
                    "DELETE FROM salary_records WHERE sheet_id = ? AND employee_id = ?",
                    (sheet["id"], employee_id),
                )
                if deleted.rowcount == 0:
                    result = "not_in_sheet"
                else:
                    removed = True
                    cursor_recs = await conn.execute(
                        "SELECT * FROM salary_records WHERE sheet_id = ?",
                        (sheet["id"],),
                    )
                    records = [dict(rec) for rec in await cursor_recs.fetchall()]
                    personal_hf, company_hf = await _housing_fund_totals(conn, sheet, records)
                    await conn.execute(
                        "UPDATE salary_sheets SET personal_housing_fund_total = ?, "
                        "company_housing_fund_total = ?, updated_at = ? WHERE id = ?",
                        (personal_hf, company_hf, _now_iso(), sheet["id"]),
                    )
                    await conn.commit()
                    result = "removed"
    finally:
        await conn.close()

    if removed:
        await _delete_rd_allocations_for_employees(company_id, month, [employee_id])
    return result



def _expected_withholding(
    base: Decimal,
    rates: dict[str, Decimal],
    *,
    company: bool = False,
    housing_fund_base: Optional[Decimal] = None,
) -> tuple[Decimal, Decimal]:
    """按账套费率算 (社保, 公积金) 期望额，用于把合并列拆回社保与公积金。"""
    hf_base = base if housing_fund_base is None else money(housing_fund_base, allow_negative=False)
    if company:
        return (
            money(base * rates["socialCompany"]),
            money(hf_base * rates["housingCompany"]),
        )
    return (
        money(base * rates["socialPersonal"]),
        money(hf_base * rates["housingPersonal"]),
    )


def _split_withheld(total: Decimal, ss_expected: Decimal, hf_expected: Decimal) -> tuple[Decimal, Decimal]:
    """把「社保公积金」合计拆成 (社保, 公积金)。

    界面只有一列合计数（历史设计），拆回两项才能分别生成缴社保 / 缴公积金凭证。
    旧实现取 ``min(公积金期望, 合计)``：当录入合计小于公积金期望时会把社保压成 0，
    且费率填错（例如实际 12%、配置 8%）时会整体偏到社保侧。这里改为按期望比例
    缩放分摊，保证「社保 + 公积金 ≡ 合计」恒成立，费率正确时即精确等于实际。
    """
    total = money(total)
    if total <= ZERO:
        return ZERO, ZERO
    ss_expected = money(ss_expected, allow_negative=False)
    hf_expected = money(hf_expected, allow_negative=False)
    expected = ss_expected + hf_expected
    if hf_expected <= ZERO or expected <= ZERO:
        return total, ZERO
    if ss_expected <= ZERO:
        return ZERO, total
    hf_part = money(total * hf_expected / expected)
    if hf_part > total:
        hf_part = total
    return money(total - hf_part), hf_part


async def _per_employee_housing_fund_parts(
    conn, sheet: Dict[str, Any], records: list[Dict[str, Any]]
) -> tuple[list[tuple[Decimal, Decimal]], Decimal, Decimal]:
    """逐员工把「社保公积金」合并列拆回 (个人公积金, 单位公积金)。

    拆分按缴费基数与账套费率的期望额比例缩放（_split_withheld），恒等式
    社保 + 公积金 ≡ 合计 逐员工成立。返回按 records 顺序对齐的列表及合计。
    计提凭证拆 221102/221105 贷方与 5602016/5602017 借方、缴纳凭证拆借方
    都以这里的结果为唯一口径。
    """
    personal_total = money(sum((money(r["personal_social_security"]) for r in records), ZERO))
    company_total = money(sum((money(r["company_social_security"]) for r in records), ZERO))
    if personal_total <= ZERO and company_total <= ZERO:
        return [(ZERO, ZERO)] * len(records), ZERO, ZERO

    rates = await load_payroll_rates(conn, str(sheet["company_id"]))
    employee_ids = sorted({str(r["employee_id"]) for r in records})
    emp_bases: dict[str, tuple[Any, Any]] = {}
    if employee_ids:
        placeholders = ", ".join("?" for _ in employee_ids)
        rows = await (
            await conn.execute(
                f"SELECT id, social_security_base, housing_fund_base FROM employees WHERE company_id = ? AND id IN ({placeholders})",
                [sheet["company_id"], *employee_ids]
            )
        ).fetchall()
        emp_bases = {
            str(row["id"]): (row["social_security_base"], row["housing_fund_base"])
            for row in rows
        }

    parts: list[tuple[Decimal, Decimal]] = []
    personal_hf = ZERO
    company_hf = ZERO
    for record in records:
        if record.get("personal_housing_fund") is not None and record.get("company_housing_fund") is not None:
            personal_part = money(record["personal_housing_fund"], allow_negative=False)
            company_part = money(record["company_housing_fund"], allow_negative=False)
            p_tot = money(record.get("personal_social_security") or ZERO)
            c_tot = money(record.get("company_social_security") or ZERO)
            if personal_part > p_tot:
                personal_part = p_tot
            if company_part > c_tot:
                company_part = c_tot
        else:
            ss_raw, hf_raw = emp_bases.get(str(record["employee_id"]), (ZERO, None))
            ss_base = _clamp_ss_base(money(ss_raw or ZERO, allow_negative=False))
            hf_base = _effective_housing_fund_base(ss_raw or ZERO, hf_raw)
            ss_personal, hf_personal = _expected_withholding(
                ss_base, rates, housing_fund_base=hf_base
            )
            _, personal_part = _split_withheld(
                money(record["personal_social_security"]), ss_personal, hf_personal
            )
            ss_company, hf_company = _expected_withholding(
                ss_base, rates, company=True, housing_fund_base=hf_base
            )
            _, company_part = _split_withheld(
                money(record["company_social_security"]), ss_company, hf_company
            )
        parts.append((personal_part, company_part))
        personal_hf = money(personal_hf + personal_part)
        company_hf = money(company_hf + company_part)
    return parts, personal_hf, company_hf


async def _housing_fund_totals(
    conn, sheet: Dict[str, Any], records: list[Dict[str, Any]]
) -> tuple[Decimal, Decimal]:
    personal_total = money(sum((money(r["personal_social_security"]) for r in records), ZERO))
    company_total = money(sum((money(r["company_social_security"]) for r in records), ZERO))
    stored_personal = money(sheet.get("personal_housing_fund_total") or ZERO)
    stored_company = money(sheet.get("company_housing_fund_total") or ZERO)
    has_explicit_hf = any(
        r.get("personal_housing_fund") is not None or r.get("company_housing_fund") is not None
        for r in records
    )
    if not has_explicit_hf and (stored_personal > ZERO or stored_company > ZERO):
        return min(stored_personal, personal_total), min(stored_company, company_total)
    if personal_total <= ZERO and company_total <= ZERO:
        return ZERO, ZERO

    _, personal_hf, company_hf = await _per_employee_housing_fund_parts(conn, sheet, records)
    if personal_hf != stored_personal or company_hf != stored_company:
        await conn.execute(
            "UPDATE salary_sheets SET personal_housing_fund_total = ?, company_housing_fund_total = ? WHERE id = ?",
            (personal_hf, company_hf, sheet["id"]),
        )
        sheet["personal_housing_fund_total"] = personal_hf
        sheet["company_housing_fund_total"] = company_hf
    return personal_hf, company_hf


async def _sync_sheet_lifecycle(conn, sheet: Dict[str, Any]) -> Dict[str, Any]:
    """按凭证真实状态修复工资表，而不是相信可能过期的 status 字段。

    删除草稿、冲销凭证、驳回/删除审核单都会让凭证脱离 posted/pending_review。
    此时清空对应凭证 ID、推进 generation，让下次计提/发放使用新指纹，避免丢失后
    永远无法重做；同时把工资表退回可操作状态。
    """
    company_id = str(sheet["company_id"])
    id_columns = {
        "accrual": "accrual_voucher_id",
        "payment": "payment_voucher_id",
        "ss": "ss_paid_voucher_id",
        "hf": "hf_paid_voucher_id",
        "tax": "tax_paid_voucher_id",
    }
    generation_columns = {
        "accrual": "accrual_generation",
        "payment": "payment_generation",
        "ss": "ss_generation",
        "hf": "hf_generation",
        "tax": "tax_generation",
    }
    cursor_recs = await conn.execute(
        "SELECT id, employee_name, net_salary, payment_voucher_id, payment_voucher_ids, payment_generation "
        "FROM salary_records WHERE sheet_id = ?",
        (sheet["id"],),
    )
    rec_rows = [dict(r) for r in await cursor_recs.fetchall()]
    all_voucher_ids = [sheet.get(column) for column in id_columns.values()]
    for r in rec_rows:
        all_voucher_ids.extend(_record_payment_vids(r))
    statuses = await _entry_statuses(company_id, all_voucher_ids)
    status_of = {
        key: statuses.get(str(sheet.get(column))) if sheet.get(column) else None
        for key, column in id_columns.items()
    }

    now = _now_iso()
    updates: dict[str, Any] = {}
    for key, column in id_columns.items():
        if sheet.get(column) and status_of[key] not in ACTIVE_VOUCHER_STATUSES:
            await _bump_generation(conn, sheet, generation_columns[key])
            updates[column] = None
            sheet[column] = None
            status_of[key] = None

    cleared_rec_ids: dict[str, dict[str, Any]] = {}
    for rec in rec_rows:
        orig_vids = _record_payment_vids(rec)
        active_vids = [vid for vid in orig_vids if statuses.get(vid) in ACTIVE_VOUCHER_STATUSES]
        if active_vids != orig_vids:
            next_single, next_multi = _format_record_payment_vids(active_vids)
            next_gen = int(rec.get("payment_generation") or 0) + 1
            await conn.execute(
                "UPDATE salary_records SET payment_voucher_id = ?, payment_voucher_ids = ?, payment_generation = ?, updated_at = ? "
                "WHERE id = ?",
                (next_single, next_multi, next_gen, now, rec["id"]),
            )
            rec["payment_voucher_id"] = next_single
            rec["payment_voucher_ids"] = next_multi
            rec["payment_generation"] = next_gen
            cleared_rec_ids[str(rec["id"])] = {
                "payment_voucher_id": next_single,
                "payment_voucher_ids": next_multi,
                "payment_generation": next_gen,
            }

    if cleared_rec_ids and isinstance(sheet.get("records"), list):
        for r in sheet["records"]:
            rid = str(r.get("id") or "")
            if rid in cleared_rec_ids:
                r.update(cleared_rec_ids[rid])

    active_rec_vids = [
        vid
        for rec in rec_rows
        for vid in _record_payment_vids(rec)
        if statuses.get(vid) in ACTIVE_VOUCHER_STATUSES
    ]
    debit_totals = await _entry_payroll_debit_totals(company_id, active_rec_vids)

    effective_payment_status = status_of["payment"]
    if not effective_payment_status:
        pos_recs = [r for r in rec_rows if money(r.get("net_salary") or ZERO) > ZERO]
        full_rec_statuses: list[str] = []
        has_any_rec_payment = False
        for r in pos_recs:
            r_active, r_paid, _, r_full = _compute_record_payment_state(r, statuses, debit_totals)
            if r_active and r_paid > ZERO:
                has_any_rec_payment = True
            if r_full and r_active:
                full_rec_statuses.append(
                    "posted" if all(statuses.get(v) == "posted" for v in r_active) else "pending_review"
                )
        if pos_recs and len(full_rec_statuses) == len(pos_recs):
            effective_payment_status = "posted" if all(s == "posted" for s in full_rec_statuses) else "pending_review"
        elif has_any_rec_payment:
            effective_payment_status = "partial"

    current = str(sheet.get("status") or "draft")
    accrual_status = status_of["accrual"]
    if accrual_status == "posted":
        current = "paid" if effective_payment_status == "posted" else "accrued"
    elif accrual_status == "pending_review":
        current = "pending_review"
    else:
        current = "draft"

    if current != str(sheet.get("status") or "draft"):
        updates["status"] = current
        sheet["status"] = current
    if updates or cleared_rec_ids:
        if updates:
            updates["updated_at"] = now
            set_clause = ", ".join(f"{column} = ?" for column in updates)
            await conn.execute(
                f"UPDATE salary_sheets SET {set_clause} WHERE id = ?",
                [*updates.values(), sheet["id"]],
            )
        await conn.commit()

    voucher_statuses = {
        lookup_id: status_of[key]
        for key, lookup_id in (
            (key, str(sheet.get(column)) if sheet.get(column) else None)
            for key, column in id_columns.items()
        )
        if lookup_id and status_of[key]
    }
    for rec in rec_rows:
        for rec_vid in _record_payment_vids(rec):
            if rec_vid and statuses.get(rec_vid) in ACTIVE_VOUCHER_STATUSES:
                voucher_statuses[rec_vid] = statuses[rec_vid]
    sheet["voucherStatuses"] = voucher_statuses
    return sheet


async def _compute_carry_forward_meta(
    conn,
    company_id: str,
    month: str,
    records: List[Dict[str, Any]],
) -> Dict[str, Any]:
    """对比上期最近一期工资表，生成延续来源与差异摘要（供向导无变化确认与草稿提示）。"""
    cursor_prev = await conn.execute(
        "SELECT id, month FROM salary_sheets WHERE company_id = ? AND month < ? ORDER BY month DESC LIMIT 1",
        (company_id, month),
    )
    prev_sheet_row = await cursor_prev.fetchone()
    if not prev_sheet_row:
        return {
            "hasPreviousSheet": False,
            "sourceMonth": None,
            "isIdenticalToPrevious": False,
            "changeReasons": [],
        }

    cursor_pr = await conn.execute(
        "SELECT employee_id, employee_name, base_salary, bonus, allowance, deduction, "
        "personal_social_security, personal_tax, company_social_security, net_salary, total_cost "
        "FROM salary_records WHERE sheet_id = ?",
        (prev_sheet_row["id"],),
    )
    prev_recs = [dict(r) for r in await cursor_pr.fetchall()]

    cur_by_emp = {str(r["employee_id"]): r for r in records}
    prev_by_emp = {str(r["employee_id"]): r for r in prev_recs}

    def _rec_gross(r: Dict[str, Any]) -> Decimal:
        return money(
            money(r.get("base_salary") or ZERO)
            + money(r.get("bonus") or ZERO)
            + money(r.get("allowance") or ZERO)
            - money(r.get("deduction") or ZERO)
        )

    def _signature(r: Dict[str, Any]) -> tuple[Decimal, ...]:
        return (
            money(r.get("base_salary") or ZERO),
            money(r.get("bonus") or ZERO),
            money(r.get("allowance") or ZERO),
            money(r.get("deduction") or ZERO),
            money(r.get("personal_social_security") or ZERO),
            money(r.get("company_social_security") or ZERO),
            money(r.get("personal_tax") or ZERO),
            money(r.get("net_salary") or ZERO),
            money(r.get("total_cost") or ZERO),
        )

    same_employees = set(cur_by_emp.keys()) == set(prev_by_emp.keys())
    is_identical = (
        bool(records)
        and same_employees
        and len(records) == len(prev_recs)
        and all(_signature(cur_by_emp[eid]) == _signature(prev_by_emp[eid]) for eid in cur_by_emp)
    )

    prev_gross = money(sum((_rec_gross(r) for r in prev_recs), ZERO))
    prev_net = money(sum((money(r.get("net_salary") or ZERO) for r in prev_recs), ZERO))
    prev_cost = money(sum((money(r.get("total_cost") or ZERO) for r in prev_recs), ZERO))

    cur_bonus = money(sum((money(r.get("bonus") or ZERO) for r in records), ZERO))
    prev_bonus = money(sum((money(r.get("bonus") or ZERO) for r in prev_recs), ZERO))
    cur_deduction = money(sum((money(r.get("deduction") or ZERO) for r in records), ZERO))
    prev_deduction = money(sum((money(r.get("deduction") or ZERO) for r in prev_recs), ZERO))
    cur_tax = money(sum((money(r.get("personal_tax") or ZERO) for r in records), ZERO))
    prev_tax = money(sum((money(r.get("personal_tax") or ZERO) for r in prev_recs), ZERO))
    tax_diff = money(cur_tax - prev_tax)

    cleared_bonus = prev_bonus if (prev_bonus > ZERO and cur_bonus == ZERO) else ZERO
    cleared_deduction = prev_deduction if (prev_deduction > ZERO and cur_deduction == ZERO) else ZERO

    reasons: list[str] = []
    if not is_identical:
        if cleared_bonus > ZERO:
            reasons.append(f"上月一次性奖金 ¥{cleared_bonus:,.2f} 已自动清零")
        if cleared_deduction > ZERO:
            reasons.append(f"上月考勤扣款 ¥{cleared_deduction:,.2f} 已自动清零")

        added_names = [
            str(cur_by_emp[eid].get("employee_name") or "")
            for eid in cur_by_emp if eid not in prev_by_emp
        ]
        removed_names = [
            str(prev_by_emp[eid].get("employee_name") or "")
            for eid in prev_by_emp if eid not in cur_by_emp
        ]
        if added_names:
            suffix = f" 等{len(added_names)}人" if len(added_names) > 3 else ""
            reasons.append(f"新增员工：{'、'.join(added_names[:3])}{suffix}")
        if removed_names:
            suffix = f" 等{len(removed_names)}人" if len(removed_names) > 3 else ""
            reasons.append(f"减少员工：{'、'.join(removed_names[:3])}{suffix}")

        common_ids = [eid for eid in cur_by_emp if eid in prev_by_emp]
        if common_ids:
            base_diff = money(sum(
                (money(cur_by_emp[eid].get("base_salary") or ZERO) - money(prev_by_emp[eid].get("base_salary") or ZERO)
                 for eid in common_ids),
                ZERO,
            ))
            if base_diff != ZERO:
                sign = "+" if base_diff > ZERO else "-"
                reasons.append(f"基本工资较上月 {sign}¥{abs(base_diff):,.2f}")

            allow_diff = money(sum(
                (money(cur_by_emp[eid].get("allowance") or ZERO) - money(prev_by_emp[eid].get("allowance") or ZERO)
                 for eid in common_ids),
                ZERO,
            ))
            if allow_diff != ZERO:
                sign = "+" if allow_diff > ZERO else "-"
                reasons.append(f"固定津贴较上月 {sign}¥{abs(allow_diff):,.2f}")

            ss_diff = money(sum(
                (
                    money(cur_by_emp[eid].get("personal_social_security") or ZERO)
                    + money(cur_by_emp[eid].get("company_social_security") or ZERO)
                    - money(prev_by_emp[eid].get("personal_social_security") or ZERO)
                    - money(prev_by_emp[eid].get("company_social_security") or ZERO)
                    for eid in common_ids
                ),
                ZERO,
            ))
            if ss_diff != ZERO:
                sign = "+" if ss_diff > ZERO else "-"
                reasons.append(f"五险一金较上月 {sign}¥{abs(ss_diff):,.2f}")

        if cleared_bonus == ZERO and cur_bonus != prev_bonus:
            bdiff = money(cur_bonus - prev_bonus)
            sign = "+" if bdiff > ZERO else "-"
            reasons.append(f"奖金较上月 {sign}¥{abs(bdiff):,.2f}")
        if cleared_deduction == ZERO and cur_deduction != prev_deduction:
            ddiff = money(cur_deduction - prev_deduction)
            sign = "+" if ddiff > ZERO else "-"
            reasons.append(f"考勤扣款较上月 {sign}¥{abs(ddiff):,.2f}")

        if tax_diff != ZERO:
            sign = "+" if tax_diff > ZERO else "-"
            reasons.append(f"累计预扣个税较上月 {sign}¥{abs(tax_diff):,.2f}")

    return {
        "hasPreviousSheet": True,
        "sourceMonth": str(prev_sheet_row["month"]),
        "isIdenticalToPrevious": is_identical,
        "prevHeadcount": len(prev_recs),
        "prevTotalGross": money_text(prev_gross),
        "prevTotalNet": money_text(prev_net),
        "prevTotalCost": money_text(prev_cost),
        "clearedBonusTotal": money_text(cleared_bonus),
        "clearedDeductionTotal": money_text(cleared_deduction),
        "headcountDiff": len(records) - len(prev_recs),
        "taxDiff": money_text(tax_diff),
        "changeReasons": reasons,
    }


_OPENING_PAYROLL_SIGNAL_CODES = (
    ("221101", "工资"),
    ("221102", "单位社保"),
    ("221104", "代扣社保公积金"),
    ("221105", "住房公积金"),
    ("2221012", "代扣个税"),
)


async def _compute_missing_employees_signal(
    conn,
    company_id: str,
    month: str,
    records: list[Dict[str, Any]],
) -> Optional[Dict[str, Any]]:
    """当月工资表无员工记录时，检查期初余额与当月银行流水是否存在薪酬痕迹。

    避免把原本有员工、有社保公积金的企业误判为「轻资产/一人企业无需计提」。
    """
    if records:
        return None

    opening_labels: list[str] = []
    try:
        fiscal_year = int(str(month)[:4])
        from services.opening_balance_service import get_opening_balances

        opening_items = await get_opening_balances(company_id, fiscal_year)
        nonzero_codes = {
            str(it.get("account_code") or "")
            for it in opening_items
            if money(it.get("debit_balance") or ZERO) > ZERO
            or money(it.get("credit_balance") or ZERO) > ZERO
        }
        for code, label in _OPENING_PAYROLL_SIGNAL_CODES:
            if code in nonzero_codes and label not in opening_labels:
                opening_labels.append(label)
    except Exception:
        pass

    statement_labels: list[str] = []
    try:
        cur = await conn.execute(
            "SELECT description FROM bank_statements WHERE company_id = ? AND transaction_date LIKE ? AND amount < 0",
            (company_id, f"{month}%"),
        )
        rows = await cur.fetchall()
        keyword_groups = (
            (("工资", "薪资", "代发"), "工资"),
            (("社保", "社会保险"), "社保"),
            (("公积金",), "公积金"),
            (("个人所得税", "个税"), "个税"),
        )
        for r in rows:
            desc = str(r["description"] or "")
            for keywords, label in keyword_groups:
                if any(kw in desc for kw in keywords) and label not in statement_labels:
                    statement_labels.append(label)
    except Exception:
        pass

    if not opening_labels and not statement_labels:
        return None

    evidence_parts: list[str] = []
    if opening_labels:
        evidence_parts.append(f"期初有{'、'.join(opening_labels)}余额")
    if statement_labels:
        evidence_parts.append(f"本月有{'、'.join(statement_labels)}支出流水")
    summary = (
        f"检测到{'，且'.join(evidence_parts)}，但尚未录入员工档案。"
        "请先录入员工与社保公积金基数，否则无法计提并核销本月五险一金。"
    )
    return {
        "hasOpeningPayroll": bool(opening_labels),
        "hasStatementPayroll": bool(statement_labels),
        "openingLabels": opening_labels,
        "statementLabels": statement_labels,
        "summary": summary,
    }


async def _enrich_salary_sheet(conn, sheet: Dict[str, Any]) -> Dict[str, Any]:
    records = list(sheet.get("records") or [])
    all_rec_vids = [vid for r in records for vid in _record_payment_vids(r)]
    statuses = sheet.get("voucherStatuses") or await _entry_statuses(
        str(sheet["company_id"]),
        [
            sheet.get("accrual_voucher_id"),
            sheet.get("payment_voucher_id"),
            sheet.get("ss_paid_voucher_id"),
            sheet.get("hf_paid_voucher_id"),
            sheet.get("tax_paid_voucher_id"),
            *all_rec_vids,
        ],
    )
    lookup = {
        "accrual": str(sheet.get("accrual_voucher_id") or ""),
        "payment": str(sheet.get("payment_voucher_id") or ""),
        "ss": str(sheet.get("ss_paid_voucher_id") or ""),
        "hf": str(sheet.get("hf_paid_voucher_id") or ""),
        "tax": str(sheet.get("tax_paid_voucher_id") or ""),
    }
    vault_status = {key: statuses.get(entry_id) if entry_id else None for key, entry_id in lookup.items()}
    sheet["accrualVoucherStatus"] = vault_status["accrual"]
    sheet["paymentVoucherStatus"] = vault_status["payment"]

    personal_total = money(sum((money(r["personal_social_security"]) for r in records), ZERO))
    company_total = money(sum((money(r["company_social_security"]) for r in records), ZERO))
    personal_hf, company_hf = await _housing_fund_totals(conn, sheet, records)
    personal_social = money(personal_total - personal_hf)
    company_social = money(company_total - company_hf)
    tax_total = money(sum((money(r["personal_tax"]) for r in records), ZERO))
    if (
        sheet.get("ss_payment_scope") != "social"
        and vault_status["ss"] == "posted"
        and not vault_status["hf"]
    ):
        # 旧版本把社保和公积金合并为一笔缴纳，历史凭证已覆盖公积金，不能再要求补缴。
        vault_status["hf"] = "posted"

    def payment_state(due: Decimal, entry_status: Optional[str]) -> str:
        if due <= ZERO:
            return "posted" if entry_status == "posted" else "not_required"
        return entry_status or "unpaid"

    sheet["socialSecurityDue"] = money_text(money(company_social + personal_social))
    sheet["housingFundDue"] = money_text(money(company_hf + personal_hf))
    sheet["taxDue"] = money_text(tax_total)
    sheet["ssPaymentStatus"] = payment_state(
        money(company_social + personal_social), vault_status["ss"]
    )
    sheet["hfPaymentStatus"] = payment_state(
        money(company_hf + personal_hf), vault_status["hf"]
    )
    sheet["taxPaymentStatus"] = payment_state(tax_total, vault_status["tax"])

    record_payment_vouchers: list[Dict[str, Any]] = []
    pos_records = [r for r in records if money(r.get("net_salary") or ZERO) > ZERO]
    full_pos_statuses: list[str] = []
    has_any_rec_payment = False
    paid_salary_total = ZERO
    unpaid_salary_total = ZERO
    sheet_level_paid = vault_status["payment"] in ACTIVE_VOUCHER_STATUSES
    active_rec_vids = [vid for vid in all_rec_vids if statuses.get(vid) in ACTIVE_VOUCHER_STATUSES]
    debit_totals = (
        await _entry_payroll_debit_totals(str(sheet["company_id"]), active_rec_vids)
        if not sheet_level_paid and active_rec_vids
        else {}
    )
    for r in records:
        r_active_vids, r_paid, r_unpaid, r_full = _compute_record_payment_state(
            r, statuses, debit_totals
        )
        if r_active_vids:
            r["paymentVoucherStatus"] = (
                "posted"
                if all(statuses.get(v) == "posted" for v in r_active_vids)
                else "pending_review"
            )
            r["paymentVoucherIds"] = r_active_vids
        else:
            r["paymentVoucherStatus"] = None
            r["paymentVoucherIds"] = []
        r_net = money(r.get("net_salary") or ZERO)
        if sheet_level_paid:
            if r_net > ZERO:
                paid_salary_total = money(paid_salary_total + r_net)
            continue
        if r_active_vids:
            is_legacy_single = len(r_active_vids) == 1 and not r.get("payment_voucher_ids")
            for vid in r_active_vids:
                v_amt = (
                    debit_totals[vid]
                    if vid in debit_totals
                    else (r_net if is_legacy_single else ZERO)
                )
                record_payment_vouchers.append({
                    "recordId": str(r.get("id") or ""),
                    "employeeName": str(r.get("employee_name") or ""),
                    "amount": money_text(v_amt),
                    "voucherId": vid,
                    "status": statuses.get(vid),
                })
            if r_net > ZERO:
                if r_paid > ZERO:
                    has_any_rec_payment = True
                paid_salary_total = money(paid_salary_total + r_paid)
                unpaid_salary_total = money(unpaid_salary_total + r_unpaid)
                if r_full:
                    full_pos_statuses.append(
                        "posted"
                        if all(statuses.get(v) == "posted" for v in r_active_vids)
                        else "pending_review"
                    )
        elif r_net > ZERO:
            unpaid_salary_total = money(unpaid_salary_total + r_net)

    if vault_status["payment"] == "posted":
        sheet["paymentStatus"] = "posted"
    elif vault_status["payment"] == "pending_review":
        sheet["paymentStatus"] = "pending_review"
    elif pos_records and len(full_pos_statuses) == len(pos_records):
        sheet["paymentStatus"] = "posted" if all(s == "posted" for s in full_pos_statuses) else "pending_review"
    elif has_any_rec_payment:
        sheet["paymentStatus"] = "partial"
    else:
        sheet["paymentStatus"] = "unpaid"

    sheet["paidSalaryTotal"] = money_text(paid_salary_total)
    sheet["unpaidSalaryTotal"] = money_text(unpaid_salary_total)
    sheet["recordPaymentVouchers"] = record_payment_vouchers

    hf_parts, _, _ = await _per_employee_housing_fund_parts(conn, sheet, records)
    for r, (p_hf_part, c_hf_part) in zip(records, hf_parts):
        p_ss = money(r.get("personal_social_security") or ZERO)
        c_ss = money(r.get("company_social_security") or ZERO)
        r["personal_housing_fund"] = money_text(p_hf_part)
        r["personal_social_insurance"] = money_text(money(p_ss - p_hf_part))
        r["company_housing_fund"] = money_text(c_hf_part)
        r["company_social_insurance"] = money_text(money(c_ss - c_hf_part))

    sheet["carryForward"] = await _compute_carry_forward_meta(
        conn, str(sheet["company_id"]), str(sheet["month"]), records
    )
    sheet["missingEmployeesSignal"] = await _compute_missing_employees_signal(
        conn, str(sheet["company_id"]), str(sheet["month"]), records
    )
    # 花名册是最新基本工资/缴费基数的唯一入口：草稿页提示哪些员工还没同步。
    sheet["rosterSync"] = await _compute_roster_sync_summary(conn, sheet, records)

    return sheet


def _serialize_money_fields(row: Dict[str, Any]) -> Dict[str, Any]:
    out: Dict[str, Any] = {}
    for key, value in row.items():
        if key in NULLABLE_SALARY_MONEY_FIELDS:
            out[key] = money_text(value) if value is not None else None
        elif key in SALARY_MONEY_FIELDS:
            out[key] = money_text(value)
        else:
            out[key] = value
    return out

def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _normalize_hire_date(value: Any) -> Optional[str]:
    """入职日期统一存为 YYYY-MM-DD 文本（与库内其他日期列一致）；空值返回 None。"""
    text = str(value or "").strip()
    if not text:
        return None
    try:
        return datetime.strptime(text[:10], "%Y-%m-%d").date().isoformat()
    except ValueError as exc:
        raise ValueError("入职日期格式应为 YYYY-MM-DD") from exc


def _hire_month(employee: Dict[str, Any]) -> Optional[str]:
    text = str(employee.get("hire_date") or "").strip()
    return text[:7] if len(text) >= 7 else None


def _employed_in_month(employee: Dict[str, Any], month: str) -> bool:
    """入职日期为空视为不限制（兼容存量员工）；否则只从入职当月起计入工资表。"""
    hire_month = _hire_month(employee)
    return hire_month is None or hire_month <= month

async def _ensure_schema() -> None:
    conn = await get_conn()
    try:
        # 1. Employees table
        await conn.execute(
            "CREATE TABLE IF NOT EXISTS employees ("
            "  id TEXT PRIMARY KEY,"
            "  company_id TEXT NOT NULL,"
            "  code TEXT NOT NULL DEFAULT '',"
            "  name TEXT NOT NULL,"
            "  department TEXT NOT NULL,"
            "  base_salary NUMERIC(20,2) NOT NULL DEFAULT 0.0,"
            "  social_security_base NUMERIC(20,2) NOT NULL DEFAULT 0.0,"
            "  housing_fund_base NUMERIC(20,2),"
            "  is_owner INTEGER NOT NULL DEFAULT 0,"
            "  hire_date TEXT,"
            "  is_active INTEGER NOT NULL DEFAULT 1,"
            "  created_at TEXT NOT NULL,"
            "  updated_at TEXT NOT NULL"
            ")"
        )
        # 2. Salary sheets table
        await conn.execute(
            "CREATE TABLE IF NOT EXISTS salary_sheets ("
            "  id TEXT PRIMARY KEY,"
            "  company_id TEXT NOT NULL,"
            "  month TEXT NOT NULL,"
            "  status TEXT NOT NULL DEFAULT 'draft',"
            "  accrual_voucher_id TEXT,"
            "  payment_voucher_id TEXT,"
            "  created_at TEXT NOT NULL,"
            "  updated_at TEXT NOT NULL,"
            "  UNIQUE(company_id, month)"
            ")"
        )
        # 3. Salary records table
        await conn.execute(
            "CREATE TABLE IF NOT EXISTS salary_records ("
            "  id TEXT PRIMARY KEY,"
            "  sheet_id TEXT NOT NULL,"
            "  employee_id TEXT NOT NULL,"
            "  employee_name TEXT NOT NULL,"
            "  base_salary NUMERIC(20,2) NOT NULL DEFAULT 0.0,"
            "  bonus NUMERIC(20,2) NOT NULL DEFAULT 0.0,"
            "  allowance NUMERIC(20,2) NOT NULL DEFAULT 0.0,"
            "  deduction NUMERIC(20,2) NOT NULL DEFAULT 0.0,"
            "  personal_social_security NUMERIC(20,2) NOT NULL DEFAULT 0.0,"
            "  personal_tax NUMERIC(20,2) NOT NULL DEFAULT 0.0,"
            "  company_social_security NUMERIC(20,2) NOT NULL DEFAULT 0.0,"
            "  net_salary NUMERIC(20,2) NOT NULL DEFAULT 0.0,"
            "  total_cost NUMERIC(20,2) NOT NULL DEFAULT 0.0,"
            "  personal_housing_fund NUMERIC(20,2),"
            "  company_housing_fund NUMERIC(20,2),"
            "  payment_voucher_id TEXT,"
            "  payment_voucher_ids TEXT,"
            "  payment_generation INTEGER NOT NULL DEFAULT 0,"
            "  created_at TEXT NOT NULL,"
            "  updated_at TEXT NOT NULL"
            ")"
        )
        await conn.execute("CREATE INDEX IF NOT EXISTS idx_employees_company ON employees(company_id)")
        await conn.execute("CREATE INDEX IF NOT EXISTS idx_records_sheet ON salary_records(sheet_id)")
        # 增量列：社保/个税缴纳凭证（2026-09-30 补丁）；业主标记（经营所得 B 表
        # 业主工资自动识别，2026-10-18 补丁）。对已有库幂等。
        for table, column, ddl in (
            ("salary_sheets", "ss_paid_voucher_id", "TEXT"),
            ("salary_sheets", "tax_paid_voucher_id", "TEXT"),
            ("salary_sheets", "hf_paid_voucher_id", "TEXT"),
            ("salary_sheets", "ss_payment_scope", "TEXT NOT NULL DEFAULT 'combined'"),
            ("salary_sheets", "accrual_generation", "INTEGER NOT NULL DEFAULT 0"),
            ("salary_sheets", "payment_generation", "INTEGER NOT NULL DEFAULT 0"),
            ("salary_sheets", "ss_generation", "INTEGER NOT NULL DEFAULT 0"),
            ("salary_sheets", "tax_generation", "INTEGER NOT NULL DEFAULT 0"),
            ("salary_sheets", "hf_generation", "INTEGER NOT NULL DEFAULT 0"),
            ("salary_sheets", "personal_housing_fund_total", "NUMERIC(20,2) NOT NULL DEFAULT 0.0"),
            ("salary_sheets", "company_housing_fund_total", "NUMERIC(20,2) NOT NULL DEFAULT 0.0"),
            ("employees", "is_owner", "INTEGER NOT NULL DEFAULT 0"),
            ("employees", "hire_date", "TEXT"),
            # 月度专项附加扣除合计（子女教育/继续教育/房贷/租金/赡养老人/婴幼儿照护）：
            # 个税累计预扣试算的输入，2026-10-23 补丁
            ("employees", "special_additional_deduction", "NUMERIC(20,2) NOT NULL DEFAULT 0.0"),
            ("employees", "code", "TEXT NOT NULL DEFAULT ''"),
            ("employees", "housing_fund_base", "NUMERIC(20,2)"),
            ("employees", "id_card_no", "TEXT"),
            ("employees", "bank_account_no", "TEXT"),
            ("salary_records", "personal_housing_fund", "NUMERIC(20,2)"),
            ("salary_records", "company_housing_fund", "NUMERIC(20,2)"),
            # 补助/扣款说明：可打印工资表与工资条的备注列，2026-12-03 补丁
            ("salary_records", "remark", "TEXT"),
            # 按员工分笔发薪核销凭证与代数，2026-12-17 补丁
            ("salary_records", "payment_voucher_id", "TEXT"),
            ("salary_records", "payment_voucher_ids", "TEXT"),
            ("salary_records", "payment_generation", "INTEGER NOT NULL DEFAULT 0"),
        ):
            try:
                await conn.execute(f"ALTER TABLE {table} ADD COLUMN {column} {ddl}")
            except Exception as exc:
                message = str(exc).lower()
                if "duplicate column" in message or "already exists" in message:
                    continue
                raise
        # 选填 PII 的并发导入兜底：同一账套非空身份证号唯一（PG 由 Alembic 建索引）。
        # 必须放在增量列之后：空库的 employees 初始建表不含 id_card_no，
        # 先建索引会报 "no such column: id_card_no"（2026-12-09）。
        try:
            await conn.execute(
                "CREATE UNIQUE INDEX IF NOT EXISTS uq_employees_company_idcard_nonempty "
                "ON employees(company_id, id_card_no) "
                "WHERE id_card_no IS NOT NULL AND id_card_no != ''"
            )
        except Exception as exc:  # noqa: BLE001
            message = str(exc).lower()
            if "already exists" not in message and "duplicate" not in message:
                raise
        await conn.commit()
    finally:
        await conn.close()

async def _ensure_db_ready() -> None:
    await _ensure_schema()

# ---------------------------------------------------------------------------
# 账套级部门字典
#
# 部门不只是标签：它决定工资借方走研发支出（430100101）还是管理费用，也决定
# 该员工是否必须登记研发项目工时。原先只有前端写死的三个选项
# （研发部/销售部/行政部）+ config.RD_DEPARTMENTS（默认只有"研发部"），
# 历史数据里的「总经办」「技术部」在界面上既选不出来、也无法标成研发部门。
# 这里把部门做成账套档案字典：payload.departments = [{"name": ..., "isRd": bool}]。
# ---------------------------------------------------------------------------
DEFAULT_DEPARTMENTS: tuple[dict[str, Any], ...] = (
    {"name": "研发部", "isRd": True},
    {"name": "销售部", "isRd": False},
    {"name": "行政部", "isRd": False},
)


def _default_departments() -> list[dict[str, Any]]:
    """默认三部门 + config.RD_DEPARTMENTS 里额外配置的研发部门。"""
    from config import RD_DEPARTMENTS

    out = [dict(item) for item in DEFAULT_DEPARTMENTS]
    seen = {item["name"] for item in out}
    for name in RD_DEPARTMENTS:
        if name not in seen:
            out.append({"name": name, "isRd": True})
            seen.add(name)
    return out


def _guess_is_rd(name: str) -> bool:
    """新部门是否按研发口径处理：只看 config 里显式配置的名单，不猜名字。"""
    from config import RD_DEPARTMENTS

    return name in RD_DEPARTMENTS


def _normalize_departments(raw: Any) -> list[dict[str, Any]]:
    """解析部门字典：支持 ["研发部"] 与 [{"name","isRd"}] 两种形态，名称去重。"""
    if isinstance(raw, str):
        try:
            raw = json.loads(raw or "[]")
        except (TypeError, ValueError):
            raw = []
    if not isinstance(raw, list):
        return []
    out: list[dict[str, Any]] = []
    seen: set[str] = set()
    for item in raw:
        if isinstance(item, str):
            name, is_rd = item, False
        elif isinstance(item, dict):
            name, is_rd = item.get("name"), bool(item.get("isRd"))
        else:
            continue
        name = str(name or "").strip()
        if not name or name in seen:
            continue
        seen.add(name)
        out.append({"name": name, "isRd": is_rd})
    return out


async def _load_company_payload(conn, company_id: str) -> Optional[Dict[str, Any]]:
    cursor = await conn.execute(
        "SELECT payload FROM auth_companies WHERE company_id = ?", (company_id,)
    )
    row = await cursor.fetchone()
    if not row:
        return None
    payload = row["payload"]
    if isinstance(payload, str):
        try:
            payload = json.loads(payload or "{}")
        except (TypeError, ValueError):
            payload = {}
    return payload if isinstance(payload, dict) else {}


async def _book_start_month(conn, company_id: str) -> Optional[str]:
    """账套启用月（YYYY-MM）；未设置或格式不合法时返回 None（不施加限制）。"""
    payload = await _load_company_payload(conn, company_id) or {}
    raw = str(payload.get("startDate") or "").strip()[:7]
    try:
        return datetime.strptime(raw, "%Y-%m").strftime("%Y-%m")
    except ValueError:
        return None


async def _assert_salary_month_in_book_range(conn, company_id: str, month: str) -> None:
    """启用日期是记账起点：启用月之前没有本账套的工资业务，不能建/改工资表。

    和记账入口 assert_book_started 同口径：启用前的工资只能在期初设置里带入，
    否则会出现「银行页/结账里看不到，工资页却能录入」的跨层漂移。
    """
    start = await _book_start_month(conn, company_id)
    if start and str(month)[:7] < start:
        raise ValueError(
            f"账套启用日期为 {start}-01，{month} 不在本账套记账范围内："
            "启用前的工资请在「我的 → 期初设置」作为期初余额带入，"
            "或到「主体管理」调整启用日期"
        )


async def _write_company_payload(conn, company_id: str, payload: Dict[str, Any]) -> None:
    payload["updated_at"] = _now_iso()
    await conn.execute(
        "UPDATE auth_companies SET payload = ?, updated_at = ? WHERE company_id = ?",
        (json_dumps(payload), payload["updated_at"], company_id),
    )


async def load_departments(conn, company_id: str) -> list[dict[str, Any]]:
    """读账套部门字典；未配置时返回默认三部门（含 env 里额外的研发部门）。"""
    payload = await _load_company_payload(conn, company_id)
    if payload is None:
        return _default_departments()
    stored = _normalize_departments(payload.get("departments"))
    return stored or _default_departments()


async def get_departments(company_id: str) -> Dict[str, Any]:
    """部门列表 + 使用情况。员工在用的部门即使没登记也要出现在选项里。"""
    await _ensure_db_ready()
    conn = await get_conn()
    try:
        payload = await _load_company_payload(conn, company_id)
        stored = _normalize_departments((payload or {}).get("departments"))
        departments = stored or _default_departments()
        cursor = await conn.execute(
            "SELECT department, COUNT(*) AS headcount FROM employees "
            "WHERE company_id = ? AND is_active = 1 GROUP BY department",
            (company_id,),
        )
        usage = {
            str(row["department"] or "").strip(): int(row["headcount"])
            for row in await cursor.fetchall()
        }
    finally:
        await conn.close()

    known = {item["name"] for item in departments}
    options = list(departments)
    unregistered = []
    for name, headcount in sorted(usage.items()):
        if not name or name in known:
            continue
        # 名册里已有但没登记的部门（历史数据），按 config 推断研发属性后并入选项
        options.append({"name": name, "isRd": _guess_is_rd(name), "implicit": True})
        unregistered.append({"name": name, "headcount": headcount})

    return {
        "departments": [
            {**item, "headcount": usage.get(item["name"], 0)} for item in options
        ],
        "unregistered": unregistered,
        "customized": bool(stored),
    }


async def save_departments(company_id: str, items: Any) -> Dict[str, Any]:
    """保存部门字典。仍被在职员工使用的部门不允许移除，避免工资表出现游离部门。"""
    await _ensure_db_ready()
    departments = _normalize_departments(items)
    if not departments:
        raise ValueError("至少保留一个部门")

    conn = await get_conn()
    try:
        cursor = await conn.execute(
            "SELECT department, COUNT(*) AS headcount FROM employees "
            "WHERE company_id = ? AND is_active = 1 GROUP BY department",
            (company_id,),
        )
        usage = {
            str(row["department"] or "").strip(): int(row["headcount"])
            for row in await cursor.fetchall()
        }
        kept = {item["name"] for item in departments}
        blocked = [f"{name}（{count} 人）" for name, count in sorted(usage.items()) if name and name not in kept]
        if blocked:
            raise ValueError(
                "以下部门还有在职员工，请先调整员工部门再删除：" + "、".join(blocked)
            )

        payload = await _load_company_payload(conn, company_id)
        if payload is None:
            raise ValueError("账套不存在")
        payload["departments"] = departments
        await _write_company_payload(conn, company_id, payload)
        await conn.commit()
    finally:
        await conn.close()
    return await get_departments(company_id)


async def _ensure_department_registered(conn, company_id: str, department: str) -> None:
    """员工建档或改部门时，把新部门自动登记进账套字典。"""
    name = str(department or "").strip()
    if not name:
        return
    departments = await load_departments(conn, company_id)
    if any(item["name"] == name for item in departments):
        return
    departments.append({"name": name, "isRd": _guess_is_rd(name)})
    payload = await _load_company_payload(conn, company_id)
    if payload is None:
        return
    payload["departments"] = departments
    await _write_company_payload(conn, company_id, payload)


# --- Employee Management ---

_ID_CARD_RE = re.compile(r"^\d{17}[\dX]$")
_BANK_ACCOUNT_RE = re.compile(r"^\d{8,30}$")
_EMPLOYEE_IMPORT_MAX_ROWS = 500


def _normalize_id_card(value: Any) -> Optional[str]:
    text = re.sub(r"\s", "", str(value or "")).upper()
    if not text:
        return None
    if not _ID_CARD_RE.match(text):
        raise ValueError("身份证号格式不正确（应为 18 位，末位可为 X）")
    return text


def _normalize_bank_account(value: Any) -> Optional[str]:
    text = re.sub(r"[\s-]", "", str(value or ""))
    if not text:
        return None
    if not _BANK_ACCOUNT_RE.match(text):
        raise ValueError("银行卡号格式不正确（应为 8–30 位数字）")
    return text


def _serialize_employee(row: Any, *, include_pii: bool = False) -> Dict[str, Any]:
    """员工档案出参：列表/创建/更新默认剔除 PII，只有编辑详情返回完整值。"""
    data = _serialize_money_fields(dict(row))
    if not include_pii:
        data.pop("id_card_no", None)
        data.pop("bank_account_no", None)
    return data


def _coerce_import_bool(value: Any) -> bool:
    if value is None or str(value).strip() == "":
        return False
    if isinstance(value, bool):
        return value
    text = str(value).strip().lower()
    if text in {"是", "y", "yes", "true", "1"}:
        return True
    if text in {"否", "n", "no", "false", "0"}:
        return False
    raise ValueError("「是否老板」应填 是/否、Y/N、true/false 或 1/0")


def _import_money(value: Any, label: str, *, default: Any = ZERO) -> Decimal:
    if value is None or str(value).strip() == "":
        return money(default, allow_negative=False)
    try:
        return money(value, allow_negative=False)
    except MoneyError as exc:
        raise ValueError(f"{label}{exc}") from exc


def _normalize_import_row(raw: Dict[str, Any]) -> Dict[str, Any]:
    """把一行导入数据归一化；任何业务错误都抛 ValueError，由调用方按行收集。"""
    name = str(raw.get("name") or "").strip()
    department = str(raw.get("department") or "").strip()
    if not name:
        raise ValueError("姓名不能为空")
    if not department:
        raise ValueError("部门不能为空")
    return {
        "name": name,
        "department": department,
        "hire_date": _normalize_hire_date(raw.get("hire_date")),
        "base_salary": _import_money(raw.get("base_salary"), "基本工资"),
        "social_security_base": _import_money(raw.get("social_security_base"), "社保基数"),
        "housing_fund_base": (
            None
            if raw.get("housing_fund_base") is None or str(raw.get("housing_fund_base")).strip() == ""
            else _import_money(raw.get("housing_fund_base"), "公积金基数")
        ),
        "special_additional_deduction": _import_money(
            raw.get("special_additional_deduction"), "专项附加扣除"
        ),
        "is_owner": _coerce_import_bool(raw.get("is_owner")),
        "id_card_no": _normalize_id_card(raw.get("id_card_no")),
        "bank_account_no": _normalize_bank_account(raw.get("bank_account_no")),
    }


async def _employee_import_plan(conn: Any, company_id: str, rows: List[Dict[str, Any]]) -> Dict[str, Any]:
    """只读地校验每一行：新增 / 重复 / 错误，并汇总新部门与已离职同名提示。"""
    if len(rows) > _EMPLOYEE_IMPORT_MAX_ROWS:
        raise ValueError(f"单次最多导入 {_EMPLOYEE_IMPORT_MAX_ROWS} 行，请拆分文件后再试")

    cursor = await conn.execute(
        "SELECT name, department, id_card_no, is_active FROM employees WHERE company_id = ?",
        (company_id,),
    )
    existing = [dict(r) for r in await cursor.fetchall()]
    active_ids = {str(e["id_card_no"]).upper() for e in existing if e["is_active"] and e["id_card_no"]}
    active_pairs = {(str(e["name"]), str(e["department"])) for e in existing if e["is_active"]}
    archived_ids = {str(e["id_card_no"]).upper() for e in existing if not e["is_active"] and e["id_card_no"]}
    archived_pairs = {(str(e["name"]), str(e["department"])) for e in existing if not e["is_active"]}
    registered_departments = {str(d["name"]) for d in await load_departments(conn, company_id)}

    seen_ids: set[str] = set()
    seen_pairs: set[tuple[str, str]] = set()
    results: List[Dict[str, Any]] = []
    new_departments: set[str] = set()
    owner_count = 0
    archived_matches = 0

    for index, raw in enumerate(rows):
        row_no = int(raw.get("row") or (index + 2))
        raw_name = str(raw.get("name") or "").strip()
        raw_department = str(raw.get("department") or "").strip()
        try:
            item = _normalize_import_row(raw)
        except ValueError as exc:
            results.append({
                "row": row_no, "name": raw_name, "department": raw_department,
                "status": "error", "reasons": [str(exc)], "warnings": [],
            })
            continue

        reasons: List[str] = []
        warnings: List[str] = []
        id_card = item["id_card_no"]
        pair = (item["name"], item["department"])

        if id_card:
            if id_card in seen_ids:
                reasons.append("文件内身份证号重复")
            elif id_card in active_ids:
                reasons.append("身份证号已存在于在职员工")
        else:
            if pair in seen_pairs:
                reasons.append("文件内姓名+部门重复")
            elif pair in active_pairs:
                reasons.append("同姓名+部门的在职员工已存在")

        if not reasons:
            if id_card and id_card in archived_ids:
                warnings.append("存在已离职的同身份证员工，将按新员工建档")
            elif not id_card and pair in archived_pairs:
                warnings.append("存在已离职的同名同部门员工，将按新员工建档")

        if reasons:
            results.append({
                "row": row_no, "name": item["name"], "department": item["department"],
                "status": "duplicate", "reasons": reasons, "warnings": warnings,
            })
            continue

        if id_card:
            seen_ids.add(id_card)
        else:
            seen_pairs.add(pair)
        if warnings:
            archived_matches += 1
        if item["is_owner"]:
            owner_count += 1
        if item["department"] not in registered_departments:
            new_departments.add(item["department"])
            registered_departments.add(item["department"])
        results.append({
            "row": row_no, "name": item["name"], "department": item["department"],
            "status": "new", "reasons": [], "warnings": warnings, "item": item,
        })

    return {
        "total": len(rows),
        "valid_count": sum(1 for r in results if r["status"] == "new"),
        "duplicate_count": sum(1 for r in results if r["status"] == "duplicate"),
        "error_count": sum(1 for r in results if r["status"] == "error"),
        "rows": results,
        "new_departments": sorted(new_departments),
        "owner_count": owner_count,
        "archived_matches": archived_matches,
    }


async def parse_employee_import(company_id: str, rows: List[Dict[str, Any]]) -> Dict[str, Any]:
    """批量导入预览：只读，不写库、不登记部门。"""
    await _ensure_db_ready()
    conn = await get_conn()
    try:
        plan = await _employee_import_plan(conn, company_id, rows)
        # item 是内部归一化结果，不返回给前端
        for row in plan["rows"]:
            row.pop("item", None)
        return plan
    finally:
        await conn.close()


async def import_employees(company_id: str, rows: List[Dict[str, Any]]) -> Dict[str, Any]:
    """确认导入：重新校验后仅插入 new 行；整批一次提交。"""
    await _ensure_db_ready()
    conn = await get_conn()
    try:
        plan = await _employee_import_plan(conn, company_id, rows)
        now = _now_iso()
        imported = 0
        created: List[Dict[str, Any]] = []
        for row in plan["rows"]:
            item = row.pop("item", None)
            if row["status"] != "new" or not item:
                continue
            await _ensure_department_registered(conn, company_id, item["department"])
            eid = f"emp-{_uid()}"
            await conn.execute(
                "INSERT INTO employees (id, company_id, name, department, base_salary, "
                "social_security_base, housing_fund_base, is_owner, hire_date, "
                "special_additional_deduction, id_card_no, bank_account_no, is_active, created_at, updated_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 1, ?, ?)",
                (
                    eid, company_id, item["name"], item["department"], item["base_salary"],
                    item["social_security_base"], item["housing_fund_base"],
                    1 if item["is_owner"] else 0, item["hire_date"],
                    item["special_additional_deduction"], item["id_card_no"],
                    item["bank_account_no"], now, now,
                ),
            )
            imported += 1
            row["status"] = "imported"
            created.append({"id": eid, "name": item["name"], "department": item["department"], "is_owner": item["is_owner"]})
        await conn.commit()
        return {
            **{k: v for k, v in plan.items() if k != "rows"},
            "imported": imported,
            "rows": plan["rows"],
            "created": created,
        }
    finally:
        await conn.close()


async def list_employees(company_id: str) -> List[Dict[str, Any]]:
    await _ensure_db_ready()
    conn = await get_conn()
    try:
        cursor = await conn.execute(
            "SELECT * FROM employees WHERE company_id = ? AND is_active = 1 ORDER BY department ASC, name ASC",
            (company_id,),
        )
        rows = await cursor.fetchall()
        return [_serialize_employee(r) for r in rows]
    finally:
        await conn.close()


async def get_employee(company_id: str, employee_id: str) -> Optional[Dict[str, Any]]:
    """编辑弹窗专用详情：包含完整 PII，权限由路由层限制为记账角色。"""
    await _ensure_db_ready()
    conn = await get_conn()
    try:
        cursor = await conn.execute(
            "SELECT * FROM employees WHERE company_id = ? AND id = ?",
            (company_id, employee_id),
        )
        row = await cursor.fetchone()
        return _serialize_employee(row, include_pii=True) if row else None
    finally:
        await conn.close()

async def create_employee(company_id: str, name: str, department: str,
                          base_salary: Any, social_security_base: Any,
                          is_owner: bool = False,
                          hire_date: Any = None,
                          special_additional_deduction: Any = ZERO,
                          housing_fund_base: Any = None,
                          id_card_no: Any = None,
                          bank_account_no: Any = None) -> Dict[str, Any]:
    await _ensure_db_ready()
    conn = await get_conn()
    try:
        eid = f"emp-{_uid()}"
        now = _now_iso()
        base_salary = money(base_salary, allow_negative=False)
        social_security_base = money(social_security_base, allow_negative=False)
        hf_base = money(housing_fund_base, allow_negative=False) if housing_fund_base is not None else None
        hire_date = _normalize_hire_date(hire_date)
        special = money(special_additional_deduction, allow_negative=False)
        id_card = _normalize_id_card(id_card_no)
        bank_account = _normalize_bank_account(bank_account_no)
        # 新部门直接落进账套字典，用户不必先去「部门设置」登记
        await _ensure_department_registered(conn, company_id, department)
        try:
            await conn.execute(
                "INSERT INTO employees (id, company_id, name, department, base_salary, social_security_base, housing_fund_base, is_owner, hire_date, special_additional_deduction, id_card_no, bank_account_no, is_active, created_at, updated_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 1, ?, ?)",
                (eid, company_id, name, department, base_salary, social_security_base, hf_base, 1 if is_owner else 0, hire_date, special, id_card, bank_account, now, now),
            )
            await conn.commit()
        except Exception as exc:  # noqa: BLE001
            message = str(exc).lower()
            if "unique" in message or "duplicate" in message:
                raise ValueError("身份证号已存在于本账套其他员工") from exc
            raise
        return _serialize_employee({
            "id": eid, "company_id": company_id, "name": name, "department": department,
            "base_salary": base_salary, "social_security_base": social_security_base,
            "housing_fund_base": hf_base,
            "is_owner": 1 if is_owner else 0, "hire_date": hire_date,
            "special_additional_deduction": special,
            "is_active": 1, "created_at": now, "updated_at": now,
        })
    finally:
        await conn.close()

async def update_employee(company_id: str, employee_id: str, updates: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    await _ensure_db_ready()
    conn = await get_conn()
    try:
        fields = []
        values = []
        for key in (
            "name", "department", "base_salary", "social_security_base", "housing_fund_base",
            "is_active", "is_owner", "hire_date", "special_additional_deduction",
            "id_card_no", "bank_account_no",
        ):
            if key not in updates:
                continue
            value = updates[key]
            if key in {"is_owner", "is_active"}:
                if value is None:
                    continue
                coerced: Any = 1 if value else 0
            elif key == "housing_fund_base":
                coerced = money(value, allow_negative=False) if value is not None else None
            elif key in {"base_salary", "social_security_base", "special_additional_deduction"}:
                coerced = money(value, allow_negative=False)
            elif key == "hire_date":
                coerced = _normalize_hire_date(value)
            elif key == "id_card_no":
                coerced = _normalize_id_card(value)
            elif key == "bank_account_no":
                coerced = _normalize_bank_account(value)
            else:
                coerced = value
            fields.append(f"{key} = ?")
            values.append(coerced)
        if not fields:
            return None
        if "department" in updates:
            # 改到新部门时同样自动登记，避免工资表出现字典外的部门
            await _ensure_department_registered(conn, company_id, str(updates["department"]))
        fields.append("updated_at = ?")
        values.append(_now_iso())
        values.extend([company_id, employee_id])
        
        try:
            await conn.execute(
                f"UPDATE employees SET {', '.join(fields)} WHERE company_id = ? AND id = ?",
                values,
            )
            await conn.commit()
        except Exception as exc:  # noqa: BLE001
            message = str(exc).lower()
            if "unique" in message or "duplicate" in message:
                raise ValueError("身份证号已存在于本账套其他员工") from exc
            raise
        
        cursor = await conn.execute("SELECT * FROM employees WHERE company_id = ? AND id = ?", (company_id, employee_id))
        row = await cursor.fetchone()
        return _serialize_employee(row) if row else None
    finally:
        await conn.close()

async def archive_employee(company_id: str, employee_id: str) -> bool:
    await _ensure_db_ready()
    conn = await get_conn()
    try:
        now = _now_iso()
        cursor = await conn.execute(
            "UPDATE employees SET is_active = 0, updated_at = ? WHERE company_id = ? AND id = ?",
            (now, company_id, employee_id),
        )
        await conn.commit()
        return cursor.rowcount > 0
    finally:
        await conn.close()


async def social_insurance_month_summary(company_id: str, year: int) -> Dict[str, Dict[str, Any]]:
    """按月汇总已计提的社保净额（已剔除公积金）：社保申报事项的唯一判定信号。

    返回 ``{month: {"personal", "company", "ssPaid"}}``，只含社保净额 > 0 的月份。

    只认计提凭证已过账的工资表：打开工资页就会按员工档案预填一张草稿（档案社保基数
    有默认值），草稿和档案都不能说明真有人交社保；计提被冲销后同样不再算。
    工资表的社保列是「社保公积金」合并口径，这里按计提凭证同一套比例拆分（缓存列优先），
    纯公积金月份不算。纯读不回写（_housing_fund_totals 会回写缓存列，这里不走它）。
    """
    await _ensure_db_ready()
    conn = await get_conn()
    try:
        sheet_rows = await (await conn.execute(
            "SELECT ss.id, ss.company_id, ss.month, ss.ss_paid_voucher_id, "
            "ss.personal_housing_fund_total, ss.company_housing_fund_total "
            "FROM salary_sheets ss "
            "JOIN journal_entries acc ON acc.id = ss.accrual_voucher_id "
            "  AND acc.company_id = ss.company_id AND acc.status = 'posted' "
            "WHERE ss.company_id = ? AND ss.month LIKE ?",
            (company_id, f"{year}-%"),
        )).fetchall()
        sheets = [dict(r) for r in sheet_rows]
        if not sheets:
            return {}
        placeholders = ", ".join("?" for _ in sheets)
        record_rows = await (await conn.execute(
            f"SELECT sheet_id, employee_id, personal_social_security, company_social_security "
            f"FROM salary_records WHERE sheet_id IN ({placeholders})",
            [s["id"] for s in sheets],
        )).fetchall()
        records_by_sheet: Dict[str, List[Dict[str, Any]]] = defaultdict(list)
        for r in record_rows:
            records_by_sheet[str(r["sheet_id"])].append(dict(r))
        ss_statuses = await _entry_statuses(company_id, [s.get("ss_paid_voucher_id") for s in sheets])

        out: Dict[str, Dict[str, Any]] = {}
        for sheet in sheets:
            records = records_by_sheet.get(str(sheet["id"]), [])
            if not records:
                continue
            personal_total = money(sum((money(r["personal_social_security"]) for r in records), ZERO))
            company_total = money(sum((money(r["company_social_security"]) for r in records), ZERO))
            if personal_total <= ZERO and company_total <= ZERO:
                continue
            stored_personal = money(sheet.get("personal_housing_fund_total") or ZERO)
            stored_company = money(sheet.get("company_housing_fund_total") or ZERO)
            if stored_personal > ZERO or stored_company > ZERO:
                personal_hf = min(stored_personal, personal_total)
                company_hf = min(stored_company, company_total)
            else:
                _, personal_hf, company_hf = await _per_employee_housing_fund_parts(conn, sheet, records)
            personal_social = money(personal_total - personal_hf)
            company_social = money(company_total - company_hf)
            if personal_social <= ZERO and company_social <= ZERO:
                continue
            out[str(sheet["month"])] = {
                "personal": personal_social,
                "company": company_social,
                "ssPaid": ss_statuses.get(str(sheet.get("ss_paid_voucher_id") or "")) == "posted",
            }
        return out
    finally:
        await conn.close()


async def sum_owner_salary_cost(company_id: str, fiscal_year: int) -> Decimal:
    """业主/投资者本人年度工资薪金（应发口径 = 基本工资 + 奖金 + 津贴 + 已计提年终奖）。

    经营所得 B 表"业主工资不得税前扣除"调增的自动预填来源：名册里标记
    is_owner 的员工的年度工资记录与年终奖记录合计。无业主标记或无记录时返回 0。
    注意这是"计入费用的应发工资"，个人社保与个税是代扣项，不属于调增口径。
    """
    from services.salary_iit_service import _table_exists

    await _ensure_db_ready()
    conn = await get_conn()
    try:
        cursor = await conn.execute(
            "SELECT COALESCE(SUM(sr.base_salary + sr.bonus + sr.allowance - sr.deduction), 0) AS total "
            "FROM salary_records sr "
            "JOIN employees e ON e.id = sr.employee_id "
            "JOIN salary_sheets ss ON ss.id = sr.sheet_id "
            "WHERE e.company_id = ? AND e.is_owner = 1 AND ss.month LIKE ? "
            "AND ss.status IN ('accrued', 'paid')",
            (company_id, f"{fiscal_year}-%"),
        )
        row = await cursor.fetchone()
        total = money(row["total"] if row else 0)
        if await _table_exists(conn, "annual_bonus_sheets") and await _table_exists(conn, "annual_bonus_records"):
            ab_cursor = await conn.execute(
                "SELECT COALESCE(SUM(brec.bonus_amount), 0) AS total "
                "FROM annual_bonus_records brec "
                "JOIN employees e ON e.id = brec.employee_id "
                "JOIN annual_bonus_sheets bsheet ON bsheet.id = brec.sheet_id "
                "WHERE e.company_id = ? AND e.is_owner = 1 AND bsheet.fiscal_year = ? "
                "AND bsheet.status IN ('accrued', 'paid')",
                (company_id, int(fiscal_year)),
            )
            ab_row = await ab_cursor.fetchone()
            total = money(total + money(ab_row["total"] if ab_row else 0))
        return total
    finally:
        await conn.close()

# --- Salary Sheets & Records ---

def _clamp_ss_base(base_amount: Decimal) -> Decimal:
    """社保公积金缴费基数限幅（当地社平的 60%-300%，由配置决定；0 表示不限制）。"""
    from config import SOCIAL_SECURITY_BASE_MAX, SOCIAL_SECURITY_BASE_MIN

    if SOCIAL_SECURITY_BASE_MIN > 0 and base_amount < money(str(SOCIAL_SECURITY_BASE_MIN)):
        return money(str(SOCIAL_SECURITY_BASE_MIN))
    if SOCIAL_SECURITY_BASE_MAX > 0 and base_amount > money(str(SOCIAL_SECURITY_BASE_MAX)):
        return money(str(SOCIAL_SECURITY_BASE_MAX))
    return base_amount


def _effective_housing_fund_base(
    social_security_base: Any, housing_fund_base: Any = None
) -> Decimal:
    """公积金缴费基数：显式配置时直接取该基数（0=停缴），未配置（None）才跟随社保基数。

    显式配置的公积金基数不走社保下限限幅（地方公积金下限常低于社平 60%）。
    """
    if housing_fund_base is not None:
        return money(housing_fund_base, allow_negative=False)
    return _clamp_ss_base(money(social_security_base, allow_negative=False))


def calculate_initial_withholdings(
    base: Any,
    rates: Optional[dict[str, Decimal]] = None,
    *,
    housing_fund_base: Any = None,
) -> tuple[Decimal, Decimal, Decimal, Decimal]:
    """计算个人社保、个人公积金、单位社保、单位公积金四项初始金额。

    社保基数按 SOCIAL_SECURITY_BASE_MIN/MAX 限幅（0 表示不限制）；
    公积金基数在未显式指定（housing_fund_base is None）时跟随限幅后的社保基数，显式指定时按其独立计算。
    返回 (个人社保, 个人公积金, 单位社保, 单位公积金)。
    """
    rates = rates or default_payroll_rates()
    ss_base = _clamp_ss_base(money(base, allow_negative=False))
    hf_base = _effective_housing_fund_base(base, housing_fund_base)
    personal_social = money(ss_base * rates["socialPersonal"])
    personal_hf = money(hf_base * rates["housingPersonal"])
    company_social = money(ss_base * rates["socialCompany"])
    company_hf = money(hf_base * rates["housingCompany"])
    return personal_social, personal_hf, company_social, company_hf


def calculate_initial_social_security(
    base: Any,
    rates: Optional[dict[str, Decimal]] = None,
    *,
    housing_fund_base: Any = None,
) -> tuple[Decimal, Decimal]:
    """计算社保公积金草稿金额（费率优先取账套档案，缺省回落 config 杭州口径）。

    个人 = 社保（养老+医疗+失业）+ 公积金；单位 = 社保（养老+医疗+失业+工伤）+ 公积金。
    返回 (个人合计, 单位合计)，保持既有调用兼容。
    """
    p_si, p_hf, c_si, c_hf = calculate_initial_withholdings(
        base, rates, housing_fund_base=housing_fund_base
    )
    return money(p_si + p_hf), money(c_si + c_hf)


def _is_roster_updated_after_prev(
    emp: Dict[str, Any], prev_r: Optional[Dict[str, Any]]
) -> bool:
    if not prev_r:
        return False
    return str(emp.get("updated_at") or "") > str(prev_r.get("updated_at") or "")


def _carry_forward_or_init_record(
    emp: Dict[str, Any],
    prev_r: Optional[Dict[str, Any]],
    rates: Dict[str, Any],
) -> tuple[
    Decimal, Decimal, Decimal, Decimal,
    Decimal, Decimal, Decimal, Decimal,
    Optional[Decimal], Optional[Decimal], Decimal, Decimal,
    Decimal, Decimal,
]:
    """计算单员工资明细：自动带出上一期固定工资与社保公积金，一次性的奖金/扣款默认清零。

    规则：
    1. 基本工资始终以花名册最新值为准；
    2. 固定津贴（allowance）沿用上期；奖金（bonus）与考勤扣款（deduction）新月默认清零；
    3. 花名册在上一期工资记录之后被修改过（如调薪/调基），按新基数重算五险一金，
       否则沿用上期实际回填的个人/单位社保与公积金明细；
    4. 无历史记录的新员工按花名册初始值计算。
    """
    if prev_r:
        roster_updated = _is_roster_updated_after_prev(emp, prev_r)
        base_sal = money(emp.get("base_salary") or prev_r.get("base_salary") or ZERO)
        bonus = ZERO
        allowance = money(prev_r.get("allowance") or ZERO)
        deduction = ZERO
        pers_tax = money(prev_r.get("personal_tax") or ZERO)

        if roster_updated:
            ss_base = emp.get("social_security_base") or ZERO
            hf_base = emp.get("housing_fund_base")
            pers_si, pers_hf, comp_si, comp_hf = calculate_initial_withholdings(
                ss_base, rates, housing_fund_base=hf_base
            )
            pers_ss = money(pers_si + pers_hf)
            comp_ss = money(comp_si + comp_hf)
        else:
            pers_ss = money(prev_r.get("personal_social_security") or ZERO)
            comp_ss = money(prev_r.get("company_social_security") or ZERO)
            if prev_r.get("personal_housing_fund") is not None:
                pers_hf = money(prev_r["personal_housing_fund"])
                pers_si = money(pers_ss - pers_hf) if pers_ss >= pers_hf else ZERO
            else:
                pers_hf = None
                pers_si = pers_ss

            if prev_r.get("company_housing_fund") is not None:
                comp_hf = money(prev_r["company_housing_fund"])
                comp_si = money(comp_ss - comp_hf) if comp_ss >= comp_hf else ZERO
            else:
                comp_hf = None
                comp_si = comp_ss

        gross = money(base_sal + bonus + allowance - deduction)
        net_sal = money(gross - pers_ss - pers_tax)
        tot_cost = money(gross + comp_ss)
    else:
        base_sal = money(emp.get("base_salary") or ZERO)
        bonus = ZERO
        allowance = ZERO
        deduction = ZERO
        pers_tax = ZERO
        ss_base = emp.get("social_security_base") or ZERO
        hf_base = emp.get("housing_fund_base")
        pers_si, pers_hf, comp_si, comp_hf = calculate_initial_withholdings(
            ss_base, rates, housing_fund_base=hf_base
        )
        pers_ss = money(pers_si + pers_hf)
        comp_ss = money(comp_si + comp_hf)
        gross = base_sal
        net_sal = money(base_sal - pers_ss)
        tot_cost = money(base_sal + comp_ss)

    return (
        base_sal, bonus, allowance, deduction,
        pers_ss, comp_ss, pers_tax, gross,
        pers_hf, comp_hf, pers_si, comp_si,
        net_sal, tot_cost,
    )


def _needs_carry_forward_iit_recalc(
    emp: Dict[str, Any], prev_r: Optional[Dict[str, Any]]
) -> bool:
    """判断跨月延续时是否需要重算该员工当月累计预扣个税。"""
    if not prev_r:
        return False
    return (
        money(prev_r.get("personal_tax") or ZERO) > ZERO
        or money(prev_r.get("bonus") or ZERO) > ZERO
        or money(prev_r.get("deduction") or ZERO) > ZERO
        or _is_roster_updated_after_prev(emp, prev_r)
    )


async def _apply_auto_iit_and_carry_rd_allocations(
    company_id: str,
    month: str,
    sheet_id: str,
    prev_month: Optional[str],
    iit_items: list[Dict[str, Any]],
    active_employee_ids: list[str],
    *,
    user_id: Optional[str] = None,
    force_replace_rd: bool = False,
) -> None:
    """在新月草稿落库且释放外层 aiosqlite 连接后，重算个税并延续上月有效研发工时分配。"""
    if iit_items:
        tax_by_emp: Dict[str, Decimal] = {}
        try:
            from services.salary_iit_service import preview_sheet_individual_income_tax

            iit_res = await preview_sheet_individual_income_tax(company_id, month, iit_items)
            tax_by_emp = {
                str(item["employeeId"]): money(item.get("taxDue") or ZERO, allow_negative=False)
                for item in (iit_res.get("items") or [])
                if item.get("employeeId")
            }
        except ValueError:
            tax_by_emp = {}

        if tax_by_emp:
            conn = await get_conn()
            try:
                cursor_recs = await conn.execute(
                    "SELECT id, employee_id, base_salary, bonus, allowance, deduction, "
                    "personal_social_security FROM salary_records WHERE sheet_id = ?",
                    (sheet_id,),
                )
                rec_rows = [dict(r) for r in await cursor_recs.fetchall()]
                now = _now_iso()
                changed = False
                for row in rec_rows:
                    eid = str(row["employee_id"])
                    if eid not in tax_by_emp:
                        continue
                    pers_tax = tax_by_emp[eid]
                    gross = money(
                        money(row["base_salary"])
                        + money(row["bonus"])
                        + money(row["allowance"])
                        - money(row["deduction"])
                    )
                    net_sal = money(gross - money(row["personal_social_security"]) - pers_tax)
                    await conn.execute(
                        "UPDATE salary_records SET personal_tax = ?, net_salary = ?, updated_at = ? "
                        "WHERE id = ? AND sheet_id = ?",
                        (pers_tax, net_sal, now, row["id"], sheet_id),
                    )
                    changed = True
                if changed:
                    await conn.commit()
            finally:
                await conn.close()

    if prev_month and active_employee_ids:
        from uuid import uuid4
        from sqlalchemy import delete, select
        from db.models import RdProject, RdSalaryAllocation
        from db.session import session_scope
        from services.rd_allocation_service import _month_range

        month_start, month_end = _month_range(month)
        active_set = set(active_employee_ids)
        async with session_scope() as session:
            existing_rows = (
                await session.execute(
                    select(RdSalaryAllocation.id).where(
                        RdSalaryAllocation.company_id == company_id,
                        RdSalaryAllocation.month == month,
                    )
                )
            ).scalars().all()
            if force_replace_rd and existing_rows:
                await session.execute(
                    delete(RdSalaryAllocation).where(
                        RdSalaryAllocation.company_id == company_id,
                        RdSalaryAllocation.month == month,
                    )
                )
                existing_rows = []
            if not existing_rows:
                prev_allocs = (
                    await session.execute(
                        select(RdSalaryAllocation).where(
                            RdSalaryAllocation.company_id == company_id,
                            RdSalaryAllocation.month == prev_month,
                            RdSalaryAllocation.employee_id.in_(active_set),
                        )
                    )
                ).scalars().all()
                if prev_allocs:
                    proj_ids = {a.project_id for a in prev_allocs}
                    projects = (
                        await session.execute(
                            select(RdProject).where(
                                RdProject.company_id == company_id,
                                RdProject.id.in_(proj_ids),
                            )
                        )
                    ).scalars().all()
                    valid_projects = {
                        p.id
                        for p in projects
                        if p.status in {"active", "completed"}
                        and p.start_date <= month_end
                        and (not p.end_date or p.end_date >= month_start)
                    }
                    now_dt = datetime.now(timezone.utc)
                    for alloc in prev_allocs:
                        if alloc.project_id not in valid_projects:
                            continue
                        session.add(
                            RdSalaryAllocation(
                                id=str(uuid4()),
                                company_id=company_id,
                                month=month,
                                employee_id=alloc.employee_id,
                                project_id=alloc.project_id,
                                allocation_rate=alloc.allocation_rate,
                                allocation_basis=alloc.allocation_basis,
                                created_by=user_id or alloc.created_by or "system",
                                created_at=now_dt,
                                updated_at=now_dt,
                            )
                        )


async def _sync_draft_sheet(conn, sheet: Dict[str, Any]) -> Dict[str, Any]:
    """读取已有工资表时的自愈逻辑：

    - status=pending_review 且计提凭证已复核过账 → 修正为 accrued（修 maker_checker 死链）；
    - status=draft 但计提凭证已存在（崩溃发生在状态更新前）→ 找回凭证并恢复状态；
    - status=draft 时把名单里新增的在职员工补进工资表（月中入职场景）。
    """
    sheet_id = sheet["id"]
    sheet = await _sync_sheet_lifecycle(conn, sheet)
    status = str(sheet.get("status") or "draft")
    accrual_generation = _generation(sheet, "accrual_generation")

    if status == "draft":
        recovered = await _find_entry_by_source(
            sheet["company_id"],
            SOURCE_ACCRUAL,
            _fingerprint("salary-accrual", sheet_id, accrual_generation),
        )
        if recovered:
            now = _now_iso()
            healed_status = "accrued" if recovered["status"] == "posted" else "pending_review"
            await conn.execute(
                "UPDATE salary_sheets SET status = ?, accrual_voucher_id = ?, updated_at = ? WHERE id = ?",
                (healed_status, recovered["id"], now, sheet_id),
            )
            await conn.commit()
            sheet["status"] = healed_status
            sheet["accrual_voucher_id"] = recovered["id"]
            status = healed_status

    if status == "draft":
        # 补齐月中新入职员工（幂等：只补缺失的 employee_id）
        cursor_emp = await conn.execute(
            "SELECT * FROM employees WHERE company_id = ? AND is_active = 1",
            (sheet["company_id"],),
        )
        employees = [dict(r) for r in await cursor_emp.fetchall()]
        cursor_ids = await conn.execute(
            "SELECT employee_id FROM salary_records WHERE sheet_id = ?",
            (sheet_id,),
        )
        existing_ids = {str(row["employee_id"]) for row in await cursor_ids.fetchall()}
        missing = [
            e for e in employees
            if str(e["id"]) not in existing_ids and _employed_in_month(e, str(sheet["month"]))
        ]
        if missing:
            now = _now_iso()
            records = list(sheet.get("records") or [])
            rates = await load_payroll_rates(conn, str(sheet["company_id"]))
            cursor_prev = await conn.execute(
                "SELECT id FROM salary_sheets WHERE company_id = ? AND month < ? ORDER BY month DESC LIMIT 1",
                (sheet["company_id"], sheet["month"]),
            )
            prev_row = await cursor_prev.fetchone()
            prev_recs: Dict[str, Dict[str, Any]] = {}
            if prev_row:
                cursor_pr = await conn.execute(
                    "SELECT * FROM salary_records WHERE sheet_id = ?",
                    (prev_row["id"],),
                )
                for pr in await cursor_pr.fetchall():
                    prev_recs[str(pr["employee_id"])] = dict(pr)

            for emp in missing:
                prev_r = prev_recs.get(str(emp["id"]))
                (
                    base_sal, bonus, allowance, deduction,
                    pers_ss, comp_ss, pers_tax, gross,
                    pers_hf, comp_hf, pers_si, comp_si,
                    net_sal, tot_cost,
                ) = _carry_forward_or_init_record(emp, prev_r, rates)
                rec_id = f"srec-{_uid()}"
                await conn.execute(
                    "INSERT INTO salary_records (id, sheet_id, employee_id, employee_name, base_salary, bonus, allowance, deduction, personal_social_security, personal_tax, company_social_security, net_salary, total_cost, personal_housing_fund, company_housing_fund, created_at, updated_at) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (rec_id, sheet_id, emp["id"], emp["name"], base_sal, bonus, allowance, deduction, pers_ss, pers_tax, comp_ss, net_sal, tot_cost, pers_hf, comp_hf, now, now),
                )
                records.append({
                    "id": rec_id, "sheet_id": sheet_id, "employee_id": emp["id"], "employee_name": emp["name"],
                    "base_salary": money_text(base_sal), "bonus": money_text(bonus), "allowance": money_text(allowance), "deduction": money_text(deduction),
                    "personal_social_security": money_text(pers_ss), "personal_tax": money_text(pers_tax), "company_social_security": money_text(comp_ss),
                    "personal_housing_fund": money_text(pers_hf) if pers_hf is not None else None,
                    "company_housing_fund": money_text(comp_hf) if comp_hf is not None else None,
                    "personal_social_insurance": money_text(pers_si), "company_social_insurance": money_text(comp_si),
                    "net_salary": money_text(net_sal), "total_cost": money_text(tot_cost), "created_at": now, "updated_at": now
                })
            await conn.execute("UPDATE salary_sheets SET updated_at = ? WHERE id = ?", (now, sheet_id))
            await conn.commit()
            sheet["records"] = records
    return sheet


async def _load_existing_sheet_dict(conn, sheet_row: Any) -> Dict[str, Any]:
    sheet = dict(sheet_row)
    cursor_recs = await conn.execute(
        "SELECT * FROM salary_records WHERE sheet_id = ?",
        (sheet["id"],),
    )
    recs = await cursor_recs.fetchall()
    sheet["records"] = [_serialize_money_fields(dict(r)) for r in recs]
    return sheet


async def get_or_create_salary_sheet(company_id: str, month: str) -> Dict[str, Any]:
    await _ensure_db_ready()
    conn = await get_conn()
    try:
        # Check if sheet exists
        cursor = await conn.execute(
            "SELECT * FROM salary_sheets WHERE company_id = ? AND month = ?",
            (company_id, month),
        )
        sheet_row = await cursor.fetchone()

        if sheet_row:
            sheet = await _load_existing_sheet_dict(conn, sheet_row)
            start = await _book_start_month(conn, company_id)
            # 启用月之前的历史工资表只读展示：不跑自愈补人/回写，避免静默改动账套范围外的数据。
            if start and str(month)[:7] < start:
                return await _enrich_salary_sheet(conn, sheet)
            sheet = await _sync_draft_sheet(conn, sheet)
            return await _enrich_salary_sheet(conn, sheet)

        # If not, create a new draft sheet. 已存在的历史工资表仍可查看，避免数据不可见后无从处理。
        await _assert_salary_month_in_book_range(conn, company_id, month)
        sheet_id = f"sht-{_uid()}"
        now = _now_iso()

        await conn.execute(
            "INSERT INTO salary_sheets (id, company_id, month, status, created_at, updated_at) VALUES (?, ?, ?, 'draft', ?, ?)",
            (sheet_id, company_id, month, now, now),
        )

        # Load all active employees hired in or before this month
        cursor_emp = await conn.execute(
            "SELECT * FROM employees WHERE company_id = ? AND is_active = 1",
            (company_id,),
        )
        employees = [
            dict(emp) for emp in await cursor_emp.fetchall()
            if _employed_in_month(dict(emp), month)
        ]

        # 查找上一个历史自然月的工资表（优先查找 month 之前最近的有效月份）
        cursor_prev_sheet = await conn.execute(
            "SELECT id, month FROM salary_sheets WHERE company_id = ? AND month < ? ORDER BY month DESC LIMIT 1",
            (company_id, month),
        )
        prev_sheet_row = await cursor_prev_sheet.fetchone()
        prev_month = str(prev_sheet_row["month"]) if prev_sheet_row else None
        prev_records_by_emp: Dict[str, Dict[str, Any]] = {}
        if prev_sheet_row:
            cursor_prev_recs = await conn.execute(
                "SELECT * FROM salary_records WHERE sheet_id = ?",
                (prev_sheet_row["id"],),
            )
            for r in await cursor_prev_recs.fetchall():
                prev_records_by_emp[str(r["employee_id"])] = dict(r)

        records = []
        iit_items: list[Dict[str, Any]] = []
        active_employee_ids: list[str] = []
        rates = await load_payroll_rates(conn, company_id)
        tot_p_hf = ZERO
        tot_c_hf = ZERO
        for emp in employees:
            emp_id = str(emp["id"])
            active_employee_ids.append(emp_id)
            prev_r = prev_records_by_emp.get(emp_id)
            (
                base_sal, bonus, allowance, deduction,
                pers_ss, comp_ss, pers_tax, gross,
                pers_hf, comp_hf, pers_si, comp_si,
                net_sal, tot_cost,
            ) = _carry_forward_or_init_record(emp, prev_r, rates)
            if pers_hf is not None:
                tot_p_hf = money(tot_p_hf + pers_hf)
            if comp_hf is not None:
                tot_c_hf = money(tot_c_hf + comp_hf)
            if _needs_carry_forward_iit_recalc(emp, prev_r):
                iit_items.append({
                    "employeeId": emp_id,
                    "gross": max(gross, ZERO),
                    "withheld": max(pers_ss, ZERO),
                })

            rec_id = f"srec-{_uid()}"
            await conn.execute(
                "INSERT INTO salary_records (id, sheet_id, employee_id, employee_name, base_salary, bonus, allowance, deduction, personal_social_security, personal_tax, company_social_security, net_salary, total_cost, personal_housing_fund, company_housing_fund, created_at, updated_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (rec_id, sheet_id, emp["id"], emp["name"], base_sal, bonus, allowance, deduction, pers_ss, pers_tax, comp_ss, net_sal, tot_cost, pers_hf, comp_hf, now, now),
            )
            records.append({
                "id": rec_id, "sheet_id": sheet_id, "employee_id": emp["id"], "employee_name": emp["name"],
                "base_salary": money_text(base_sal), "bonus": money_text(bonus), "allowance": money_text(allowance), "deduction": money_text(deduction),
                "personal_social_security": money_text(pers_ss), "personal_tax": money_text(pers_tax), "company_social_security": money_text(comp_ss),
                "personal_housing_fund": money_text(pers_hf) if pers_hf is not None else None,
                "company_housing_fund": money_text(comp_hf) if comp_hf is not None else None,
                "personal_social_insurance": money_text(pers_si), "company_social_insurance": money_text(comp_si),
                "net_salary": money_text(net_sal), "total_cost": money_text(tot_cost), "created_at": now, "updated_at": now
            })

        await conn.execute(
            "UPDATE salary_sheets SET personal_housing_fund_total = ?, company_housing_fund_total = ?, updated_at = ? WHERE id = ?",
            (tot_p_hf, tot_c_hf, now, sheet_id),
        )
        await conn.commit()

        if iit_items or (prev_month and active_employee_ids):
            await conn.close()
            conn = None
            await _apply_auto_iit_and_carry_rd_allocations(
                company_id,
                month,
                sheet_id,
                prev_month,
                iit_items,
                active_employee_ids,
                force_replace_rd=False,
            )
            conn = await get_conn()
            cursor_reloaded = await conn.execute(
                "SELECT * FROM salary_sheets WHERE id = ?", (sheet_id,)
            )
            reloaded_row = await cursor_reloaded.fetchone()
            sheet = await _load_existing_sheet_dict(conn, reloaded_row)
            return await _enrich_salary_sheet(conn, sheet)

        sheet = {
            "id": sheet_id, "company_id": company_id, "month": month, "status": "draft",
            "accrual_voucher_id": None, "payment_voucher_id": None,
            "ss_paid_voucher_id": None, "hf_paid_voucher_id": None, "tax_paid_voucher_id": None,
            "accrual_generation": 0, "payment_generation": 0, "ss_generation": 0,
            "hf_generation": 0, "tax_generation": 0,
            "personal_housing_fund_total": tot_p_hf, "company_housing_fund_total": tot_c_hf,
            "created_at": now, "updated_at": now, "records": records
        }
        return await _enrich_salary_sheet(conn, sheet)
    finally:
        if conn is not None:
            await conn.close()


async def sync_draft_sheet_from_previous(
    company_id: str,
    month: str,
    *,
    user_id: Optional[str] = None,
) -> Dict[str, Any]:
    """将草稿状态工资表重新同步为「最新花名册 + 上月固定工资与社保 + 累计预扣个税 + 研发工时」。"""
    await _ensure_db_ready()
    conn = await get_conn()
    try:
        await _assert_salary_month_in_book_range(conn, company_id, month)
        cursor = await conn.execute(
            "SELECT * FROM salary_sheets WHERE company_id = ? AND month = ?",
            (company_id, month),
        )
        sheet_row = await cursor.fetchone()
        if not sheet_row:
            raise ValueError("该月工资表不存在")
        sheet = await _sync_sheet_lifecycle(conn, dict(sheet_row))
        if str(sheet.get("status") or "draft") != "draft":
            raise ValueError("仅草稿状态的工资表支持重新同步上月数据")
        sheet_id = str(sheet["id"])

        cursor_prev = await conn.execute(
            "SELECT id, month FROM salary_sheets WHERE company_id = ? AND month < ? ORDER BY month DESC LIMIT 1",
            (company_id, month),
        )
        prev_sheet_row = await cursor_prev.fetchone()
        if not prev_sheet_row:
            raise ValueError("暂无上月工资表可同步")
        prev_month = str(prev_sheet_row["month"])

        cursor_prev_recs = await conn.execute(
            "SELECT * FROM salary_records WHERE sheet_id = ?",
            (prev_sheet_row["id"],),
        )
        prev_records_by_emp = {
            str(r["employee_id"]): dict(r) for r in await cursor_prev_recs.fetchall()
        }

        cursor_emp = await conn.execute(
            "SELECT * FROM employees WHERE company_id = ? AND is_active = 1",
            (company_id,),
        )
        employees = [
            dict(emp) for emp in await cursor_emp.fetchall()
            if _employed_in_month(dict(emp), month)
        ]

        cursor_existing = await conn.execute(
            "SELECT id, employee_id FROM salary_records WHERE sheet_id = ?",
            (sheet_id,),
        )
        existing_by_emp = {
            str(r["employee_id"]): dict(r) for r in await cursor_existing.fetchall()
        }
        active_emp_ids = [str(e["id"]) for e in employees]
        active_set = set(active_emp_ids)
        for eid in list(existing_by_emp.keys()):
            if eid not in active_set:
                await conn.execute(
                    "DELETE FROM salary_records WHERE sheet_id = ? AND employee_id = ?",
                    (sheet_id, eid),
                )

        rates = await load_payroll_rates(conn, company_id)
        now = _now_iso()
        tot_p_hf = ZERO
        tot_c_hf = ZERO
        iit_items: list[Dict[str, Any]] = []

        for emp in employees:
            emp_id = str(emp["id"])
            prev_r = prev_records_by_emp.get(emp_id)
            (
                base_sal, bonus, allowance, deduction,
                pers_ss, comp_ss, pers_tax, gross,
                pers_hf, comp_hf, _pers_si, _comp_si,
                net_sal, tot_cost,
            ) = _carry_forward_or_init_record(emp, prev_r, rates)
            if pers_hf is not None:
                tot_p_hf = money(tot_p_hf + pers_hf)
            if comp_hf is not None:
                tot_c_hf = money(tot_c_hf + comp_hf)
            if _needs_carry_forward_iit_recalc(emp, prev_r) or money(gross - pers_ss) > Decimal("5000"):
                iit_items.append({
                    "employeeId": emp_id,
                    "gross": max(gross, ZERO),
                    "withheld": max(pers_ss, ZERO),
                })

            existing = existing_by_emp.get(emp_id)
            if existing:
                await conn.execute(
                    "UPDATE salary_records SET employee_name = ?, base_salary = ?, bonus = ?, allowance = ?, deduction = ?, "
                    "personal_social_security = ?, personal_tax = ?, company_social_security = ?, net_salary = ?, total_cost = ?, "
                    "personal_housing_fund = ?, company_housing_fund = ?, updated_at = ? "
                    "WHERE id = ? AND sheet_id = ?",
                    (
                        emp["name"], base_sal, bonus, allowance, deduction,
                        pers_ss, pers_tax, comp_ss, net_sal, tot_cost,
                        pers_hf, comp_hf, now, existing["id"], sheet_id,
                    ),
                )
            else:
                rec_id = f"srec-{_uid()}"
                await conn.execute(
                    "INSERT INTO salary_records (id, sheet_id, employee_id, employee_name, base_salary, bonus, allowance, deduction, personal_social_security, personal_tax, company_social_security, net_salary, total_cost, personal_housing_fund, company_housing_fund, created_at, updated_at) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (rec_id, sheet_id, emp_id, emp["name"], base_sal, bonus, allowance, deduction, pers_ss, pers_tax, comp_ss, net_sal, tot_cost, pers_hf, comp_hf, now, now),
                )

        await conn.execute(
            "UPDATE salary_sheets SET personal_housing_fund_total = ?, company_housing_fund_total = ?, updated_at = ? WHERE id = ?",
            (tot_p_hf, tot_c_hf, now, sheet_id),
        )
        await conn.commit()
        await conn.close()
        conn = None

        await _apply_auto_iit_and_carry_rd_allocations(
            company_id,
            month,
            sheet_id,
            prev_month,
            iit_items,
            active_emp_ids,
            user_id=user_id,
            force_replace_rd=True,
        )
    finally:
        if conn is not None:
            await conn.close()

    return await get_or_create_salary_sheet(company_id, month)

async def update_salary_records(company_id: str, month: str, records: List[Dict[str, Any]]) -> Dict[str, Any]:
    await _ensure_db_ready()
    is_non_ltd = not pays_corporate_income_tax(await get_company_entity_type(company_id))
    conn = await get_conn()
    try:
        await _assert_salary_month_in_book_range(conn, company_id, month)
        # Check sheet status first
        cursor = await conn.execute(
            "SELECT * FROM salary_sheets WHERE company_id = ? AND month = ?",
            (company_id, month),
        )
        sheet_row = await cursor.fetchone()
        if not sheet_row:
            raise ValueError("Salary sheet does not exist")
        sheet_row = await _sync_sheet_lifecycle(conn, dict(sheet_row))
        if sheet_row["status"] != "draft":
            raise ValueError("Cannot update records of an accrued or paid salary sheet")
            
        sheet_id = sheet_row["id"]
        now = _now_iso()

        cursor_existing = await conn.execute(
            "SELECT id, employee_id, personal_social_security, personal_housing_fund, company_social_security, company_housing_fund, remark FROM salary_records WHERE sheet_id = ?",
            (sheet_id,),
        )
        existing_recs = {dict(row)["id"]: dict(row) for row in await cursor_existing.fetchall()}
        owner_emp_ids: set[str] = set()
        if is_non_ltd:
            cursor_owners = await conn.execute(
                "SELECT id FROM employees WHERE company_id = ? AND is_owner = 1",
                (company_id,),
            )
            owner_emp_ids = {str(r["id"]) for r in await cursor_owners.fetchall()}
        
        for r in records:
            # Recalculate net salary & total cost to be safe
            base = money(r.get("base_salary") or ZERO, allow_negative=False)
            bonus = money(r.get("bonus") or ZERO, allow_negative=False)
            allowance = money(r.get("allowance") or ZERO, allow_negative=False)
            deduction = money(r.get("deduction") or ZERO, allow_negative=False)

            existing = existing_recs.get(r.get("id")) or {}
            # 备注允许清空（空串 → NULL）；旧客户端不传 remark 时保留库里原值
            remark_raw = r.get("remark")
            if remark_raw is None:
                remark_value = existing.get("remark")
            else:
                remark_value = str(remark_raw).strip()[:200] or None

            p_ss_val = r.get("personal_social_security")
            p_si_val = r.get("personal_social_insurance")
            p_hf_val = r.get("personal_housing_fund")
            c_ss_val = r.get("company_social_security")
            c_si_val = r.get("company_social_insurance")
            c_hf_val = r.get("company_housing_fund")

            # 1. 个人社保与公积金
            has_p_split = p_si_val is not None or p_hf_val is not None
            if has_p_split:
                p_si = money(p_si_val or ZERO, allow_negative=False)
                p_hf = money(p_hf_val or ZERO, allow_negative=False)
                split_sum = money(p_si + p_hf)
                if p_ss_val is not None and money(p_ss_val) != split_sum:
                    p_ss_in = money(p_ss_val, allow_negative=False)
                    ex_ss = money(existing.get("personal_social_security") or ZERO)
                    ex_hf = money(existing.get("personal_housing_fund") or ZERO)
                    ex_si = money(ex_ss - ex_hf) if ex_ss >= ex_hf else ZERO
                    if p_si == ex_si and p_hf == ex_hf and p_ss_in != ex_ss:
                        p_ss = p_ss_in
                        if p_hf <= p_ss:
                            p_si = money(p_ss - p_hf)
                        else:
                            p_hf = p_ss
                            p_si = ZERO
                    else:
                        p_ss = split_sum
                else:
                    p_ss = split_sum
            else:
                p_ss = money(p_ss_val or ZERO, allow_negative=False)
                p_hf = None

            # 2. 单位社保与公积金
            has_c_split = c_si_val is not None or c_hf_val is not None
            if has_c_split:
                c_si = money(c_si_val or ZERO, allow_negative=False)
                c_hf = money(c_hf_val or ZERO, allow_negative=False)
                split_sum = money(c_si + c_hf)
                if c_ss_val is not None and money(c_ss_val) != split_sum:
                    c_ss_in = money(c_ss_val, allow_negative=False)
                    ex_ss = money(existing.get("company_social_security") or ZERO)
                    ex_hf = money(existing.get("company_housing_fund") or ZERO)
                    ex_si = money(ex_ss - ex_hf) if ex_ss >= ex_hf else ZERO
                    if c_si == ex_si and c_hf == ex_hf and c_ss_in != ex_ss:
                        c_ss = c_ss_in
                        if c_hf <= c_ss:
                            c_si = money(c_ss - c_hf)
                        else:
                            c_hf = c_ss
                            c_si = ZERO
                    else:
                        c_ss = split_sum
                else:
                    c_ss = split_sum
            else:
                c_ss = money(c_ss_val or ZERO, allow_negative=False)
                c_hf = None

            p_tax = money(r.get("personal_tax") or ZERO, allow_negative=False)
            emp_id = str(existing.get("employee_id") or r.get("employee_id") or "")
            if is_non_ltd and emp_id in owner_emp_ids and p_tax > ZERO:
                raise ValueError(
                    "个体工商户/个人独资企业业主不适用工资薪金综合所得代扣个税，请将业主个人所得税保持为 0（年度通过经营所得汇算缴纳）"
                )

            gross = base + bonus + allowance - deduction
            net = money(gross - p_ss - p_tax)
            cost = money(gross + c_ss)

            if p_hf is not None or c_hf is not None:
                await conn.execute(
                    "UPDATE salary_records SET base_salary=?, bonus=?, allowance=?, deduction=?, personal_social_security=?, personal_tax=?, company_social_security=?, net_salary=?, total_cost=?, personal_housing_fund=?, company_housing_fund=?, remark=?, updated_at=? "
                    "WHERE id = ? AND sheet_id = ?",
                    (base, bonus, allowance, deduction, p_ss, p_tax, c_ss, net, cost, p_hf, c_hf, remark_value, now, r["id"], sheet_id),
                )
            else:
                await conn.execute(
                    "UPDATE salary_records SET base_salary=?, bonus=?, allowance=?, deduction=?, personal_social_security=?, personal_tax=?, company_social_security=?, net_salary=?, total_cost=?, remark=?, updated_at=? "
                    "WHERE id = ? AND sheet_id = ?",
                    (base, bonus, allowance, deduction, p_ss, p_tax, c_ss, net, cost, remark_value, now, r["id"], sheet_id),
                )

        await conn.execute(
            "UPDATE salary_sheets SET updated_at = ?, personal_housing_fund_total = 0.0, company_housing_fund_total = 0.0 WHERE id = ?",
            (now, sheet_id),
        )
        await conn.commit()
        
        # Load updated sheet
        cursor_sheet = await conn.execute("SELECT * FROM salary_sheets WHERE id = ?", (sheet_id,))
        sheet = dict(await cursor_sheet.fetchone())
        cursor_recs = await conn.execute("SELECT * FROM salary_records WHERE sheet_id = ?", (sheet_id,))
        recs = await cursor_recs.fetchall()
        sheet["records"] = [_serialize_money_fields(dict(rec)) for rec in recs]
        return await _enrich_salary_sheet(conn, sheet)
    finally:
        await conn.close()

# --- Bookkeeping Integration ---

async def accrue_salary_sheet(company_id: str, user_id: str, month: str) -> Dict[str, Any]:
    """Create salary accrual double-entry voucher and update sheet status."""
    await _ensure_db_ready()
    conn = await get_conn()
    try:
        await _assert_salary_month_in_book_range(conn, company_id, month)
        # Check sheet
        cursor = await conn.execute(
            "SELECT * FROM salary_sheets WHERE company_id = ? AND month = ?",
            (company_id, month),
        )
        sheet_row = await cursor.fetchone()
        if not sheet_row:
            raise ValueError("Salary sheet does not exist")
        sheet = await _sync_sheet_lifecycle(conn, dict(sheet_row))
        if sheet["status"] != "draft":
            raise ValueError("Sheet is already accrued or paid")
            
        # Load records and link employee department
        cursor_recs = await conn.execute(
            "SELECT sr.*, emp.department FROM salary_records sr "
            "JOIN employees emp ON sr.employee_id = emp.id "
            "WHERE sr.sheet_id = ?",
            (sheet["id"],),
        )
        records = [dict(r) for r in await cursor_recs.fetchall()]
        if not records:
            raise ValueError("No records found in this salary sheet")
        # 逐员工拆回社保/公积金（计提贷方 221102/221105、借方 5602016/5602017 的唯一口径），
        # 合计回写 sheet 缓存列，保持缴纳路径（_housing_fund_totals 缓存命中）口径一致
        hf_parts, personal_hf_total, company_hf_total = await _per_employee_housing_fund_parts(conn, sheet, records)
        stored_hf = money(sheet.get("company_housing_fund_total") or ZERO)
        if company_hf_total > ZERO and stored_hf <= ZERO:
            await conn.execute(
                "UPDATE salary_sheets SET personal_housing_fund_total = ?, company_housing_fund_total = ? WHERE id = ?",
                (personal_hf_total, company_hf_total, sheet["id"]),
            )
        await conn.commit()
            
        from services.rd_allocation_service import get_salary_allocations
        rd_allocations = await get_salary_allocations(company_id, user_id, month)
        allocations_by_employee: dict[str, list[dict[str, Any]]] = defaultdict(list)
        for allocation in rd_allocations:
            allocations_by_employee[allocation["employeeId"]].append(allocation)
        record_employee_ids = {str(record["employee_id"]) for record in records}
        unknown_employee_ids = sorted(set(allocations_by_employee) - record_employee_ids)
        if unknown_employee_ids:
            raise ValueError("研发工资分配包含不属于本月工资表的员工")

        # Accumulate totals
        # 研发部门判定改读账套部门字典（默认含「研发部」），不再只看 config 的固定名单：
        # 否则「技术部」「研发中心」这类自定义部门永远进不了研发支出。
        department_is_rd = {
            str(item["name"]): bool(item.get("isRd"))
            for item in await load_departments(conn, company_id)
        }

        rd_debit_lines: list[dict[str, Any]] = []
        admin_salary = ZERO
        admin_social = ZERO
        admin_housing = ZERO
        net_salary_total = ZERO
        tax_total = ZERO
        company_ss_total = ZERO   # 单位社保（不含公积金）
        company_housing_total = ZERO  # 单位公积金
        personal_ss_total = ZERO  # 个人社保公积金合并（221104 口径）

        for r, (emp_personal_hf, emp_company_hf) in zip(records, hf_parts):
            gross = money(money(r["base_salary"]) + money(r["bonus"]) + money(r["allowance"]) - money(r["deduction"]))
            c_ss = money(r["company_social_security"])
            p_ss = money(r["personal_social_security"])
            p_tax = money(r["personal_tax"])
            net = money(r["net_salary"])
            # 单位社保公积金合并列拆回：c_ss_social 进 221102/5602016，公积金进 221105/5602017。
            # 个人代扣 p_ss 保持 221104 合并口径，个人公积金拆分值仅用于缴纳清账对照。
            c_ss_social = money(c_ss - emp_company_hf)

            # 纵深防御：实发必须等于应发 − 个人社保 − 个税，否则凭证必然不平
            if net != money(gross - p_ss - p_tax):
                raise ValueError(f"员工“{r['employee_name']}”实发工资与应发/代扣项不一致，请检查工资明细")

            employee_allocations = allocations_by_employee.get(str(r["employee_id"]), [])
            total_rate = sum((Decimal(str(item["allocationRate"])) for item in employee_allocations), Decimal("0"))
            is_rd_department = department_is_rd.get(str(r["department"] or "").strip(), False)
            if employee_allocations and total_rate > Decimal("1"):
                raise ValueError(f"员工“{r['employee_name']}”的项目工时比例合计不能超过 100%")
            if is_rd_department and not employee_allocations:
                raise ValueError(f"研发部门员工“{r['employee_name']}”必须登记研发项目工时（可在工资表中为其分配项目）")

            # 工资池、单位社保池、单位公积金池分别按工时比例分摊。分摊用最大余数法
            # （_split_pool）：Σ分摊 ≡ 池 恒成立，管理费用摊销 = 池 − RD 池 必为非负，
            # 不会出现逐项四舍五入溢出（如 5000×33.3333%×3=5000.01）把借方压成负数。
            # 三池之和 ≡ 原含公积金单池（同比例），研发行总额口径不变。
            # 费率合计不足 100% 时，残差部分归管理费用（与旧口径一致）。
            allocation_rates = [Decimal(str(item["allocationRate"])) for item in employee_allocations]
            salary_shares = _split_pool(money(gross * total_rate), allocation_rates)
            social_shares = _split_pool(money(c_ss_social * total_rate), allocation_rates)
            housing_shares = _split_pool(money(emp_company_hf * total_rate), allocation_rates)
            allocated_salary = money(sum(salary_shares, ZERO))
            allocated_social = money(sum(social_shares, ZERO))
            allocated_housing = money(sum(housing_shares, ZERO))
            for index, allocation in enumerate(employee_allocations):
                salary_amount = salary_shares[index]
                social_amount = social_shares[index]
                housing_amount = housing_shares[index]
                amount = money(salary_amount + social_amount + housing_amount)
                if amount <= ZERO:
                    continue
                rd_debit_lines.append({
                    "accountCode": ACCT_RD_PERSONNEL[0],
                    "accountName": ACCT_RD_PERSONNEL[1],
                    "amount": amount,
                    "rdDetail": {
                        "projectId": allocation["projectId"],
                        "expenseType": "personnel",
                        "originalAmount": money(gross + c_ss),
                        "allocationMethod": "timesheet",
                        "allocationBasis": allocation["allocationBasis"],
                        "notes": f"{month} {r['employee_name']}工资及单位社保公积金",
                    },
                })
            # 残差（比例合计不足 100% 的部分）自然归入管理费用明细，无需额外调平
            admin_salary = money(admin_salary + gross - allocated_salary)
            admin_social = money(admin_social + c_ss_social - allocated_social)
            admin_housing = money(admin_housing + emp_company_hf - allocated_housing)
            if admin_salary < ZERO or admin_social < ZERO or admin_housing < ZERO:
                raise ValueError(
                    f"员工“{r['employee_name']}”的研发分摊比例与金额产生负摊销，请检查工时分配"
                )

            net_salary_total = money(net_salary_total + net)
            tax_total = money(tax_total + p_tax)
            company_ss_total = money(company_ss_total + c_ss_social)
            company_housing_total = money(company_housing_total + emp_company_hf)
            personal_ss_total = money(personal_ss_total + p_ss)

        # Build balanced voucher lines
        debit_lines = list(rd_debit_lines)
        if admin_salary > ZERO:
            debit_lines.append(_line(ACCT_ADMIN_SALARY, admin_salary))
        if admin_social > ZERO:
            debit_lines.append(_line(ACCT_ADMIN_SOCIAL, admin_social))
        if admin_housing > ZERO:
            debit_lines.append(_line(ACCT_ADMIN_HOUSING, admin_housing))

        credit_lines = []
        if net_salary_total > ZERO:
            credit_lines.append(_line(ACCT_PAYROLL_SALARY, net_salary_total))
        if company_ss_total > ZERO:
            credit_lines.append(_line(ACCT_PAYROLL_COMPANY_SS, company_ss_total))
        if company_housing_total > ZERO:
            credit_lines.append(_line(ACCT_PAYROLL_HOUSING, company_housing_total))
        if personal_ss_total > ZERO:
            credit_lines.append(_line(ACCT_SS_WITHHELD, personal_ss_total))
        if tax_total > ZERO:
            credit_lines.append(_line(ACCT_IIT_PAYABLE, tax_total))

        total_voucher_sum = money(sum((money(line["amount"]) for line in debit_lines), ZERO))
        credit_sum = money(sum((money(line["amount"]) for line in credit_lines), ZERO))
        if total_voucher_sum != credit_sum:
            raise ValueError(
                f"工资计提凭证借贷不平衡：借 {money_text(total_voucher_sum)} / 贷 {money_text(credit_sum)}，"
                "请检查工资明细（实发工资 ≠ 应发 − 个人社保 − 个税）"
            )
        if not debit_lines or not credit_lines:
            raise ValueError("本月工资金额为 0，无需生成计提凭证")

        year, m = map(int, month.split("-"))
        last_day = calendar.monthrange(year, m)[1]
        occur_date = f"{month}-{last_day:02d}"

        voucher_payload = {
            "direction": "expense",
            "amount": total_voucher_sum,
            "title": f"{month}月计提员工工资及社保",
            "category": "人力成本",
            "accountCode": "5602",
            "accountName": "管理费用",
            "occurDate": occur_date,
            "sourceType": SOURCE_ACCRUAL,
            "dedupFingerprint": _fingerprint(
                "salary-accrual", sheet["id"], _generation(sheet, "accrual_generation")
            ),
            "payer": "company_account",
            "voucherLines": {
                "debit": debit_lines,
                "credit": credit_lines
            },
            "voucherStatus": "confirmed",
        }

        try:
            posted_entry = await save_entry(
                voucher_payload,
                user_id=user_id,
                company_id=company_id,
                confirm=True,
                trusted_voucher=True,
            )
        except Exception as exc:
            # 两段式写入的崩溃恢复：凭证已建但工资表状态未更新时，重试会撞来源唯一性
            # 校验（"该来源业务已入账"）。此时按指纹找回已建凭证继续走状态更新。
            from core.errors import AccountingError

            if not (isinstance(exc, AccountingError) and getattr(exc, "code", "") == "DUPLICATE_SOURCE"):
                raise
            recovered = await _find_entry_by_source(
                company_id,
                SOURCE_ACCRUAL,
                _fingerprint(
                    "salary-accrual", sheet["id"], _generation(sheet, "accrual_generation")
                ),
            )
            if not recovered:
                raise
            posted_entry = {"id": recovered["id"], "voucherStatus": recovered["status"]}
        
        # Update sheet status and link voucher
        if posted_entry["voucherStatus"] not in ACTIVE_VOUCHER_STATUSES:
            raise ValueError("工资计提凭证未进入已过账/待复核状态，请重试")
        now = _now_iso()
        next_status = "accrued" if posted_entry["voucherStatus"] == "posted" else "pending_review"
        await conn.execute(
            "UPDATE salary_sheets SET status = ?, accrual_voucher_id = ?, updated_at = ? WHERE id = ?",
            (next_status, posted_entry["id"], now, sheet["id"]),
        )
        await conn.commit()
        
        sheet["status"] = next_status
        sheet["accrual_voucher_id"] = posted_entry["id"]
        sheet["records"] = [_serialize_money_fields(r) for r in records]
        sheet.pop("voucherStatuses", None)
        return await _enrich_salary_sheet(conn, sheet)
    finally:
        await conn.close()


async def unaccrue_salary_sheet(
    company_id: str,
    user_id: str,
    month: str,
    *,
    reason: str = "工资数据核对有误，冲销重算",
    request_id: str = "",
    include_payments: bool = False,
) -> Dict[str, Any]:
    """撤销工资表确认 / 冲销计提凭证并退回草稿，以便修改后重新计提。

    合规约束：
    - 已过账凭证调用 reverse_journal 生成红字冲销凭证并留档，显式指定
      reversal_date=entry.occurred_on，确保已关账期间严格报错拦截（PERIOD_CLOSED），
      不会静默跨期到次月。
    - 未过账待复核（pending_review / draft）凭证调用 delete_draft 删除。
    - 默认存在已生效（posted / pending_review）的工资发放、社保、公积金或个税凭证时
      阻断撤回；当 include_payments=True 时，在单事务内先安全解绑对应银行流水对账，
      再按逆序原子红冲全部付款凭证与计提凭证。
    - 严格分三段开关 SQLite 连接（conn -> session_scope -> conn），避免双连接锁库。
    """
    await _ensure_db_ready()
    clean_reason = (reason or "").strip()

    # Phase 1: 校验状态、下游凭证，必要时幂等返回
    downstream_slots = (
        ("tax_paid_voucher_id", "tax", "个税缴纳"),
        ("hf_paid_voucher_id", "hf", "公积金缴纳"),
        ("ss_paid_voucher_id", "ss", "社保缴纳"),
        ("payment_voucher_id", "payment", "工资发放"),
    )
    conn = await get_conn()
    try:
        cursor = await conn.execute(
            "SELECT * FROM salary_sheets WHERE company_id = ? AND month = ?",
            (company_id, month),
        )
        sheet_row = await cursor.fetchone()
        if not sheet_row:
            raise ValueError("工资表不存在")
        sheet = await _sync_sheet_lifecycle(conn, dict(sheet_row))

        voucher_statuses = sheet.get("voucherStatuses") or {}
        active_downstream: list[tuple[str, str, str]] = [
            (kind, str(sheet[col]), label)
            for col, kind, label in downstream_slots
            if sheet.get(col) and voucher_statuses.get(str(sheet[col])) in ACTIVE_VOUCHER_STATUSES
        ]
        seen_vids = {vid for _, vid, _ in active_downstream}
        cursor_rec_vids = await conn.execute(
            "SELECT id, payment_voucher_id, payment_voucher_ids FROM salary_records WHERE sheet_id = ? ORDER BY id",
            (sheet["id"],),
        )
        for idx, rec_row in enumerate(await cursor_rec_vids.fetchall()):
            for sub_idx, rec_vid in enumerate(_record_payment_vids(dict(rec_row))):
                if rec_vid and rec_vid not in seen_vids and voucher_statuses.get(rec_vid) in ACTIVE_VOUCHER_STATUSES:
                    seen_vids.add(rec_vid)
                    active_downstream.append((f"payment-rec-{idx}-{sub_idx}", rec_vid, "工资发放"))
        if active_downstream and not include_payments:
            labels = "、".join(
                dict.fromkeys(label for _, _, label in reversed(active_downstream))
            )
            raise ValueError(
                f"本月已存在有效的「{labels}」凭证，"
                "请先冲销对应付款凭证或勾选连带冲销后再撤销工资表确认"
            )

        accrual_id = str(sheet.get("accrual_voucher_id") or "")
        if sheet["status"] == "draft" and not accrual_id and not active_downstream:
            cursor_recs = await conn.execute(
                "SELECT * FROM salary_records WHERE sheet_id = ?", (sheet["id"],)
            )
            recs = await cursor_recs.fetchall()
            sheet["records"] = [_serialize_money_fields(dict(rec)) for rec in recs]
            sheet.pop("voucherStatuses", None)
            enriched = await _enrich_salary_sheet(conn, sheet)
            enriched["reversalVoucherId"] = None
            enriched["reversedVoucherIds"] = []
            enriched["unmatchedStatementCount"] = 0
            enriched["alreadyDraft"] = True
            return enriched

        if not accrual_id and not active_downstream:
            raise ValueError("未找到该月工资计提凭证，无法撤销确认")
        if not clean_reason:
            raise ValueError("请填写撤销原因")

        targets: list[tuple[str, str]] = [
            (kind, vid) for kind, vid, _ in active_downstream
        ]
        if accrual_id:
            targets.append(("accrual", accrual_id))
    finally:
        await conn.close()

    # Phase 2: 在单个 SQLAlchemy 事务中原子解绑银行对账并逆序冲销/删除凭证
    payment_ids = [vid for kind, vid in targets if kind != "accrual"]
    if payment_ids:
        from services.bank_service import _ensure_schema as _ensure_bank_schema

        await _ensure_bank_schema()

    from sqlalchemy import bindparam, text
    from db.session import session_scope
    from services.accounting_core_service import delete_draft, get_journal, reverse_journal
    from services.bank_settlement_service import confirm_statement_match

    req_id = request_id or f"salary-unaccrue-{_uid()}"
    accrual_reversal_id: Optional[str] = None
    reversed_voucher_ids: list[str] = []
    matched_statement_ids: list[str] = []

    async with session_scope() as session:
        if payment_ids:
            target_id_set = {vid for _, vid in targets}
            m_rows = (
                await session.execute(
                    text(
                        "SELECT DISTINCT statement_id FROM bank_statement_matches "
                        "WHERE company_id = :cid AND entry_id IN :eids"
                    ).bindparams(bindparam("eids", expanding=True)),
                    {"cid": company_id, "eids": payment_ids},
                )
            ).fetchall()
            s_rows = (
                await session.execute(
                    text(
                        "SELECT DISTINCT id FROM bank_statements "
                        "WHERE company_id = :cid AND matched_entry_id IN :eids"
                    ).bindparams(bindparam("eids", expanding=True)),
                    {"cid": company_id, "eids": payment_ids},
                )
            ).fetchall()
            matched_statement_ids = list(
                dict.fromkeys(
                    [str(r[0]) for r in m_rows if r[0]]
                    + [str(r[0]) for r in s_rows if r[0]]
                )
            )
            for sid in matched_statement_ids:
                other_rows = (
                    await session.execute(
                        text(
                            "SELECT entry_id FROM bank_statement_matches "
                            "WHERE company_id = :cid AND statement_id = :sid"
                        ),
                        {"cid": company_id, "sid": sid},
                    )
                ).fetchall()
                stmt_row = (
                    await session.execute(
                        text(
                            "SELECT matched_entry_id FROM bank_statements "
                            "WHERE company_id = :cid AND id = :sid"
                        ),
                        {"cid": company_id, "sid": sid},
                    )
                ).first()
                associated_ids = {str(r[0]) for r in other_rows if r[0]}
                if stmt_row and stmt_row[0]:
                    associated_ids.add(str(stmt_row[0]))
                foreign_ids = associated_ids - target_id_set - {f"bank-settlement-{sid}"}
                if foreign_ids:
                    raise ValueError(
                        "该月付款凭证与其他账目合并关联在同一笔银行流水上，"
                        "请先到银行对账页解除关联后再撤销"
                    )
                await confirm_statement_match(
                    session,
                    company_id=company_id,
                    user_id=user_id,
                    statement_id=sid,
                    entry_ids=[],
                    request_id=f"{req_id}-unmatch-{sid}",
                )

        for kind, vid in targets:
            entry = await get_journal(session, vid, company_id=company_id, lock=True)
            if entry.entry_type == "reversal":
                raise ValueError("不允许对冲销凭证再次冲销")
            if entry.status == "posted":
                reversal = await reverse_journal(
                    session,
                    vid,
                    company_id=company_id,
                    user_id=user_id,
                    request_id=f"{req_id}-{kind}",
                    reason=clean_reason,
                    reversal_date=entry.occurred_on,
                )
                reversed_voucher_ids.append(reversal.id)
                if kind == "accrual":
                    accrual_reversal_id = reversal.id
            elif entry.status in {"draft", "pending_review"}:
                await delete_draft(
                    session,
                    vid,
                    company_id=company_id,
                    user_id=user_id,
                    request_id=f"{req_id}-{kind}",
                )
            elif entry.status == "reversed":
                continue

    # Phase 3: 重同步工资表生命周期（清空凭证引用、推进 generation、退回草稿）
    conn = await get_conn()
    try:
        cursor = await conn.execute(
            "SELECT * FROM salary_sheets WHERE company_id = ? AND month = ?",
            (company_id, month),
        )
        sheet_row = await cursor.fetchone()
        if not sheet_row:
            raise ValueError("工资表不存在")
        sheet = await _sync_sheet_lifecycle(conn, dict(sheet_row))
        cursor_recs = await conn.execute(
            "SELECT * FROM salary_records WHERE sheet_id = ?", (sheet["id"],)
        )
        recs = await cursor_recs.fetchall()
        sheet["records"] = [_serialize_money_fields(dict(rec)) for rec in recs]
        sheet.pop("voucherStatuses", None)
        enriched = await _enrich_salary_sheet(conn, sheet)
        enriched["reversalVoucherId"] = accrual_reversal_id
        enriched["reversedVoucherIds"] = reversed_voucher_ids
        enriched["unmatchedStatementCount"] = len(matched_statement_ids)
        enriched["alreadyDraft"] = False
        return enriched
    finally:
        await conn.close()


async def pay_salary_sheet(company_id: str, user_id: str, month: str, *, pay_date: Optional[str] = None) -> Dict[str, Any]:
    """Create salary payment double-entry voucher and update sheet status.

    pay_date：实际发薪日（YYYY-MM-DD）。真实发薪通常在工资所属期的次月，
    默认取操作当天，避免凭证日期落在工资月末导致银行流水对不上账。
    """
    await _ensure_db_ready()
    pay_occur_date = (pay_date or "").strip() or datetime.now(timezone.utc).date().isoformat()
    try:
        datetime.strptime(pay_occur_date, "%Y-%m-%d")
    except ValueError as exc:
        raise ValueError("pay_date 格式应为 YYYY-MM-DD") from exc
    conn = await get_conn()
    try:
        await _assert_salary_month_in_book_range(conn, company_id, month)
        # Check sheet
        cursor = await conn.execute(
            "SELECT * FROM salary_sheets WHERE company_id = ? AND month = ?",
            (company_id, month),
        )
        sheet_row = await cursor.fetchone()
        if not sheet_row:
            raise ValueError("Salary sheet does not exist")
        sheet = await _sync_sheet_lifecycle(conn, dict(sheet_row))
        if sheet["status"] != "accrued":
            raise ValueError("Sheet must be accrued before it can be paid")
        voucher_statuses = sheet.get("voucherStatuses") or {}

        # Load records
        cursor_recs = await conn.execute(
            "SELECT * FROM salary_records WHERE sheet_id = ?",
            (sheet["id"],),
        )
        records = [dict(r) for r in await cursor_recs.fetchall()]
        pos_recs = [r for r in records if money(r["net_salary"]) > ZERO]
        all_pos_vids = [vid for r in pos_recs for vid in _record_payment_vids(r)]
        debit_totals = await _entry_payroll_debit_totals(company_id, all_pos_vids)
        rec_states: dict[str, tuple[list[str], Decimal, Decimal, bool]] = {}
        paid_recs: list[Dict[str, Any]] = []
        unpaid_recs: list[Dict[str, Any]] = []
        for r in pos_recs:
            st = _compute_record_payment_state(r, voucher_statuses, debit_totals)
            rec_states[str(r["id"])] = st
            if st[0] and st[1] > ZERO:
                paid_recs.append(r)
            if st[2] > ZERO:
                unpaid_recs.append(r)

        if sheet.get("payment_voucher_id") or (paid_recs and not unpaid_recs):
            raise ValueError("本月工资已发放或发放凭证待复核，请勿重复操作")

        net_salary_total = money(sum((money(r["net_salary"]) for r in records), ZERO))
        if net_salary_total <= ZERO:
            raise ValueError("Net salary payable must be greater than 0")

        is_remaining = bool(paid_recs)
        pay_amount = (
            money(sum((rec_states[str(r["id"])][2] for r in unpaid_recs), ZERO))
            if is_remaining
            else net_salary_total
        )
        if pay_amount <= ZERO:
            raise ValueError("Net salary payable must be greater than 0")

        # Post payment voucher to ledger
        occur_date = pay_occur_date
        fp = _fingerprint(
            "salary-pay-rem" if is_remaining else "salary-pay",
            sheet["id"],
            _generation(sheet, "payment_generation"),
        )
        title = (
            f"银行代发{month}月剩余员工工资"
            if is_remaining
            else f"银行代发{month}月员工工资"
        )
        voucher_payload = {
            "direction": "expense",
            "amount": pay_amount,
            "title": title,
            "category": "人力成本",
            "accountCode": ACCT_PAYROLL_SALARY[0],
            "accountName": ACCT_PAYROLL_SALARY[1],
            "occurDate": occur_date,
            "sourceType": SOURCE_PAY,
            "dedupFingerprint": fp,
            "payer": "company_account",
            # 发放只结清应付职工薪酬-工资。个人社保公积金（221104）与个税（2221012）
            # 已在计提时单独挂账，分别由缴社保公积金、缴个税凭证清偿。
            "voucherLines": {
                "debit": [_line(ACCT_PAYROLL_SALARY, pay_amount)],
                "credit": [_line(ACCT_BANK, pay_amount)],
            },
            "voucherStatus": "confirmed",
        }

        try:
            posted_entry = await save_entry(
                voucher_payload,
                user_id=user_id,
                company_id=company_id,
                confirm=True,
                trusted_voucher=True,
            )
        except Exception as exc:
            from core.errors import AccountingError

            if not (isinstance(exc, AccountingError) and getattr(exc, "code", "") == "DUPLICATE_SOURCE"):
                raise
            recovered = await _find_entry_by_source(company_id, SOURCE_PAY, fp)
            if not recovered:
                raise
            posted_entry = {"id": recovered["id"], "voucherStatus": recovered["status"]}

        if posted_entry["voucherStatus"] not in ACTIVE_VOUCHER_STATUSES:
            raise ValueError("工资发放凭证未进入已过账/待复核状态，请重试")
        now = _now_iso()
        if is_remaining:
            for r in unpaid_recs:
                existing_vids = rec_states[str(r["id"])][0]
                next_single, next_multi = _format_record_payment_vids([*existing_vids, posted_entry["id"]])
                await conn.execute(
                    "UPDATE salary_records SET payment_voucher_id = ?, payment_voucher_ids = ?, updated_at = ? WHERE id = ?",
                    (next_single, next_multi, now, r["id"]),
                )
                r["payment_voucher_id"] = next_single
                r["payment_voucher_ids"] = next_multi
            await conn.commit()
            sheet["records"] = [_serialize_money_fields(r) for r in records]
            sheet = await _sync_sheet_lifecycle(conn, sheet)
            return await _enrich_salary_sheet(conn, sheet)

        next_status = "paid" if posted_entry["voucherStatus"] == "posted" else "accrued"
        await conn.execute(
            "UPDATE salary_sheets SET status = ?, payment_voucher_id = ?, updated_at = ? WHERE id = ?",
            (next_status, posted_entry["id"], now, sheet["id"]),
        )
        await conn.commit()

        sheet["status"] = next_status
        sheet["payment_voucher_id"] = posted_entry["id"]
        sheet["records"] = [_serialize_money_fields(r) for r in records]
        sheet.pop("voucherStatuses", None)
        return await _enrich_salary_sheet(conn, sheet)
    finally:
        await conn.close()


async def pay_salary_record(
    company_id: str,
    user_id: str,
    month: str,
    record_id: str,
    *,
    pay_date: Optional[str] = None,
) -> Dict[str, Any]:
    """按单个员工工资记录生成发放凭证，支持分笔转账逐人核销同一张工资表。"""
    await _ensure_db_ready()
    pay_occur_date = (pay_date or "").strip() or datetime.now(timezone.utc).date().isoformat()
    try:
        datetime.strptime(pay_occur_date, "%Y-%m-%d")
    except ValueError as exc:
        raise ValueError("pay_date 格式应为 YYYY-MM-DD") from exc

    conn = await get_conn()
    try:
        await _assert_salary_month_in_book_range(conn, company_id, month)
        cursor = await conn.execute(
            "SELECT * FROM salary_sheets WHERE company_id = ? AND month = ?",
            (company_id, month),
        )
        sheet_row = await cursor.fetchone()
        if not sheet_row:
            raise ValueError("工资表不存在")
        sheet = await _sync_sheet_lifecycle(conn, dict(sheet_row))
        if sheet["status"] != "accrued":
            raise ValueError("工资表必须处于已计提未全部发放状态")
        if sheet.get("payment_voucher_id"):
            raise ValueError("本月工资已整表发放或发放凭证待复核，请勿重复操作")

        rec_row = await (
            await conn.execute(
                "SELECT * FROM salary_records WHERE id = ? AND sheet_id = ?",
                (record_id, sheet["id"]),
            )
        ).fetchone()
        if not rec_row:
            raise ValueError("工资记录不存在")
        rec = dict(rec_row)
        voucher_statuses = sheet.get("voucherStatuses") or {}
        existing_vid = str(rec.get("payment_voucher_id") or "")
        if existing_vid and voucher_statuses.get(existing_vid) in ACTIVE_VOUCHER_STATUSES:
            raise ValueError(f"员工「{rec['employee_name']}」本月工资已发放或待复核，请勿重复操作")

        rec_net = money(rec["net_salary"])
        if rec_net <= ZERO:
            raise ValueError("该员工实发工资金额不大于 0，无需发放")

        fp = _fingerprint(
            "salary-pay-rec",
            f"{sheet['id']}-{rec['id']}",
            int(rec.get("payment_generation") or 0),
        )
        voucher_payload = {
            "direction": "expense",
            "amount": rec_net,
            "title": f"发放{month}月工资（{rec['employee_name']}）",
            "category": "人力成本",
            "accountCode": ACCT_PAYROLL_SALARY[0],
            "accountName": ACCT_PAYROLL_SALARY[1],
            "occurDate": pay_occur_date,
            "sourceType": SOURCE_PAY,
            "dedupFingerprint": fp,
            "payer": "company_account",
            "voucherLines": {
                "debit": [_line(ACCT_PAYROLL_SALARY, rec_net)],
                "credit": [_line(ACCT_BANK, rec_net)],
            },
            "voucherStatus": "confirmed",
        }

        try:
            posted_entry = await save_entry(
                voucher_payload,
                user_id=user_id,
                company_id=company_id,
                confirm=True,
                trusted_voucher=True,
            )
        except Exception as exc:
            from core.errors import AccountingError

            if not (isinstance(exc, AccountingError) and getattr(exc, "code", "") == "DUPLICATE_SOURCE"):
                raise
            recovered = await _find_entry_by_source(company_id, SOURCE_PAY, fp)
            if not recovered:
                raise
            posted_entry = {"id": recovered["id"], "voucherStatus": recovered["status"]}

        if posted_entry["voucherStatus"] not in ACTIVE_VOUCHER_STATUSES:
            raise ValueError("工资发放凭证未进入已过账/待复核状态，请重试")

        now = _now_iso()
        await conn.execute(
            "UPDATE salary_records SET payment_voucher_id = ?, updated_at = ? WHERE id = ?",
            (posted_entry["id"], now, rec["id"]),
        )
        await conn.commit()

        reloaded_row = await (
            await conn.execute("SELECT * FROM salary_sheets WHERE id = ?", (sheet["id"],))
        ).fetchone()
        loaded = await _load_existing_sheet_dict(conn, reloaded_row)
        loaded = await _sync_sheet_lifecycle(conn, loaded)
        enriched = await _enrich_salary_sheet(conn, loaded)
        enriched["paymentVoucherId"] = posted_entry["id"]
        enriched["recordId"] = str(rec["id"])
        enriched["employeeName"] = str(rec["employee_name"])
        return enriched
    finally:
        await conn.close()


async def pay_salary_record_statements(
    company_id: str,
    user_id: str,
    month: str,
    record_id: str,
    statements: list[Dict[str, Any]],
) -> Dict[str, Any]:
    """按单个员工多笔银行付款流水（如工资 + 提成分两笔转账）逐笔生成发放凭证并合并核销该员工记录。"""
    await _ensure_db_ready()
    if not statements:
        raise ValueError("至少需要一笔银行流水")

    conn = await get_conn()
    try:
        await _assert_salary_month_in_book_range(conn, company_id, month)
        sheet_row = await (
            await conn.execute(
                "SELECT * FROM salary_sheets WHERE company_id = ? AND month = ?",
                (company_id, month),
            )
        ).fetchone()
        if not sheet_row:
            raise ValueError("工资表不存在")
        sheet = await _sync_sheet_lifecycle(conn, dict(sheet_row))
        if sheet["status"] != "accrued":
            raise ValueError("工资表必须处于已计提未全部发放状态")
        if sheet.get("payment_voucher_id"):
            raise ValueError("本月工资已整表发放或发放凭证待复核，请勿重复操作")

        rec_row = await (
            await conn.execute(
                "SELECT * FROM salary_records WHERE id = ? AND sheet_id = ?",
                (record_id, sheet["id"]),
            )
        ).fetchone()
        if not rec_row:
            raise ValueError("工资记录不存在")
        rec = dict(rec_row)
        voucher_statuses = sheet.get("voucherStatuses") or {}
        existing_vids = _record_payment_vids(rec)
        debit_totals = await _entry_payroll_debit_totals(company_id, existing_vids)
        active_vids, _, remaining_net, is_full = _compute_record_payment_state(
            rec, voucher_statuses, debit_totals
        )
        if is_full or remaining_net <= ZERO:
            raise ValueError(f"员工「{rec['employee_name']}」本月工资已发放或实发不大于 0，请勿重复操作")

        total_abs = money(sum((abs(money(s["amount"])) for s in statements), ZERO))
        if total_abs != remaining_net:
            raise ValueError(
                f"合并流水金额 {money_text(total_abs)} 与员工「{rec['employee_name']}」"
                f"待发金额 {money_text(remaining_net)} 不一致"
            )

        gen = int(rec.get("payment_generation") or 0)
        total_cnt = len(statements)
        created_pairs: list[tuple[str, str]] = []
        for idx, stmt in enumerate(statements, 1):
            stmt_id = str(stmt["id"])
            stmt_amt = money(abs(money(stmt["amount"])))
            stmt_date = str(stmt["transaction_date"])[:10]
            datetime.strptime(stmt_date, "%Y-%m-%d")
            fp = _fingerprint("salary-pay-rec", f"{sheet['id']}-{rec['id']}-s-{stmt_id}", gen)
            title = (
                f"发放{month}月工资（{rec['employee_name']}·{idx}/{total_cnt}）"
                if total_cnt > 1
                else f"发放{month}月工资（{rec['employee_name']}）"
            )
            ba_id = str(stmt.get("bank_account_id") or "").strip()
            voucher_payload = {
                "direction": "expense",
                "amount": stmt_amt,
                "title": title,
                "category": "人力成本",
                "accountCode": ACCT_PAYROLL_SALARY[0],
                "accountName": ACCT_PAYROLL_SALARY[1],
                "occurDate": stmt_date,
                "sourceType": SOURCE_PAY,
                "dedupFingerprint": fp,
                "payer": "company_account",
                **({"bankAccountId": ba_id} if ba_id else {}),
                "voucherLines": {
                    "debit": [_line(ACCT_PAYROLL_SALARY, stmt_amt)],
                    "credit": [_line(ACCT_BANK, stmt_amt)],
                },
                "voucherStatus": "confirmed",
            }
            try:
                posted_entry = await save_entry(
                    voucher_payload,
                    user_id=user_id,
                    company_id=company_id,
                    confirm=True,
                    trusted_voucher=True,
                )
            except Exception as exc:
                from core.errors import AccountingError

                if not (isinstance(exc, AccountingError) and getattr(exc, "code", "") == "DUPLICATE_SOURCE"):
                    raise
                recovered = await _find_entry_by_source(company_id, SOURCE_PAY, fp)
                if not recovered:
                    raise
                posted_entry = {"id": recovered["id"], "voucherStatus": recovered["status"]}

            if posted_entry["voucherStatus"] not in ACTIVE_VOUCHER_STATUSES:
                raise ValueError("工资发放凭证未进入已过账/待复核状态，请重试")
            created_pairs.append((stmt_id, str(posted_entry["id"])))

        all_vids = [*active_vids, *(vid for _, vid in created_pairs)]
        next_single, next_multi = _format_record_payment_vids(all_vids)
        now = _now_iso()
        await conn.execute(
            "UPDATE salary_records SET payment_voucher_id = ?, payment_voucher_ids = ?, updated_at = ? WHERE id = ?",
            (next_single, next_multi, now, rec["id"]),
        )
        await conn.commit()

        reloaded_row = await (
            await conn.execute("SELECT * FROM salary_sheets WHERE id = ?", (sheet["id"],))
        ).fetchone()
        loaded = await _load_existing_sheet_dict(conn, reloaded_row)
        loaded = await _sync_sheet_lifecycle(conn, loaded)
        enriched = await _enrich_salary_sheet(conn, loaded)
        enriched["paymentVoucherId"] = next_single
        enriched["paymentVoucherIds"] = list(dict.fromkeys(all_vids))
        enriched["statementVoucherPairs"] = created_pairs
        enriched["recordId"] = str(rec["id"])
        enriched["employeeName"] = str(rec["employee_name"])
        return enriched
    finally:
        await conn.close()

SALARY_PAYMENT_KEYWORDS = ("工资", "薪资", "薪酬", "薪金", "代发", "奖金")
SALARY_COMPENSATION_KEYWORDS = ("提成", "绩效", "业绩奖", "全勤奖", "补贴", "津贴", "补助", "加班费")
_ALL_SALARY_DESC_KEYWORDS = SALARY_PAYMENT_KEYWORDS + SALARY_COMPENSATION_KEYWORDS
_NON_SALARY_MEMO_RE = re.compile(
    r"报销|垫付|借款|还款|押金|保证金|退款|分红|股利|退回|货款|采购"
)


def _strip_counterparty_from_description(description: str) -> str:
    text_val = re.sub(r"[(（]对方\s*[:：].*?[)）]\s*$", "", str(description or ""), flags=re.I)
    return re.sub(r"对方户名\s*[:：]\s*[^\s|｜,，;；)）]+", "", text_val)


def _description_matches_employee(description: str, employee_name: str) -> bool:
    """判断银行流水对手方或摘要是否明确指向指定员工。"""
    clean_name = re.sub(r"\s+", "", str(employee_name or ""))
    if not clean_name:
        return False
    from services.bank_service import extract_statement_counterparty

    counterparty = re.sub(r"\s+", "", extract_statement_counterparty(str(description or "")))
    if counterparty and counterparty == clean_name:
        return True
    if len(clean_name) >= 2:
        clean_desc = re.sub(r"\s+", "", str(description or ""))
        if clean_name in clean_desc:
            return True
    return False


def _salary_payment_window(month: str) -> tuple[str, str]:
    """工资可当月发，也可次月发；窗口只到次月末。

    这样 7 月工资的流水不会一路匹配到 9 月，避免把 8 月工资的付款
    错认成 7 月工资；9 月流水应由 8 月工资表的窗口承接。
    """
    year, value = map(int, month.split("-"))
    start = f"{year:04d}-{value:02d}-01"
    next_year, next_month = (year + 1, 1) if value == 12 else (year, value + 1)
    last_day = calendar.monthrange(next_year, next_month)[1]
    return start, f"{next_year:04d}-{next_month:02d}-{last_day:02d}"


async def list_salary_payment_suggestions(company_id: str) -> Dict[str, Any]:
    """把已计提未发放的工资表与银行付款流水做候选匹配（支持整表与按员工分笔匹配）。

    只给建议，不自动入账。
    - 整表未曾分笔发放时优先按全表实发总额匹配；
    - 无整表匹配或已存在分笔发放时，按未发员工实发金额 + 姓名/工资关键词逐人匹配。
    """
    await _ensure_db_ready()
    from services.bank_service import _ensure_schema as _ensure_bank_schema

    await _ensure_bank_schema()

    conn = await get_conn()
    try:
        sheets = [
            dict(row)
            for row in await (
                await conn.execute(
                    "SELECT ss.id, ss.month "
                    "FROM salary_sheets ss "
                    "JOIN journal_entries acc ON acc.id = ss.accrual_voucher_id "
                    "  AND acc.company_id = ss.company_id AND acc.status = 'posted' "
                    "WHERE ss.company_id = ? "
                    "AND (ss.payment_voucher_id IS NULL OR ss.payment_voucher_id = '') "
                    "ORDER BY ss.month ASC",
                    (company_id,),
                )
            ).fetchall()
        ]
        suggestions: list[Dict[str, Any]] = []
        used_statement_ids: set[str] = set()
        for sheet in sheets:
            month = str(sheet["month"])
            all_recs = [
                dict(row)
                for row in await (
                    await conn.execute(
                        "SELECT id, employee_id, employee_name, net_salary, payment_voucher_id, payment_voucher_ids "
                        "FROM salary_records WHERE sheet_id = ? "
                        "ORDER BY net_salary DESC, id ASC",
                        (sheet["id"],),
                    )
                ).fetchall()
            ]
            pos_recs = [r for r in all_recs if money(r["net_salary"]) > ZERO]
            if not pos_recs:
                continue
            all_rec_vids = [vid for r in pos_recs for vid in _record_payment_vids(r)]
            rec_statuses = await _entry_statuses(company_id, all_rec_vids)
            active_rec_vids = [v for v in all_rec_vids if rec_statuses.get(v) in ACTIVE_VOUCHER_STATUSES]
            debit_totals = await _entry_payroll_debit_totals(company_id, active_rec_vids)
            paid_recs: list[Dict[str, Any]] = []
            unpaid_recs: list[tuple[Dict[str, Any], Decimal, Decimal]] = []
            for r in pos_recs:
                r_active, r_paid, r_remaining, _ = _compute_record_payment_state(
                    r, rec_statuses, debit_totals
                )
                if r_active and r_paid > ZERO:
                    paid_recs.append(r)
                if r_remaining > ZERO:
                    unpaid_recs.append((r, r_paid, r_remaining))
            if not unpaid_recs:
                continue

            net_salary = money(sum((money(r["net_salary"]) for r in pos_recs), ZERO))
            start, end = _salary_payment_window(month)
            # 窗口边界是纯日期，流水文本可能带时分秒：直接文本比较时
            # '2026-06-30 14:22:01' <= '2026-06-30' 为假，月末当天付款的工资流水
            # 会被整条排除，所以两边都截到日期再比。
            statements = [
                dict(row)
                for row in await (
                    await conn.execute(
                        "SELECT id, transaction_date, description, amount "
                        "FROM bank_statements WHERE company_id = ? "
                        "AND (matched_entry_id IS NULL OR matched_entry_id = '') "
                        "AND amount < 0 AND substr(transaction_date, 1, 10) >= ? AND substr(transaction_date, 1, 10) <= ? "
                        "AND id NOT IN ("
                        "  SELECT statement_id FROM bank_statement_matches WHERE company_id = ?"
                        ") ORDER BY transaction_date ASC",
                        (company_id, start, end, company_id),
                    )
                ).fetchall()
                if str(row["id"]) not in used_statement_ids
            ]

            if not paid_recs:
                exact = [
                    row for row in statements
                    if money(abs(money(row["amount"]))) == net_salary
                ]
                if exact:
                    keyword_matches = [
                        row for row in exact
                        if any(keyword in str(row["description"] or "") for keyword in SALARY_PAYMENT_KEYWORDS)
                    ]
                    pool = keyword_matches or exact
                    candidate = sorted(
                        pool,
                        key=lambda row: (
                            0 if str(row["transaction_date"])[:7] == _next_month(month) else 1,
                            str(row["transaction_date"]),
                        ),
                    )[0]
                    has_keyword = candidate in keyword_matches
                    unique = len(exact) == 1
                    confidence = "high" if has_keyword and unique else "medium"
                    transaction_month = str(candidate["transaction_date"])[:7]
                    reasons = ["金额精确匹配"]
                    if transaction_month != month:
                        reasons.append(f"流水在 {transaction_month}，按 {month} 工资核销")
                    if has_keyword:
                        reasons.append("摘要含工资关键词")
                    else:
                        reasons.append("摘要未识别到工资关键词")
                    if unique:
                        reasons.append("窗口内同金额流水唯一")
                    else:
                        reasons.append(f"窗口内有 {len(exact)} 笔同金额流水，需人工确认")
                    used_statement_ids.add(str(candidate["id"]))
                    suggestions.append(
                        {
                            "sheetId": str(sheet["id"]),
                            "recordId": None,
                            "employeeId": None,
                            "employeeName": None,
                            "scope": "sheet",
                            "month": month,
                            "netSalary": money_text(net_salary),
                            "payDate": str(candidate["transaction_date"])[:10],
                            "confidence": confidence,
                            "reason": "；".join(reasons),
                            "statement": {
                                "id": str(candidate["id"]),
                                "date": str(candidate["transaction_date"])[:10],
                                "description": str(candidate["description"] or ""),
                                "amount": money_text(money(candidate["amount"])),
                            },
                        }
                    )
                    continue

            # 第一轮：按员工单笔发薪匹配（金额与待发实发额精确一致，且对方命中员工姓名或单名未发员工含工资关键词）
            unmatched_after_single: list[tuple[Dict[str, Any], Decimal, Decimal]] = []
            for rec, rec_paid, remaining_net in unpaid_recs:
                emp_name = str(rec.get("employee_name") or "").strip()
                amount_matches = [
                    row for row in statements
                    if str(row["id"]) not in used_statement_ids
                    and money(abs(money(row["amount"]))) == remaining_net
                ]
                eligible_rows: list[tuple[Dict[str, Any], bool, bool]] = []
                for row in amount_matches:
                    desc = str(row["description"] or "")
                    name_hit = _description_matches_employee(desc, emp_name)
                    kw_hit = any(keyword in desc for keyword in _ALL_SALARY_DESC_KEYWORDS)
                    memo_text = _strip_counterparty_from_description(desc)
                    if _NON_SALARY_MEMO_RE.search(memo_text) and not kw_hit:
                        continue
                    if name_hit or (
                        any(keyword in desc for keyword in SALARY_PAYMENT_KEYWORDS)
                        and len(unpaid_recs) == 1
                    ):
                        eligible_rows.append((row, name_hit, kw_hit))
                if not eligible_rows:
                    unmatched_after_single.append((rec, rec_paid, remaining_net))
                    continue

                candidate, best_name_hit, best_kw_hit = sorted(
                    eligible_rows,
                    key=lambda item: (
                        0 if item[1] else 1,
                        0 if item[2] else 1,
                        0 if str(item[0]["transaction_date"])[:7] == _next_month(month) else 1,
                        str(item[0]["transaction_date"]),
                    ),
                )[0]
                unique = len(eligible_rows) == 1
                confidence = "high" if best_name_hit and best_kw_hit and unique else "medium"
                transaction_month = str(candidate["transaction_date"])[:7]
                reasons = [f"金额与员工「{emp_name}」{'剩余未发' if rec_paid > ZERO else '实发'}精确匹配"]
                if transaction_month != month:
                    reasons.append(f"流水在 {transaction_month}，按 {month} 工资核销")
                if best_kw_hit:
                    reasons.append("摘要含工资/薪酬关键词")
                else:
                    reasons.append("摘要未识别到工资关键词")
                if not unique:
                    reasons.append(f"窗口内有 {len(eligible_rows)} 笔候选流水，需人工确认")
                used_statement_ids.add(str(candidate["id"]))
                suggestions.append(
                    {
                        "sheetId": str(sheet["id"]),
                        "recordId": str(rec["id"]),
                        "employeeId": str(rec.get("employee_id") or ""),
                        "employeeName": emp_name,
                        "scope": "employee",
                        "month": month,
                        "netSalary": money_text(remaining_net),
                        "payDate": str(candidate["transaction_date"])[:10],
                        "confidence": confidence,
                        "reason": "；".join(reasons),
                        "statement": {
                            "id": str(candidate["id"]),
                            "date": str(candidate["transaction_date"])[:10],
                            "description": str(candidate["description"] or ""),
                            "amount": money_text(money(candidate["amount"])),
                        },
                    }
                )

            # 第二轮：同员工多笔转账组合匹配（如底薪工资 + 提成拆两笔打款，合计精确等于待发实发额）
            for rec, _, remaining_net in unmatched_after_single:
                emp_name = str(rec.get("employee_name") or "").strip()
                if not emp_name:
                    continue
                emp_pool: list[Dict[str, Any]] = []
                for row in statements:
                    if str(row["id"]) in used_statement_ids:
                        continue
                    amt_abs = money(abs(money(row["amount"])))
                    if not (ZERO < amt_abs < remaining_net):
                        continue
                    desc = str(row["description"] or "")
                    if not _description_matches_employee(desc, emp_name):
                        continue
                    kw_hit = any(keyword in desc for keyword in _ALL_SALARY_DESC_KEYWORDS)
                    memo_text = _strip_counterparty_from_description(desc)
                    if _NON_SALARY_MEMO_RE.search(memo_text) and not kw_hit:
                        continue
                    emp_pool.append(row)
                if len(emp_pool) < 2:
                    continue
                emp_pool.sort(
                    key=lambda row: (
                        0 if str(row["transaction_date"])[:7] == _next_month(month) else 1,
                        str(row["transaction_date"]),
                        str(row["id"]),
                    )
                )
                # ponytail: 组合穷举上限 12 笔流水、最多 4 笔合并，避免高并发/大流水量组合爆炸
                capped_pool = emp_pool[:12]
                matched_combo: Optional[tuple[Dict[str, Any], ...]] = None
                for k in range(2, min(4, len(capped_pool)) + 1):
                    hits = [
                        combo
                        for combo in itertools.combinations(capped_pool, k)
                        if money(sum((abs(money(s["amount"])) for s in combo), ZERO)) == remaining_net
                    ]
                    if hits:
                        matched_combo = min(
                            hits,
                            key=lambda combo: (
                                0
                                if any(
                                    any(kw in str(s["description"] or "") for kw in _ALL_SALARY_DESC_KEYWORDS)
                                    for s in combo
                                )
                                else 1,
                                tuple(str(s["transaction_date"]) for s in combo),
                            ),
                        )
                        break
                if not matched_combo:
                    continue

                combo_list = list(matched_combo)
                for s in combo_list:
                    used_statement_ids.add(str(s["id"]))
                primary_stmt = sorted(
                    combo_list,
                    key=lambda s: (
                        0 if any(kw in str(s["description"] or "") for kw in SALARY_PAYMENT_KEYWORDS) else 1,
                        -abs(money(s["amount"])),
                        str(s["transaction_date"]),
                    ),
                )[0]
                has_any_kw = any(
                    any(kw in str(s["description"] or "") for kw in _ALL_SALARY_DESC_KEYWORDS)
                    for s in combo_list
                )
                amount_parts = " + ".join(
                    f"¥{money_text(abs(money(s['amount'])))}" for s in combo_list
                )
                stmt_items = [
                    {
                        "id": str(s["id"]),
                        "date": str(s["transaction_date"])[:10],
                        "description": str(s["description"] or ""),
                        "amount": money_text(money(s["amount"])),
                    }
                    for s in combo_list
                ]
                suggestions.append(
                    {
                        "sheetId": str(sheet["id"]),
                        "recordId": str(rec["id"]),
                        "employeeId": str(rec.get("employee_id") or ""),
                        "employeeName": emp_name,
                        "scope": "employee",
                        "month": month,
                        "netSalary": money_text(remaining_net),
                        "payDate": min(str(s["transaction_date"])[:10] for s in combo_list),
                        "confidence": "high" if has_any_kw else "medium",
                        "reason": (
                            f"合并 {len(combo_list)} 笔流水（{amount_parts}）"
                            f"与员工「{emp_name}」实发 ¥{money_text(remaining_net)} 精确匹配，可一并核销"
                        ),
                        "statement": {
                            "id": str(primary_stmt["id"]),
                            "date": str(primary_stmt["transaction_date"])[:10],
                            "description": str(primary_stmt["description"] or ""),
                            "amount": money_text(money(primary_stmt["amount"])),
                        },
                        "statements": stmt_items,
                        "statementIds": [str(s["id"]) for s in combo_list],
                    }
                )
        return {"total": len(suggestions), "suggestions": suggestions}
    finally:
        await conn.close()


def _next_month(month: str) -> str:
    year, value = map(int, month.split("-"))
    return f"{year + 1:04d}-01" if value == 12 else f"{year:04d}-{value + 1:02d}"


async def apply_salary_payment_from_statement(
    company_id: str,
    user_id: str,
    month: str,
    statement_id: str,
    request_id: str,
    *,
    record_id: Optional[str] = None,
    statement_ids: Optional[List[str]] = None,
) -> Dict[str, Any]:
    """确认银行付款流水就是工资发放：生成发放凭证并按流水日期核销（支持整表、按员工分笔、同员工多笔合并）。

    发放凭证生成后若银行核销失败，工资仍保持已发放，返回 linked=false 和原因，
    由用户在流水页手工关联，避免重复发放。
    """
    await _ensure_db_ready()
    from services.bank_service import _ensure_schema as _ensure_bank_schema

    await _ensure_bank_schema()
    target_stmt_ids = list(
        dict.fromkeys(
            str(sid).strip()
            for sid in [*(statement_ids or []), statement_id]
            if str(sid or "").strip()
        )
    )
    if not target_stmt_ids:
        raise ValueError("银行流水不存在")

    conn = await get_conn()
    try:
        await _assert_salary_month_in_book_range(conn, company_id, month)
        sheet_row = await (
            await conn.execute(
                "SELECT * FROM salary_sheets WHERE company_id = ? AND month = ?",
                (company_id, month),
            )
        ).fetchone()
        if not sheet_row:
            raise ValueError("工资表不存在")
        sheet = await _sync_sheet_lifecycle(conn, dict(sheet_row))
        if sheet["status"] != "accrued" or sheet.get("payment_voucher_id"):
            raise ValueError("工资表必须处于已计提未全部发放状态")

        placeholders = ", ".join("?" for _ in target_stmt_ids)
        stmt_rows = [
            dict(row)
            for row in await (
                await conn.execute(
                    "SELECT id, transaction_date, description, amount, matched_entry_id, bank_account_id "
                    f"FROM bank_statements WHERE company_id = ? AND id IN ({placeholders})",
                    (company_id, *target_stmt_ids),
                )
            ).fetchall()
        ]
        stmt_by_id = {str(r["id"]): r for r in stmt_rows}
        if len(stmt_by_id) != len(target_stmt_ids):
            raise ValueError("银行流水不存在")
        matched_rows = [
            str(r["statement_id"])
            for r in await (
                await conn.execute(
                    f"SELECT statement_id FROM bank_statement_matches WHERE company_id = ? AND statement_id IN ({placeholders})",
                    (company_id, *target_stmt_ids),
                )
            ).fetchall()
        ]
        target_stmts: list[Dict[str, Any]] = []
        window_start, window_end = _salary_payment_window(month)
        for sid in target_stmt_ids:
            st_row = stmt_by_id[sid]
            if st_row.get("matched_entry_id") or sid in matched_rows:
                raise ValueError("该银行流水已匹配其他账目")
            stmt_amt = money(st_row["amount"])
            if stmt_amt >= ZERO:
                raise ValueError("工资发放只能匹配银行付款流水（金额为负）")
            tx_date = str(st_row["transaction_date"])[:10]
            if not (window_start <= tx_date <= window_end):
                raise ValueError(
                    f"流水日期 {tx_date} 不在 {month} 工资发放窗口 "
                    f"{window_start} 至 {window_end} 内"
                )
            target_stmts.append(st_row)

        voucher_statuses = sheet.get("voucherStatuses") or {}
        records = [
            dict(row)
            for row in await (
                await conn.execute(
                    "SELECT id, employee_name, net_salary, payment_voucher_id, payment_voucher_ids "
                    "FROM salary_records WHERE sheet_id = ?",
                    (sheet["id"],),
                )
            ).fetchall()
        ]
        pos_recs = [row for row in records if money(row["net_salary"]) > ZERO]
        all_pos_vids = [vid for row in pos_recs for vid in _record_payment_vids(row)]
        debit_totals = await _entry_payroll_debit_totals(company_id, all_pos_vids)
        rec_states: dict[str, tuple[list[str], Decimal, Decimal, bool]] = {}
        paid_recs: list[Dict[str, Any]] = []
        unpaid_recs: list[Dict[str, Any]] = []
        for row in pos_recs:
            st = _compute_record_payment_state(row, voucher_statuses, debit_totals)
            rec_states[str(row["id"])] = st
            if st[0] and st[1] > ZERO:
                paid_recs.append(row)
            if st[2] > ZERO:
                unpaid_recs.append(row)
        net_salary = money(sum((money(row["net_salary"]) for row in pos_recs), ZERO))
        if net_salary <= ZERO or not unpaid_recs:
            raise ValueError("工资金额不大于 0 或已全部发放，无需发放")

        abs_amount = money(sum((abs(money(s["amount"])) for s in target_stmts), ZERO))
        transaction_date = str(target_stmts[0]["transaction_date"])[:10]

        target_record_id: Optional[str] = None
        if record_id:
            target = next((r for r in unpaid_recs if str(r["id"]) == str(record_id)), None)
            if not target:
                raise ValueError("指定的员工工资记录不存在或已发放")
            rec_remaining = rec_states[str(target["id"])][2]
            if rec_remaining != abs_amount:
                raise ValueError(
                    f"流水金额 {money_text(abs_amount)} 与员工「{target['employee_name']}」"
                    f"待发工资 {money_text(rec_remaining)} 不一致"
                )
            target_record_id = str(target["id"])
        elif len(target_stmts) == 1 and not paid_recs and abs_amount == net_salary:
            target_record_id = None
        else:
            amt_matches = [
                r for r in unpaid_recs if rec_states[str(r["id"])][2] == abs_amount
            ]
            if len(amt_matches) > 1:
                name_matches = [
                    r for r in amt_matches
                    if all(
                        _description_matches_employee(
                            str(s.get("description") or ""), str(r.get("employee_name") or "")
                        )
                        for s in target_stmts
                    )
                ]
                if len(name_matches) == 1:
                    amt_matches = name_matches
            if len(amt_matches) == 1:
                target_record_id = str(amt_matches[0]["id"])
            elif len(amt_matches) > 1:
                raise ValueError("有多个未发员工实发工资金额与该流水一致，请指定具体员工后再核销")
            elif len(target_stmts) > 1:
                raise ValueError(
                    f"合并流水金额 {money_text(abs_amount)} 与任何未发员工待发金额不一致"
                )
            else:
                raise ValueError(
                    f"流水金额 {money_text(abs_amount)} "
                    f"与实发工资 {money_text(net_salary)} 不一致"
                )
    finally:
        await conn.close()

    use_multi = bool(
        target_record_id
        and (len(target_stmts) > 1 or rec_states[target_record_id][1] > ZERO)
    )
    if target_record_id and use_multi:
        paid = await pay_salary_record_statements(
            company_id, user_id, month, target_record_id, target_stmts
        )
        pairs: list[tuple[str, str]] = list(paid.pop("statementVoucherPairs", []) or [])
        payment_entry_id = str(paid.get("paymentVoucherId") or "")
    elif target_record_id:
        paid = await pay_salary_record(
            company_id, user_id, month, target_record_id, pay_date=transaction_date
        )
        payment_entry_id = str(paid.get("paymentVoucherId") or "")
        pairs = [(str(target_stmts[0]["id"]), payment_entry_id)] if payment_entry_id else []
    else:
        paid = await pay_salary_sheet(
            company_id, user_id, month, pay_date=transaction_date
        )
        payment_entry_id = str(paid.get("payment_voucher_id") or "")
        pairs = [(str(target_stmts[0]["id"]), payment_entry_id)] if payment_entry_id else []
    result = {
        **paid,
        "statementId": statement_id,
        "statementIds": target_stmt_ids,
        "paymentVoucherIds": [vid for _, vid in pairs],
        "linked": False,
    }
    if not payment_entry_id or not pairs:
        return {**result, "linkError": "发放凭证未返回凭证 ID"}

    from db.session import session_scope
    from services.bank_settlement_service import confirm_statement_match

    try:
        async with session_scope() as session:
            for idx, (sid, vid) in enumerate(pairs):
                await confirm_statement_match(
                    session,
                    company_id=company_id,
                    user_id=user_id,
                    statement_id=sid,
                    entry_ids=[vid],
                    request_id=f"{request_id}-{idx}" if len(pairs) > 1 else request_id,
                )
    except Exception as exc:  # 发放已完成，核销失败留给用户手工处理
        return {**result, "linkError": str(exc)}
    return {**result, "linked": True}


async def diagnose_unmatched_salary_statements(
    company_id: str,
    items: list[Dict[str, Any]],
) -> Dict[str, Dict[str, Any]]:
    """批量只读诊断未能匹配工资表的发薪/提成流水，返回查账结论与推荐处理出口。"""
    await _ensure_db_ready()
    if not items:
        return {}

    from datetime import date as _date
    from sqlalchemy import select
    from db.models import AccountingPeriod
    from db.session import session_scope

    months: set[str] = set()
    for item in items:
        for key in ("targetMonth", "statementMonth"):
            m = str(item.get(key) or "").strip()
            if len(m) == 7 and "-" in m:
                months.add(m)

    period_dates: list[_date] = []
    for m in sorted(months):
        try:
            y, mo = map(int, m.split("-"))
            period_dates.append(_date(y, mo, 1))
        except ValueError:
            continue

    period_status_map: Dict[str, str] = {}
    if period_dates:
        async with session_scope() as session:
            rows = (
                await session.execute(
                    select(AccountingPeriod.period_start, AccountingPeriod.status).where(
                        AccountingPeriod.company_id == company_id,
                        AccountingPeriod.period_start.in_(period_dates),
                    )
                )
            ).all()
            for p_start, p_status in rows:
                period_status_map[p_start.strftime("%Y-%m")] = str(p_status or "open")

    sheets_by_month: Dict[str, Dict[str, Any]] = {}
    recs_by_sheet: Dict[str, list[Dict[str, Any]]] = defaultdict(list)
    if months:
        conn = await get_conn()
        try:
            placeholders = ", ".join("?" for _ in months)
            sheet_rows = [
                dict(r)
                for r in await (
                    await conn.execute(
                        f"SELECT id, month, status, accrual_voucher_id, payment_voucher_id "
                        f"FROM salary_sheets WHERE company_id = ? AND month IN ({placeholders})",
                        (company_id, *sorted(months)),
                    )
                ).fetchall()
            ]
            for s in sheet_rows:
                sheets_by_month[str(s["month"])] = s
            if sheet_rows:
                s_ids = [str(s["id"]) for s in sheet_rows]
                s_ph = ", ".join("?" for _ in s_ids)
                rec_rows = [
                    dict(r)
                    for r in await (
                        await conn.execute(
                            f"SELECT id, sheet_id, employee_id, employee_name, net_salary, payment_voucher_id, payment_voucher_ids "
                            f"FROM salary_records WHERE sheet_id IN ({s_ph})",
                            tuple(s_ids),
                        )
                    ).fetchall()
                ]
                for r in rec_rows:
                    recs_by_sheet[str(r["sheet_id"])].append(r)
        finally:
            await conn.close()

    all_vids: list[Optional[str]] = []
    for s in sheets_by_month.values():
        all_vids.append(s.get("accrual_voucher_id"))
        all_vids.append(s.get("payment_voucher_id"))
    for recs in recs_by_sheet.values():
        for r in recs:
            all_vids.extend(_record_payment_vids(r))
    statuses = await _entry_statuses(company_id, all_vids)
    active_rec_vids = [
        vid
        for recs in recs_by_sheet.values()
        for r in recs
        for vid in _record_payment_vids(r)
        if statuses.get(vid) in ACTIVE_VOUCHER_STATUSES
    ]
    debit_totals = await _entry_payroll_debit_totals(company_id, active_rec_vids)

    sheet_status_map: Dict[str, Optional[str]] = {}
    rec_states_by_month: Dict[str, list[tuple[Dict[str, Any], Decimal, Decimal, bool]]] = {}
    for m, s in sheets_by_month.items():
        acc_vid = str(s.get("accrual_voucher_id") or "")
        acc_st = statuses.get(acc_vid) if acc_vid else None
        pay_vid = str(s.get("payment_voucher_id") or "")
        pay_st = statuses.get(pay_vid) if pay_vid else None
        recs = recs_by_sheet.get(str(s["id"]), [])
        pos_recs = [r for r in recs if money(r.get("net_salary") or ZERO) > ZERO]
        rec_states: list[tuple[Dict[str, Any], Decimal, Decimal, bool]] = []
        for r in recs:
            _, r_paid, r_rem, r_full = _compute_record_payment_state(r, statuses, debit_totals)
            rec_states.append((r, r_paid, r_rem, r_full))
        rec_states_by_month[m] = rec_states
        if acc_st == "posted":
            all_pos_paid = bool(pos_recs) and all(
                _compute_record_payment_state(r, statuses, debit_totals)[3]
                and bool(_compute_record_payment_state(r, statuses, debit_totals)[0])
                for r in pos_recs
            )
            if pay_st == "posted" or all_pos_paid:
                sheet_status_map[m] = "paid"
            else:
                sheet_status_map[m] = "accrued"
        elif acc_st == "pending_review":
            sheet_status_map[m] = "pending_review"
        else:
            sheet_status_map[m] = "draft"

    def _norm_name(val: Any) -> str:
        return re.sub(r"\s+", "", str(val or "")).lower()

    results: Dict[str, Dict[str, Any]] = {}
    for item in items:
        sid = str(item.get("statementId") or "")
        if not sid:
            continue
        target_month = str(item.get("targetMonth") or "").strip()
        stmt_month = str(item.get("statementMonth") or target_month).strip()
        emp_name = str(item.get("employeeName") or "").strip()
        amt = abs(money(item.get("amount") or ZERO))

        target_closed = period_status_map.get(target_month) in ("closed", "closing")
        stmt_closed = period_status_map.get(stmt_month) in ("closed", "closing")
        target_sheet_status = sheet_status_map.get(target_month)
        stmt_sheet_status = sheet_status_map.get(stmt_month)

        emp_net: Optional[Decimal] = None
        emp_paid_amt: Optional[Decimal] = None
        emp_remaining: Optional[Decimal] = None
        emp_fully_paid = False
        if emp_name and target_month in rec_states_by_month:
            target_key = _norm_name(emp_name)
            for r, r_paid, r_rem, r_full in rec_states_by_month[target_month]:
                if _norm_name(r.get("employee_name")) == target_key:
                    emp_net = money(r.get("net_salary") or ZERO)
                    emp_paid_amt = r_paid
                    emp_remaining = r_rem
                    emp_fully_paid = bool(r_full and (r_paid > ZERO or target_sheet_status == "paid"))
                    break

        if target_sheet_status == "paid" and emp_net is not None:
            emp_paid_amt = emp_net
            emp_remaining = ZERO
            emp_fully_paid = True

        can_supplement = (not stmt_closed) and bool(
            target_closed or emp_fully_paid or target_sheet_status == "paid"
        )
        recommended_month = (
            stmt_month
            if (target_closed or emp_fully_paid or target_sheet_status == "paid")
            else target_month
        )

        if stmt_closed:
            summary = (
                f"{target_month} 与流水所在月 {stmt_month} 均已关账，请先反结账或前往工资表核对处理"
            )
        elif target_closed:
            if emp_name and emp_net is not None:
                if emp_fully_paid:
                    summary = (
                        f"{target_month} 已关账，该月工资表「{emp_name}」实发 ¥{money_text(emp_net)} 已核销完毕"
                        f"（未含本笔 ¥{money_text(amt)}）。若属漏计提，可在 {stmt_month} 当月补提并发放"
                    )
                else:
                    summary = (
                        f"{target_month} 已关账，该月工资表「{emp_name}」实发 ¥{money_text(emp_net)} "
                        f"未包含本笔 ¥{money_text(amt)}。若属漏计提，可在 {stmt_month} 当月补提并发放"
                    )
            else:
                summary = (
                    f"{target_month} 已关账，该月工资表未包含本笔 ¥{money_text(amt)}。"
                    f"若属漏计提，可在 {stmt_month} 当月补提并发放"
                )
        elif emp_name and emp_net is not None and emp_fully_paid:
            summary = (
                f"{target_month} 工资表「{emp_name}」实发 ¥{money_text(emp_net)} 已核销完毕"
                f"（未含本笔 ¥{money_text(amt)}），可在 {stmt_month} 当月补提并发放，或去 {target_month} 工资表撤销计提后补录"
            )
        elif (
            emp_name
            and emp_remaining is not None
            and emp_remaining > ZERO
            and target_sheet_status in ("accrued", "pending_review")
        ):
            summary = (
                f"{target_month} 工资表「{emp_name}」待发实发为 ¥{money_text(emp_remaining)}，"
                f"与本笔 ¥{money_text(amt)} 不一致（如拆多笔打款请确认其余流水是否已导入，或核对工资表金额）"
            )
        elif target_sheet_status == "paid":
            summary = (
                f"{target_month} 工资表已全额核销完毕（未含本笔 ¥{money_text(amt)}），"
                f"可在 {stmt_month} 当月补提并发放，或去 {target_month} 工资表撤销计提后补录"
            )
        else:
            summary = (
                f"{target_month} 工资表尚未计提或未匹配到本笔 ¥{money_text(amt)}，"
                f"请前往 {target_month} 工资表核对并计提后再核销"
            )

        results[sid] = {
            "targetMonth": target_month,
            "targetPeriodClosed": target_closed,
            "targetSheetStatus": target_sheet_status,
            "employeeName": emp_name or None,
            "employeeNetSalary": money_text(emp_net) if emp_net is not None else None,
            "employeePaid": emp_fully_paid,
            "statementMonth": stmt_month,
            "statementPeriodClosed": stmt_closed,
            "statementSheetStatus": stmt_sheet_status,
            "canSupplementCurrentPeriod": can_supplement,
            "recommendedMonth": recommended_month,
            "summary": summary,
        }
    return results


async def supplement_salary_from_statement(
    company_id: str,
    user_id: str,
    statement_id: str,
    request_id: str,
    *,
    employee_name: Optional[str] = None,
    reason: Optional[str] = None,
    allow_backfill: bool = False,
) -> Dict[str, Any]:
    """针对前期已关账/已核销完的漏计提薪酬流水，在流水当期成对生成「补计提 + 发放核销」两张凭证并 1:1 关联流水。

    不改动已关账期历史工资表；撤销银行对账时由 bank_settlement_service 联动冲销配套补提凭证。
    """
    await _ensure_db_ready()
    from services.bank_service import _ensure_schema as _ensure_bank_schema, extract_statement_counterparty

    await _ensure_bank_schema()
    conn = await get_conn()
    try:
        stmt_row = await (
            await conn.execute(
                "SELECT id, transaction_date, description, amount, matched_entry_id, bank_account_id "
                "FROM bank_statements WHERE company_id = ? AND id = ?",
                (company_id, statement_id),
            )
        ).fetchone()
        if not stmt_row:
            raise ValueError("银行流水不存在")
        stmt = dict(stmt_row)
        stmt_amount = money(stmt["amount"])
        if stmt_amount >= ZERO:
            raise ValueError("补计提发放只能匹配银行付款流水（金额为负）")
        abs_amount = money(abs(stmt_amount))
        stmt_date = str(stmt["transaction_date"])[:10]
        try:
            datetime.strptime(stmt_date, "%Y-%m-%d")
        except ValueError as exc:
            raise ValueError("银行流水日期格式非法") from exc
        stmt_month = stmt_date[:7]
        await _assert_salary_month_in_book_range(conn, company_id, stmt_month)

        match_row = await (
            await conn.execute(
                "SELECT entry_id FROM bank_statement_matches WHERE company_id = ? AND statement_id = ? LIMIT 1",
                (company_id, statement_id),
            )
        ).fetchone()
        already_matched_eid = str(stmt.get("matched_entry_id") or (match_row["entry_id"] if match_row else "") or "")
    finally:
        await conn.close()

    from sqlalchemy import select
    from db.models import JournalEntry, SourceTransaction
    from db.session import session_scope
    from services.bank_settlement_service import confirm_statement_match

    # 幂等与撤销后重算代数：统计同流水的历史补提发放凭证
    prefix = f"salary-sup-pay:{statement_id}:"
    active_pay_entry: Optional[tuple[str, str, Optional[str]]] = None
    reversed_count = 0
    async with session_scope() as session:
        existing_rows = (
            await session.execute(
                select(JournalEntry.id, JournalEntry.status, JournalEntry.metadata_json)
                .join(SourceTransaction, JournalEntry.source_transaction_id == SourceTransaction.id)
                .where(
                    JournalEntry.company_id == company_id,
                    SourceTransaction.company_id == company_id,
                    SourceTransaction.source_type == "salary_supplement_pay",
                    SourceTransaction.external_key.like(f"{prefix}%"),
                )
                .order_by(JournalEntry.created_at.desc())
            )
        ).all()
        for eid, st, meta in existing_rows:
            if st in {"draft", "pending_review", "posted"} and active_pay_entry is None:
                linked_acc = (meta or {}).get("linkedAccrualVoucherId") if isinstance(meta, dict) else None
                active_pay_entry = (str(eid), str(st), str(linked_acc) if linked_acc else None)
            elif st == "reversed":
                reversed_count += 1

    if active_pay_entry is not None:
        pay_eid, _, acc_eid = active_pay_entry
        if not already_matched_eid:
            async with session_scope() as session:
                await confirm_statement_match(
                    session,
                    company_id=company_id,
                    user_id=user_id,
                    statement_id=statement_id,
                    entry_ids=[pay_eid],
                    request_id=request_id,
                )
        elif already_matched_eid != pay_eid:
            raise ValueError("该银行流水已匹配其他账目")
        return {
            "accrualVoucherId": acc_eid,
            "paymentVoucherId": pay_eid,
            "statementId": statement_id,
            "amount": money_text(abs_amount),
            "occurDate": stmt_date,
            "linked": True,
        }

    if already_matched_eid:
        raise ValueError("该银行流水已匹配其他账目")

    # 防止与未发工资表重复计提
    sugs = (await list_salary_payment_suggestions(company_id)).get("suggestions") or []
    for item in sugs:
        item_sids = [str(x) for x in (item.get("statementIds") or []) if x]
        primary_sid = str((item.get("statement") or {}).get("id") or "")
        if primary_sid:
            item_sids.append(primary_sid)
        if statement_id in item_sids:
            raise ValueError("该流水已匹配到未发放的工资表，请直接按工资表核销，避免重复计提")

    desc = str(stmt.get("description") or "")
    emp_label = str(employee_name or "").strip() or extract_statement_counterparty(desc) or "员工"
    clean_reason = str(reason or "").strip()
    gen = reversed_count
    accrual_fp = f"salary-sup-acc:{statement_id}:g{gen}"
    pay_fp = f"salary-sup-pay:{statement_id}:g{gen}"

    accrual_payload = {
        "direction": "expense",
        "amount": abs_amount,
        "title": f"补计提薪酬（{emp_label}）",
        "category": "人力成本",
        "accountCode": ACCT_ADMIN_SALARY[0],
        "accountName": ACCT_ADMIN_SALARY[1],
        "occurDate": stmt_date,
        "sourceType": "salary_supplement_accrual",
        "dedupFingerprint": accrual_fp,
        "payer": "company_account",
        "remark": clean_reason or f"流水 {stmt_date} 漏计提薪酬当期补提（{desc[:60]}）",
        "voucherLines": {
            "debit": [_line(ACCT_ADMIN_SALARY, abs_amount)],
            "credit": [_line(ACCT_PAYROLL_SALARY, abs_amount)],
        },
        "voucherStatus": "confirmed",
        "allowBackfill": bool(allow_backfill),
    }
    try:
        accrual_entry = await save_entry(
            accrual_payload,
            user_id=user_id,
            company_id=company_id,
            confirm=True,
            trusted_voucher=True,
            allow_backfill=bool(allow_backfill),
        )
    except Exception as exc:
        from core.errors import AccountingError

        if not (isinstance(exc, AccountingError) and getattr(exc, "code", "") == "DUPLICATE_SOURCE"):
            raise
        recovered = await _find_entry_by_source(company_id, "salary_supplement_accrual", accrual_fp)
        if not recovered:
            raise
        accrual_entry = {"id": recovered["id"], "voucherStatus": recovered["status"]}

    accrual_id = str(accrual_entry["id"])
    ba_id = str(stmt.get("bank_account_id") or "").strip()
    pay_payload = {
        "direction": "expense",
        "amount": abs_amount,
        "title": f"发放补计提薪酬（{emp_label}）",
        "category": "工资发放",
        "accountCode": ACCT_PAYROLL_SALARY[0],
        "accountName": ACCT_PAYROLL_SALARY[1],
        "occurDate": stmt_date,
        "paymentDate": stmt_date,
        "source": "salary_supplement_pay",
        "sourceType": "salary_supplement_pay",
        "dedupFingerprint": pay_fp,
        "payer": "company_account",
        "linkedStatementId": statement_id,
        "linkedAccrualVoucherId": accrual_id,
        **({"bankAccountId": ba_id} if ba_id else {}),
        "remark": clean_reason or f"核销 {stmt_date} 补计提薪酬流水",
        "voucherLines": {
            "debit": [_line(ACCT_PAYROLL_SALARY, abs_amount)],
            "credit": [_line(ACCT_BANK, abs_amount)],
        },
        "voucherStatus": "confirmed",
        "allowBackfill": bool(allow_backfill),
    }
    try:
        pay_entry = await save_entry(
            pay_payload,
            user_id=user_id,
            company_id=company_id,
            confirm=True,
            trusted_voucher=True,
            allow_backfill=bool(allow_backfill),
        )
    except Exception as exc:
        from core.errors import AccountingError

        if not (isinstance(exc, AccountingError) and getattr(exc, "code", "") == "DUPLICATE_SOURCE"):
            raise
        recovered = await _find_entry_by_source(company_id, "salary_supplement_pay", pay_fp)
        if not recovered:
            raise
        pay_entry = {"id": recovered["id"], "voucherStatus": recovered["status"]}

    pay_id = str(pay_entry["id"])
    async with session_scope() as session:
        await confirm_statement_match(
            session,
            company_id=company_id,
            user_id=user_id,
            statement_id=statement_id,
            entry_ids=[pay_id],
            request_id=request_id,
            allow_backfill=bool(allow_backfill),
        )
    return {
        "accrualVoucherId": accrual_id,
        "paymentVoucherId": pay_id,
        "statementId": statement_id,
        "amount": money_text(abs_amount),
        "occurDate": stmt_date,
        "linked": True,
    }


async def pay_payroll_liability(
    company_id: str, user_id: str, month: str, kind: str,
    *, pay_date: Optional[str] = None,
) -> Dict[str, Any]:
    """缴纳社保、公积金或个税，生成清偿挂账的凭证。

    - kind=social_security → 借 221102 + 221104，贷 1002（仅社保，不含公积金）
    - kind=housing_fund    → 借 221102 + 221104，贷 1002（仅公积金）
    - kind=tax             → 借 2221012，贷 1002
    社保与公积金可以分两笔银行扣款分别核销；金额为 0 的税种直接返回
    not_required，不再要求生成 0 元凭证。
    """
    await _ensure_db_ready()
    if kind not in ("social_security", "housing_fund", "tax"):
        raise ValueError("kind 必须是 social_security、housing_fund 或 tax")
    conn = await get_conn()
    try:
        await _assert_salary_month_in_book_range(conn, company_id, month)
        cursor = await conn.execute(
            "SELECT * FROM salary_sheets WHERE company_id = ? AND month = ?",
            (company_id, month),
        )
        sheet_row = await cursor.fetchone()
        if not sheet_row:
            raise ValueError("Salary sheet does not exist")
        sheet = await _sync_sheet_lifecycle(conn, dict(sheet_row))
        if sheet["status"] not in ("accrued", "paid"):
            raise ValueError("工资表计提后才能缴纳社保/公积金/个税")

        columns = {
            "social_security": ("ss_paid_voucher_id", "ss_generation", SOURCE_SS, "salary-ss"),
            "housing_fund": ("hf_paid_voucher_id", "hf_generation", SOURCE_HF, "salary-hf"),
            "tax": ("tax_paid_voucher_id", "tax_generation", SOURCE_TAX, "salary-tax"),
        }
        column, generation_column, source_type, fp_kind = columns[kind]
        if sheet.get(column):
            raise ValueError("本月该项已缴纳或凭证待复核，请勿重复操作")
        if (
            kind == "housing_fund"
            and sheet.get("ss_payment_scope") != "social"
            and (sheet.get("voucherStatuses") or {}).get(str(sheet.get("ss_paid_voucher_id") or "")) == "posted"
        ):
            raise ValueError("本月公积金已随历史社保合并缴纳，请勿重复操作")

        cursor_recs = await conn.execute(
            "SELECT * FROM salary_records WHERE sheet_id = ?",
            (sheet["id"],),
        )
        records = [dict(r) for r in await cursor_recs.fetchall()]

        personal_total = money(sum((money(r["personal_social_security"]) for r in records), ZERO))
        company_total = money(sum((money(r["company_social_security"]) for r in records), ZERO))
        personal_hf, company_hf = await _housing_fund_totals(conn, sheet, records)
        await conn.commit()
        personal_social = money(personal_total - personal_hf)
        company_social = money(company_total - company_hf)

        debit_lines = []
        if kind == "social_security":
            amount = money(company_social + personal_social)
            title = f"缴纳{month}月社会保险（单位+个人）"
            if company_social > ZERO:
                debit_lines.append(_line(ACCT_PAYROLL_COMPANY_SS, company_social))
            if personal_social > ZERO:
                debit_lines.append(_line(ACCT_SS_WITHHELD, personal_social))
        elif kind == "housing_fund":
            amount = money(company_hf + personal_hf)
            title = f"缴纳{month}月住房公积金（单位+个人）"
            if company_hf > ZERO:
                # 单位公积金清 221105（计提贷方同口径），个人公积金仍清 221104 合并代扣
                debit_lines.append(_line(ACCT_PAYROLL_HOUSING, company_hf))
            if personal_hf > ZERO:
                debit_lines.append(_line(ACCT_SS_WITHHELD, personal_hf))
        else:
            amount = money(sum((money(r["personal_tax"]) for r in records), ZERO))
            title = f"缴纳{month}月个人所得税"
            if amount > ZERO:
                debit_lines = [_line(ACCT_IIT_PAYABLE, amount)]

        if amount <= ZERO:
            sheet["records"] = [_serialize_money_fields(r) for r in records]
            return await _enrich_salary_sheet(conn, sheet)

        pay_occur_date = (pay_date or "").strip() or datetime.now(timezone.utc).date().isoformat()
        try:
            datetime.strptime(pay_occur_date, "%Y-%m-%d")
        except ValueError as exc:
            raise ValueError("pay_date 格式应为 YYYY-MM-DD") from exc

        voucher_payload = {
            "direction": "expense",
            "amount": amount,
            "title": title,
            "category": "人力成本",
            "accountCode": debit_lines[0]["accountCode"],
            "accountName": debit_lines[0]["accountName"],
            "occurDate": pay_occur_date,
            "sourceType": source_type,
            "dedupFingerprint": _fingerprint(
                fp_kind, sheet["id"], _generation(sheet, generation_column)
            ),
            "payer": "company_account",
            "voucherLines": {
                "debit": debit_lines,
                "credit": [_line(ACCT_BANK, amount)],
            },
            "voucherStatus": "confirmed",
        }

        try:
            posted_entry = await save_entry(
                voucher_payload,
                user_id=user_id,
                company_id=company_id,
                confirm=True,
                trusted_voucher=True,
            )
        except Exception as exc:
            from core.errors import AccountingError

            if not (isinstance(exc, AccountingError) and getattr(exc, "code", "") == "DUPLICATE_SOURCE"):
                raise
            recovered = await _find_entry_by_source(
                company_id,
                source_type,
                _fingerprint(fp_kind, sheet["id"], _generation(sheet, generation_column)),
            )
            if not recovered:
                raise
            posted_entry = {"id": recovered["id"], "voucherStatus": recovered["status"]}

        if posted_entry["voucherStatus"] not in ACTIVE_VOUCHER_STATUSES:
            raise ValueError("缴纳凭证未进入已过账/待复核状态，请重试")
        now = _now_iso()
        scope_update = ", ss_payment_scope = 'social'" if kind == "social_security" else ""
        await conn.execute(
            f"UPDATE salary_sheets SET {column} = ?, updated_at = ?{scope_update} WHERE id = ?",
            (posted_entry["id"], now, sheet["id"]),
        )
        await conn.commit()

        from services.audit_service import log_action

        await log_action(company_id, user_id, f"salary_{kind}_paid", "salary_sheet", sheet["id"], {"amount": money_text(amount)})
        if kind == "social_security":
            sheet["ss_payment_scope"] = "social"
        sheet[column] = posted_entry["id"]
        sheet["records"] = [_serialize_money_fields(r) for r in records]
        sheet.pop("voucherStatuses", None)
        return await _enrich_salary_sheet(conn, sheet)
    finally:
        await conn.close()


async def list_payroll_liability_payment_suggestions(company_id: str) -> Dict[str, Any]:
    """社保、公积金、个税与银行付款流水的候选匹配（只建议，不自动入账）。"""
    await _ensure_db_ready()
    from services.bank_service import _ensure_schema as _ensure_bank_schema

    await _ensure_bank_schema()
    conn = await get_conn()
    try:
        rows = await (
            await conn.execute(
                "SELECT ss.* FROM salary_sheets ss "
                "JOIN journal_entries acc ON acc.id = ss.accrual_voucher_id "
                "  AND acc.company_id = ss.company_id AND acc.status = 'posted' "
                "WHERE ss.company_id = ? ORDER BY ss.month ASC",
                (company_id,),
            )
        ).fetchall()
        suggestions: list[Dict[str, Any]] = []
        used_statement_ids: set[str] = set()
        labels = {
            "social_security": "社保",
            "housing_fund": "公积金",
            "tax": "个税",
        }
        keywords = {
            "social_security": ("社保", "社会保险"),
            "housing_fund": ("公积金", "住房公积金"),
            "tax": ("个税", "个人所得税", "税款", "税务"),
        }
        for row in rows:
            sheet = dict(row)
            statuses = await _entry_statuses(
                company_id,
                [
                    sheet.get("ss_paid_voucher_id"),
                    sheet.get("hf_paid_voucher_id"),
                    sheet.get("tax_paid_voucher_id"),
                ],
            )
            records = [
                dict(record)
                for record in await (
                    await conn.execute(
                        "SELECT * FROM salary_records WHERE sheet_id = ?", (sheet["id"],)
                    )
                ).fetchall()
            ]
            personal_total = money(sum((money(r["personal_social_security"]) for r in records), ZERO))
            company_total = money(sum((money(r["company_social_security"]) for r in records), ZERO))
            personal_hf, company_hf = await _housing_fund_totals(conn, sheet, records)
            personal_social = money(personal_total - personal_hf)
            company_social = money(company_total - company_hf)
            tax_total = money(sum((money(r["personal_tax"]) for r in records), ZERO))

            dues = {
                "social_security": money(company_social + personal_social),
                "housing_fund": money(company_hf + personal_hf),
                "tax": tax_total,
            }
            paid_ids = {
                "social_security": sheet.get("ss_paid_voucher_id"),
                "housing_fund": sheet.get("hf_paid_voucher_id"),
                "tax": sheet.get("tax_paid_voucher_id"),
            }
            if (
                sheet.get("ss_payment_scope") != "social"
                and statuses.get(str(sheet.get("ss_paid_voucher_id") or "")) == "posted"
            ):
                paid_ids["housing_fund"] = paid_ids["housing_fund"] or paid_ids["social_security"]
            month = str(sheet["month"])
            start, end = _salary_payment_window(month)
            for kind, due in dues.items():
                if due <= ZERO or paid_ids[kind]:
                    continue
                statements = [
                    dict(statement)
                    for statement in await (
                        await conn.execute(
                            "SELECT id, transaction_date, description, amount "
                            "FROM bank_statements WHERE company_id = ? "
                            "AND (matched_entry_id IS NULL OR matched_entry_id = '') "
                            "AND amount < 0 AND substr(transaction_date, 1, 10) >= ? AND substr(transaction_date, 1, 10) <= ? "
                            "AND id NOT IN ("
                            "  SELECT statement_id FROM bank_statement_matches WHERE company_id = ?"
                            ") ORDER BY transaction_date ASC",
                            (company_id, start, end, company_id),
                        )
                    ).fetchall()
                    if str(statement["id"]) not in used_statement_ids
                ]
                exact = [statement for statement in statements if money(abs(money(statement["amount"]))) == due]
                if not exact:
                    continue
                keyword_matches = [
                    statement for statement in exact
                    if any(word in str(statement["description"] or "") for word in keywords[kind])
                ]
                pool = keyword_matches or exact
                candidate = sorted(
                    pool,
                    key=lambda statement: (
                        0 if str(statement["transaction_date"])[:7] == _next_month(month) else 1,
                        str(statement["transaction_date"]),
                    ),
                )[0]
                has_keyword = candidate in keyword_matches
                unique = len(exact) == 1
                confidence = "high" if has_keyword and unique else "medium"
                reasons = ["金额精确匹配"]
                if has_keyword:
                    reasons.append(f"摘要含{labels[kind]}关键词")
                else:
                    reasons.append(f"摘要未识别到{labels[kind]}关键词")
                if unique:
                    reasons.append("窗口内同金额流水唯一")
                else:
                    reasons.append(f"窗口内有 {len(exact)} 笔同金额流水，需人工确认")
                used_statement_ids.add(str(candidate["id"]))
                suggestions.append({
                    "sheetId": str(sheet["id"]),
                    "month": month,
                    "kind": kind,
                    "label": labels[kind],
                    "amount": money_text(due),
                    "payDate": str(candidate["transaction_date"])[:10],
                    "confidence": confidence,
                    "reason": "；".join(reasons),
                    "statement": {
                        "id": str(candidate["id"]),
                        "date": str(candidate["transaction_date"])[:10],
                        "description": str(candidate["description"] or ""),
                        "amount": money_text(money(candidate["amount"])),
                    },
                })
        return {"total": len(suggestions), "suggestions": suggestions}
    finally:
        await conn.close()


async def apply_payroll_liability_from_statement(
    company_id: str, user_id: str, month: str, kind: str,
    statement_id: str, request_id: str,
) -> Dict[str, Any]:
    """确认某笔流水为社保/公积金/个税缴纳，生成凭证并按流水日期核销。"""
    if kind not in ("social_security", "housing_fund", "tax"):
        raise ValueError("kind 必须是 social_security、housing_fund 或 tax")
    await _ensure_db_ready()
    conn = await get_conn()
    try:
        statement_row = await (
            await conn.execute(
                "SELECT id, transaction_date, amount, matched_entry_id "
                "FROM bank_statements WHERE company_id = ? AND id = ?",
                (company_id, statement_id),
            )
        ).fetchone()
    finally:
        await conn.close()
    if not statement_row:
        raise ValueError("银行流水不存在")
    statement = dict(statement_row)
    if statement.get("matched_entry_id"):
        raise ValueError("该银行流水已匹配其他账目")
    statement_amount = money(statement["amount"])
    if statement_amount >= ZERO:
        raise ValueError("社保/公积金/个税缴纳只能匹配银行付款流水（金额为负）")
    transaction_date = str(statement["transaction_date"])[:10]
    window_start, window_end = _salary_payment_window(month)
    if not (window_start <= transaction_date <= window_end):
        raise ValueError(
            f"流水日期 {transaction_date} 不在 {month} 缴纳窗口 "
            f"{window_start} 至 {window_end} 内"
        )

    paid = await pay_payroll_liability(
        company_id, user_id, month, kind, pay_date=transaction_date
    )
    column = {
        "social_security": "ss_paid_voucher_id",
        "housing_fund": "hf_paid_voucher_id",
        "tax": "tax_paid_voucher_id",
    }[kind]
    entry_id = str(paid.get(column) or "")
    result = {**paid, "statementId": statement_id, "linked": False}
    if not entry_id:
        return {**result, "linkError": "缴纳金额为 0，未生成凭证"}

    from db.session import session_scope
    from services.bank_settlement_service import confirm_statement_match

    try:
        async with session_scope() as session:
            await confirm_statement_match(
                session,
                company_id=company_id,
                user_id=user_id,
                statement_id=statement_id,
                entry_ids=[entry_id],
                request_id=request_id,
            )
    except Exception as exc:
        return {**result, "linkError": str(exc)}
    return {**result, "linked": True}


# --- 导出：工资表 / 工资条 ---

def _csv_cell(value: Any) -> str:
    """CSV 单元格转义（姓名、部门可能含逗号或引号）。"""
    text = "" if value is None else str(value)
    if any(ch in text for ch in (",", '"', "\n", "\r")):
        return '"' + text.replace('"', '""') + '"'
    return text


def _csv_rows(rows: list[list[Any]]) -> str:
    return "\r\n".join(",".join(_csv_cell(cell) for cell in row) for row in rows)


async def _require_sheet(conn, company_id: str, month: str) -> None:
    cursor = await conn.execute(
        "SELECT id FROM salary_sheets WHERE company_id = ? AND month = ?",
        (company_id, month),
    )
    if not await cursor.fetchone():
        raise ValueError(f"{month} 还没有工资表，请先在工资页生成当月工资表")


# --- 导出：工资表 / 工资条（可打印 XLSX） ---
#
# 小微企业真正要的是「能打印、能签字、能发」的工资表，而不是更多明细字段。
# 因此导出生成带表头、合计、大写金额和签字栏的 xlsx；补贴/扣款的构成由
# salary_records.remark 说明列承载，不新增细分列。


def _xlsx_bytes(workbook: Any) -> bytes:
    from io import BytesIO

    buffer = BytesIO()
    workbook.save(buffer)
    return buffer.getvalue()


def _pct(value: Any) -> str:
    return f"{float(value) * 100:g}%"


async def _salary_export_context(company_id: str, month: str):
    """导出共用数据：工资表、部门、本年已预扣个税、费率口径、账套名。"""
    conn = await get_conn()
    try:
        await _require_sheet(conn, company_id, month)
        payload = await _load_company_payload(conn, company_id) or {}
        company_name = str(payload.get("name") or payload.get("company_name") or "账套")
        cursor = await conn.execute(
            "SELECT id, department FROM employees WHERE company_id = ?", (company_id,)
        )
        departments = {
            str(row["id"]): str(row["department"] or "")
            for row in await cursor.fetchall()
        }
        # 「本年累计个税」= 本年已计提/已发放月份的个人所得税之和 + 本月。
        # 与 salary_iit_service 的累计口径一致：草稿月份不计入历史累计。
        year = str(month)[:4]
        cursor = await conn.execute(
            "SELECT sr.employee_id, COALESCE(SUM(sr.personal_tax), 0) AS tax "
            "FROM salary_records sr JOIN salary_sheets ss ON ss.id = sr.sheet_id "
            "WHERE ss.company_id = ? AND ss.month >= ? AND ss.month < ? "
            "AND ss.status IN ('accrued', 'paid') "
            "GROUP BY sr.employee_id",
            (company_id, f"{year}-01", month),
        )
        prior_tax = {
            str(row["employee_id"]): money(row["tax"] or ZERO)
            for row in await cursor.fetchall()
        }
    finally:
        await conn.close()

    sheet = await get_or_create_salary_sheet(company_id, month)
    rates = await get_payroll_rates(company_id)
    return sheet, departments, prior_tax, rates, company_name


def _style_export_sheet(ws: Any, header_row: int, last_row: int, last_col: int) -> None:
    from openpyxl.styles import Alignment, Border, Font, PatternFill, Side

    thin = Side(style="thin", color="D9D9D9")
    border = Border(left=thin, right=thin, top=thin, bottom=thin)
    fill = PatternFill("solid", fgColor="F3F4F6")
    for row in ws.iter_rows(min_row=header_row, max_row=last_row, max_col=last_col):
        for cell in row:
            cell.border = border
            if cell.row == header_row:
                cell.font = Font(bold=True)
                cell.fill = fill
                cell.alignment = Alignment(horizontal="center", vertical="center")
            else:
                cell.alignment = Alignment(vertical="center", wrap_text=True)


def _setup_print(ws: Any, *, landscape: bool, print_area: str, title_rows: Optional[str] = None) -> None:
    from openpyxl.worksheet.properties import PageSetupProperties

    ws.page_setup.orientation = "landscape" if landscape else "portrait"
    ws.page_setup.paperSize = 9  # A4
    ws.page_setup.fitToWidth = 1
    ws.page_setup.fitToHeight = 0
    ws.sheet_properties.pageSetUpPr = PageSetupProperties(fitToPage=True)
    ws.print_area = print_area
    if title_rows:
        ws.print_title_rows = title_rows


def _build_salary_sheet_workbook(
    sheet: Dict[str, Any],
    departments: Dict[str, str],
    prior_tax: Dict[str, Decimal],
    rates: Dict[str, Any],
    company_name: str,
) -> tuple[Any, str]:
    from openpyxl import Workbook
    from openpyxl.styles import Alignment, Font
    from openpyxl.utils import get_column_letter

    from core.money_upper import amount_to_chinese_capital

    month = str(sheet["month"])
    year, month_no = month[:4], int(month[5:7])
    records = sheet.get("records") or []
    headers = [
        "序号", "部门", "姓名", "基本工资", "奖金", "补助/津贴", "考勤扣款",
        "应发工资", "个人社保公积金", "个税代扣", "本年累计个税",
        "实发工资", "单位社保公积金", "企业总成本", "说明",
    ]
    last_col = len(headers)

    wb = Workbook()
    ws = wb.active
    ws.title = f"{month}工资表"

    ws.merge_cells(start_row=1, start_column=1, end_row=1, end_column=last_col)
    title = ws.cell(row=1, column=1, value=f"{company_name} {year}年{month_no}月工资表")
    title.font = Font(size=16, bold=True)
    title.alignment = Alignment(horizontal="center", vertical="center")
    ws.row_dimensions[1].height = 28

    ws.cell(row=2, column=1, value=f"制表日期：{datetime.now().strftime('%Y-%m-%d')}")
    ws.cell(row=2, column=last_col, value="单位：元").alignment = Alignment(horizontal="right")

    header_row = 3
    for column, name in enumerate(headers, 1):
        ws.cell(row=header_row, column=column, value=name)

    totals = {
        "base_salary": ZERO, "bonus": ZERO, "allowance": ZERO, "deduction": ZERO,
        "gross": ZERO, "personal": ZERO, "tax": ZERO, "ytd": ZERO,
        "net": ZERO, "company": ZERO, "cost": ZERO,
    }
    first_row = header_row + 1
    for index, record in enumerate(records, 1):
        row = first_row + index - 1
        base = money(record["base_salary"])
        bonus = money(record["bonus"])
        allowance = money(record["allowance"])
        deduction = money(record["deduction"])
        gross = money(base + bonus + allowance - deduction)
        personal = money(record["personal_social_security"])
        tax = money(record["personal_tax"])
        ytd = money((prior_tax.get(str(record["employee_id"])) or ZERO) + tax)
        net = money(record["net_salary"])
        company = money(record["company_social_security"])
        cost = money(record["total_cost"])

        values = [
            index,
            departments.get(str(record["employee_id"]), ""),
            record["employee_name"],
            base, bonus, allowance, deduction, gross, personal, tax, ytd,
            net, company, cost,
            record.get("remark") or "",
        ]
        for column, value in enumerate(values, 1):
            cell = ws.cell(
                row=row,
                column=column,
                value=float(value) if isinstance(value, Decimal) else value,
            )
            if 4 <= column <= 14:
                cell.number_format = "#,##0.00"

        for key, amount in (
            ("base_salary", base), ("bonus", bonus), ("allowance", allowance),
            ("deduction", deduction), ("gross", gross), ("personal", personal),
            ("tax", tax), ("ytd", ytd), ("net", net), ("company", company), ("cost", cost),
        ):
            totals[key] = money(totals[key] + amount)

    total_row = first_row + len(records)
    ws.cell(row=total_row, column=1, value="合计")
    ws.cell(row=total_row, column=2, value=f"{len(records)} 人")
    for column, key in enumerate(
        ("base_salary", "bonus", "allowance", "deduction", "gross", "personal",
         "tax", "ytd", "net", "company", "cost"),
        start=4,
    ):
        cell = ws.cell(row=total_row, column=column, value=float(totals[key]))
        cell.number_format = "#,##0.00"
        cell.font = Font(bold=True)

    capital_row = total_row + 2
    ws.merge_cells(start_row=capital_row, start_column=1, end_row=capital_row, end_column=last_col)
    ws.cell(
        row=capital_row,
        column=1,
        value=f"实发合计（大写）：人民币 {amount_to_chinese_capital(totals['net'])}",
    ).font = Font(bold=True)

    rate_row = capital_row + 1
    rate_values = rates["rates"]
    ws.merge_cells(start_row=rate_row, start_column=1, end_row=rate_row, end_column=last_col)
    ws.cell(
        row=rate_row,
        column=1,
        value=(
            f"社保公积金费率：个人社保 {_pct(rate_values['socialPersonal'])}　"
            f"个人公积金 {_pct(rate_values['housingPersonal'])}　"
            f"单位社保 {_pct(rate_values['socialCompany'])}　"
            f"单位公积金 {_pct(rate_values['housingCompany'])}"
            f"（{'账套自定义' if rates.get('isCustomized') else '默认口径'}）"
        ),
    )

    signature_row = rate_row + 2
    ws.merge_cells(start_row=signature_row, start_column=1, end_row=signature_row, end_column=last_col)
    ws.cell(
        row=signature_row,
        column=1,
        value="制表：______________　　审核：______________　　负责人：______________",
    )

    _style_export_sheet(ws, header_row, total_row, last_col)
    for column, width in enumerate(
        (6, 12, 10, 11, 10, 11, 10, 11, 15, 10, 12, 11, 15, 13, 26), 1
    ):
        ws.column_dimensions[get_column_letter(column)].width = width
    ws.freeze_panes = f"A{first_row}"
    _setup_print(
        ws,
        landscape=True,
        print_area=f"A1:{get_column_letter(last_col)}{signature_row}",
        title_rows=f"1:{header_row}",
    )
    return wb, f"工资表-{month}.xlsx"


def _build_payslip_workbook(
    sheet: Dict[str, Any],
    record: Dict[str, Any],
    department: str,
    prior_tax: Dict[str, Decimal],
) -> tuple[Any, str]:
    from openpyxl import Workbook
    from openpyxl.styles import Alignment, Font
    from openpyxl.utils import get_column_letter

    from core.money_upper import amount_to_chinese_capital

    month = str(sheet["month"])
    base = money(record["base_salary"])
    bonus = money(record["bonus"])
    allowance = money(record["allowance"])
    deduction = money(record["deduction"])
    gross = money(base + bonus + allowance - deduction)
    personal_total = money(record["personal_social_security"])
    p_si = money(record.get("personal_social_insurance") or ZERO)
    p_hf = money(record.get("personal_housing_fund") or ZERO)
    if money(p_si + p_hf) != personal_total:
        p_si, p_hf = personal_total, ZERO
    tax = money(record["personal_tax"])
    ytd = money((prior_tax.get(str(record["employee_id"])) or ZERO) + tax)
    net = money(record["net_salary"])
    company_total = money(record["company_social_security"])
    c_si = money(record.get("company_social_insurance") or ZERO)
    c_hf = money(record.get("company_housing_fund") or ZERO)
    if money(c_si + c_hf) != company_total:
        c_si, c_hf = company_total, ZERO
    cost = money(record["total_cost"])

    items = [
        ("基本工资", base),
        ("奖金", bonus),
        ("补助/津贴", allowance),
        ("考勤扣款", deduction),
        ("应发工资", gross),
        ("个人社保", p_si),
        ("个人公积金", p_hf),
        ("个人所得税", tax),
        ("实发工资", net),
        ("单位社保", c_si),
        ("单位公积金", c_hf),
        ("企业总成本", cost),
        ("本年累计个税", ytd),
    ]

    wb = Workbook()
    ws = wb.active
    ws.title = "工资条"
    ws.merge_cells("A1:B1")
    title = ws.cell(row=1, column=1, value=f"{month} 工资条")
    title.font = Font(size=16, bold=True)
    title.alignment = Alignment(horizontal="center", vertical="center")
    ws.row_dimensions[1].height = 26

    ws.cell(row=2, column=1, value=f"姓名：{record['employee_name']}")
    if department:
        ws.cell(row=2, column=2, value=f"部门：{department}")

    header_row = 4
    ws.cell(row=header_row, column=1, value="项目")
    ws.cell(row=header_row, column=2, value="金额（元）")
    for offset, (label, amount) in enumerate(items, 1):
        row = header_row + offset
        ws.cell(row=row, column=1, value=label)
        cell = ws.cell(row=row, column=2, value=float(amount))
        cell.number_format = "#,##0.00"
    last_item_row = header_row + len(items)

    capital_row = last_item_row + 2
    ws.merge_cells(start_row=capital_row, start_column=1, end_row=capital_row, end_column=2)
    ws.cell(
        row=capital_row,
        column=1,
        value=f"实发合计（大写）：人民币 {amount_to_chinese_capital(net)}",
    ).font = Font(bold=True)

    remark_row = capital_row + 1
    ws.merge_cells(start_row=remark_row, start_column=1, end_row=remark_row, end_column=2)
    ws.cell(row=remark_row, column=1, value=f"说明：{record.get('remark') or '—'}")

    signature_row = remark_row + 2
    ws.merge_cells(start_row=signature_row, start_column=1, end_row=signature_row, end_column=2)
    ws.cell(row=signature_row, column=1, value="员工签收：______________　　日期：______________")

    _style_export_sheet(ws, header_row, last_item_row, 2)
    ws.column_dimensions[get_column_letter(1)].width = 20
    ws.column_dimensions[get_column_letter(2)].width = 18
    _setup_print(
        ws,
        landscape=False,
        print_area=f"A1:B{signature_row}",
        title_rows=f"1:{header_row}",
    )
    return wb, f"工资条-{month}-{record['employee_name']}.xlsx"


async def export_salary_sheet_xlsx(company_id: str, month: str) -> tuple[bytes, str]:
    """导出整月工资表为可打印签字的 xlsx（含合计、大写金额与签字栏）。"""
    sheet, departments, prior_tax, rates, company_name = await _salary_export_context(
        company_id, month
    )
    workbook, filename = _build_salary_sheet_workbook(
        sheet, departments, prior_tax, rates, company_name
    )
    return _xlsx_bytes(workbook), filename


async def export_payslip_xlsx(company_id: str, month: str, record_id: str) -> tuple[bytes, str]:
    """导出单人工资条 xlsx，可直接发给员工签字。"""
    sheet, departments, prior_tax, _rates, _company_name = await _salary_export_context(
        company_id, month
    )
    record = next(
        (item for item in sheet.get("records") or [] if str(item.get("id")) == str(record_id)),
        None,
    )
    if not record:
        raise ValueError("工资条不存在")
    workbook, filename = _build_payslip_workbook(
        sheet,
        record,
        departments.get(str(record["employee_id"]), ""),
        prior_tax,
    )
    return _xlsx_bytes(workbook), filename
