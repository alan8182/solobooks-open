# Copyright (c) 2026 芥子星辰（杭州）智能科技有限公司
# Licensed under the SoloBooks License v2.0.

"""三方平台账单适配器注册表。

微信/支付宝使用专用适配器（含自有资金账单/待确认项协议）；其他通用收单/聚合
结算平台只需要在 ``services/platform_statement/builtin_profiles/`` 下新增一份
声明式 Profile JSON，或在租户级 ``platform_bill_profiles`` 表中保存自定义模板，
即可自动接入解析、导入、银行对账与发票工作台全链路。
"""
from __future__ import annotations

import asyncio
from dataclasses import dataclass
from typing import Any, Awaitable, Callable, Dict, List, Optional

from services.alipay_bill_service import (
    import_alipay_bill,
    import_alipay_bill_summary,
    list_alipay_bill_records,
    parse_alipay_bill,
)
from services.platform_bill_common import (
    ALIPAY_CLEARING_CODE,
    SETTLEMENT_SOURCES,
    WECHAT_CLEARING_CODE,
)
from services.platform_statement.bill_adapter import (
    import_statement_bill,
    import_statement_summary,
    list_statement_bill_records,
    parse_statement_bill,
    statement_platform,
)
from services.platform_statement.profile_store import load_company_profile_map, record_profile_usage
from services.platform_statement.profiles import merge_profiles
from services.wechat_bill_service import (
    import_wechat_bill,
    import_wechat_bill_summary,
    list_wechat_bill_records,
    parse_wechat_bill,
)

_DETAIL_IMPORT = Callable[..., Awaitable[Dict[str, Any]]]
_SUMMARY_IMPORT = Callable[..., Awaitable[Dict[str, Any]]]
_RECORDS_LIST = Callable[[str, str], Awaitable[Dict[str, Any]]]


@dataclass(frozen=True)
class PlatformBillAdapter:
    """一个平台的账单能力与元数据集合；平台差异全部收敛在适配器内。"""

    key: str
    label: str
    source: str
    settlement_source: str
    clearing_code: str
    clearing_name: str
    bank_keywords: tuple[str, ...]
    supports_partner_detail: bool
    content_markers: tuple[str, ...]
    parse: Callable[..., Awaitable[Dict[str, Any]]]
    import_detail: _DETAIL_IMPORT
    import_summary: _SUMMARY_IMPORT
    list_records: _RECORDS_LIST
    supports_summary: bool = True
    order_field: str = "platform_order_no"

    def to_meta(self) -> Dict[str, Any]:
        return {
            "key": self.key,
            "label": self.label,
            "source": self.source,
            "settlementSource": self.settlement_source,
            "clearingCode": self.clearing_code,
            "clearingName": self.clearing_name,
            "bankKeywords": list(self.bank_keywords),
            "supportsPartnerDetail": self.supports_partner_detail,
            "supportsSummary": self.supports_summary,
            "orderField": self.order_field,
        }


async def _parse_wechat(content: bytes, company_id: str = "", filename: str = "") -> Dict[str, Any]:
    result = await parse_wechat_bill(content, company_id=company_id)
    return {**result, "platform": "wechat"}


async def _parse_alipay(content: bytes, company_id: str = "", filename: str = "") -> Dict[str, Any]:
    return await parse_alipay_bill(content, company_id=company_id)


async def _list_wechat(company_id: str, month: str) -> Dict[str, Any]:
    result = await list_wechat_bill_records(company_id, month)
    return {
        **result,
        "platform": "wechat",
        "items": [{**item, "platform": "wechat"} for item in result.get("items") or []],
    }


def _build_statement_adapter(
    platform_key: str,
    profile: Dict[str, Any],
    *,
    extra_profiles: Optional[Dict[str, Dict[str, Any]]] = None,
) -> PlatformBillAdapter:
    meta = statement_platform(platform_key, extra_profiles=extra_profiles)
    match_keywords = tuple(
        str(k).strip()
        for k in ((profile.get("match") or {}).get("keywords") or ())
        if str(k).strip()
    )

    async def _parse(content: bytes, company_id: str = "", filename: str = "") -> Dict[str, Any]:
        return await parse_statement_bill(
            platform_key,
            content,
            company_id=company_id,
            filename=filename,
            extra_profiles=extra_profiles,
        )

    async def _import_detail(company_id: str, user_id: str, rows, **kwargs) -> Dict[str, Any]:
        return await import_statement_bill(
            platform_key,
            company_id,
            user_id,
            rows,
            extra_profiles=extra_profiles,
            **kwargs,
        )

    async def _import_summary(company_id: str, user_id: str, summary, **kwargs) -> Dict[str, Any]:
        return await import_statement_summary(
            platform_key,
            company_id,
            user_id,
            summary,
            extra_profiles=extra_profiles,
            **kwargs,
        )

    async def _list(company_id: str, month: str) -> Dict[str, Any]:
        result = await list_statement_bill_records(
            platform_key, company_id, month, extra_profiles=extra_profiles
        )
        return {
            **result,
            "platform": platform_key,
            "items": [{**item, "platform": platform_key} for item in result.get("items") or []],
        }

    return PlatformBillAdapter(
        key=platform_key,
        label=str(meta["label"]),
        source=str(meta["source"]),
        settlement_source=str(meta["settlement_source"]),
        clearing_code=str(meta["settlement_code"]),
        clearing_name=str(meta["settlement_name"]),
        bank_keywords=tuple(meta["bank_keywords"]),
        supports_partner_detail=bool(meta["supports_partner_detail"]),
        content_markers=match_keywords,
        parse=_parse,
        import_detail=_import_detail,
        import_summary=_import_summary,
        list_records=_list,
        supports_summary=True,
        order_field="platform_order_no",
    )


_BUILTIN_ADAPTERS: Dict[str, PlatformBillAdapter] = {
    "wechat": PlatformBillAdapter(
        key="wechat",
        label="微信支付",
        source="wechat_bill",
        settlement_source="wechat_settlement",
        clearing_code=WECHAT_CLEARING_CODE,
        clearing_name="微信支付待结算",
        bank_keywords=("微信", "财付通", "WeChat", "Tenpay"),
        supports_partner_detail=False,
        content_markers=("微信订单号", "总交易单数"),
        parse=_parse_wechat,
        import_detail=import_wechat_bill,
        import_summary=import_wechat_bill_summary,
        list_records=_list_wechat,
        supports_summary=True,
        order_field="wechat_order_no",
    ),
    "alipay": PlatformBillAdapter(
        key="alipay",
        label="支付宝",
        source="alipay_bill",
        settlement_source="alipay_settlement",
        clearing_code=ALIPAY_CLEARING_CODE,
        clearing_name="支付宝待结算",
        bank_keywords=("支付宝", "蚂蚁金服", "Alipay"),
        supports_partner_detail=False,
        content_markers=("支付宝交易号", "支付宝业务明细", "支付宝账务明细", "账务流水号,业务流水号"),
        parse=_parse_alipay,
        import_detail=import_alipay_bill,
        import_summary=import_alipay_bill_summary,
        list_records=list_alipay_bill_records,
        supports_summary=True,
        order_field="platform_order_no",
    ),
}


def _get_adapters(
    extra_profiles: Optional[Dict[str, Dict[str, Any]]] = None,
) -> Dict[str, PlatformBillAdapter]:
    """返回完整平台适配器映射：内置专用适配器 + builtin_profiles + 租户自定义 Profile。"""
    adapters = dict(_BUILTIN_ADAPTERS)
    for key, profile in merge_profiles(extra_profiles).items():
        if key not in adapters:
            adapters[key] = _build_statement_adapter(
                key, profile, extra_profiles=extra_profiles
            )
    return adapters


# 兼容旧引用；内部代码统一走 _get_adapters() / list_platform_metas() 以支持动态 Profile。
PLATFORM_LABELS: Dict[str, str] = {
    key: adapter.label for key, adapter in _get_adapters().items()
}


def list_platform_metas(
    extra_profiles: Optional[Dict[str, Dict[str, Any]]] = None,
) -> List[Dict[str, Any]]:
    return [adapter.to_meta() for adapter in _get_adapters(extra_profiles).values()]


async def list_platform_metas_async(company_id: str = "") -> List[Dict[str, Any]]:
    extra = await load_company_profile_map(company_id)
    return list_platform_metas(extra)


def get_platform_meta(
    key: str,
    extra_profiles: Optional[Dict[str, Dict[str, Any]]] = None,
) -> Optional[Dict[str, Any]]:
    adapter = _get_adapters(extra_profiles).get(str(key or "").strip())
    return adapter.to_meta() if adapter else None


async def get_platform_meta_async(key: str, company_id: str = "") -> Optional[Dict[str, Any]]:
    extra = await load_company_profile_map(company_id)
    return get_platform_meta(key, extra)


def get_platform_by_source(
    source: str,
    extra_profiles: Optional[Dict[str, Dict[str, Any]]] = None,
) -> Optional[Dict[str, Any]]:
    target = str(source or "").strip()
    if not target:
        return None
    for adapter in _get_adapters(extra_profiles).values():
        if adapter.source == target or adapter.settlement_source == target:
            return adapter.to_meta()
    return None


def is_platform_bill_source(
    source: str,
    extra_profiles: Optional[Dict[str, Dict[str, Any]]] = None,
) -> bool:
    target = str(source or "").strip()
    if not target:
        return False
    if any(adapter.source == target for adapter in _get_adapters(extra_profiles).values()):
        return True
    # 租户自定义模板生成的来源统一以 _bill 结尾（且不在发票/银行等非平台来源内）
    return target.endswith("_bill") and target not in {"bank_bill"}


def is_platform_settlement_source(
    source: str,
    extra_profiles: Optional[Dict[str, Dict[str, Any]]] = None,
) -> bool:
    target = str(source or "").strip()
    if not target:
        return False
    if target in SETTLEMENT_SOURCES:
        return True
    if any(adapter.settlement_source == target for adapter in _get_adapters(extra_profiles).values()):
        return True
    # 租户自定义模板生成的净额结算凭证来源统一为 <key>_settlement
    return target.endswith("_settlement")


def get_platform_bank_rules(
    extra_profiles: Optional[Dict[str, Dict[str, Any]]] = None,
) -> List[Dict[str, Any]]:
    """导出供银行快捷规则、候选匹配和净额结算复用的平台银行对账元数据。"""
    rules: List[Dict[str, Any]] = []
    for adapter in _get_adapters(extra_profiles).values():
        is_legacy_wallet = adapter.key in ("wechat", "alipay")
        category = f"{adapter.label}结算" if is_legacy_wallet else "其他平台结算"
        rules.append({
            "key": adapter.key,
            "label": adapter.label,
            "source": adapter.source,
            "settlementSource": adapter.settlement_source,
            "clearingCode": adapter.clearing_code,
            "clearingName": adapter.clearing_name,
            "bankKeywords": list(adapter.bank_keywords),
            "orderField": adapter.order_field,
            "rule": f"{adapter.key}_withdrawal",
            "category": category,
            "titlePrefix": f"{adapter.label}提现到账" if is_legacy_wallet else f"{adapter.label}结算到账",
            "settlementTitlePrefix": f"{adapter.label}净额结算",
        })
    return rules


async def get_platform_bank_rules_async(company_id: str = "") -> List[Dict[str, Any]]:
    extra = await load_company_profile_map(company_id)
    return get_platform_bank_rules(extra)


def detect_platform(
    content: bytes,
    filename: str = "",
    *,
    extra_profiles: Optional[Dict[str, Dict[str, Any]]] = None,
) -> str:
    """按文件内容识别平台；识别不了返回空串，由调用方报 422。

    先匹配微信/支付宝等文本 marker（兼容 CSV），未命中时再走通用对账单
    模板匹配（支持 xlsx 等二进制文件，如汇来米及租户自定义平台）。
    """
    adapters = _get_adapters(extra_profiles)
    sample = content[:65536]
    for encoding in ("utf-8-sig", "gb18030"):
        try:
            text = sample.decode(encoding)
        except UnicodeDecodeError:
            continue
        for key, adapter in adapters.items():
            if adapter.content_markers and any(marker in text for marker in adapter.content_markers):
                return key
    return _detect_statement_platform(content, filename, adapters, extra_profiles=extra_profiles)


async def detect_platform_async(
    content: bytes,
    filename: str = "",
    *,
    company_id: str = "",
) -> str:
    extra = await load_company_profile_map(company_id)
    return detect_platform(content, filename, extra_profiles=extra)


def _detect_statement_platform(
    content: bytes,
    filename: str,
    adapters: Optional[Dict[str, PlatformBillAdapter]] = None,
    *,
    extra_profiles: Optional[Dict[str, Dict[str, Any]]] = None,
) -> str:
    from services.platform_statement.profiles import ProfileError, match_profile
    from services.platform_statement.reader import (
        SUPPORTED_EXTENSIONS,
        StatementReadError,
        file_extension,
        read_tabular,
    )

    guessed = filename if file_extension(filename or "") in SUPPORTED_EXTENSIONS else (
        "statement.xlsx" if content[:2] == b"PK" else "statement.csv"
    )
    try:
        sheets = read_tabular(content, guessed)
        matched = match_profile(sheets, filename or guessed, extra_profiles=extra_profiles)
    except (StatementReadError, ProfileError):
        return ""
    active_adapters = adapters if adapters is not None else _get_adapters(extra_profiles)
    if matched and matched[0] in active_adapters:
        return matched[0]
    return ""


def _adapter(
    platform: str,
    extra_profiles: Optional[Dict[str, Dict[str, Any]]] = None,
) -> PlatformBillAdapter:
    adapter = _get_adapters(extra_profiles).get(platform)
    if adapter is None:
        raise ValueError(f"暂不支持的平台：{platform}")
    return adapter


async def parse_platform_bill(
    platform: str, content: bytes, company_id: str = "", filename: str = "",
) -> Dict[str, Any]:
    extra = await load_company_profile_map(company_id)
    adapter = _adapter(platform, extra)
    result = await adapter.parse(content, company_id=company_id, filename=filename)
    return {
        **result,
        "platformLabel": adapter.label,
        "supportsPartnerDetail": adapter.supports_partner_detail,
    }


async def import_platform_bill(
    platform: str,
    company_id: str,
    user_id: str,
    *,
    import_mode: str,
    rows: List[Dict[str, Any]],
    summary: Dict[str, Any] | None,
    occur_date: str = "",
    allow_backfill: bool = False,
    backfill_reason: str | None = None,
) -> Dict[str, Any]:
    extra = await load_company_profile_map(company_id)
    adapter = _adapter(platform, extra)
    if import_mode == "summary" and summary:
        result = await adapter.import_summary(
            company_id, user_id, summary,
            occur_date=occur_date,
            allow_backfill=allow_backfill, backfill_reason=backfill_reason,
        )
    else:
        result = await adapter.import_detail(
            company_id, user_id, rows,
            allow_backfill=allow_backfill, backfill_reason=backfill_reason,
        )
    if int(result.get("imported") or 0) > 0:
        await record_profile_usage(company_id, platform)
    return result


async def list_platform_bill_records(company_id: str, month: str, platform: str = "") -> Dict[str, Any]:
    extra = await load_company_profile_map(company_id)
    if platform:
        return await _adapter(platform, extra).list_records(company_id, month)

    adapters = _get_adapters(extra)
    results = await asyncio.gather(*(adapter.list_records(company_id, month) for adapter in adapters.values()))
    items = [item for result in results for item in result.get("items") or []]
    items.sort(key=lambda item: (str(item.get("date") or ""), str(item.get("orderNo") or "")))
    summary = {
        "total": len(items),
        "totalOrderAmount": float(sum(result["summary"].get("totalOrderAmount", 0) for result in results)),
        "totalFee": float(sum(result["summary"].get("totalFee", 0) for result in results)),
        "totalSettled": float(sum(result["summary"].get("totalSettled", 0) for result in results)),
        "totalSubsidy": float(sum(result["summary"].get("totalSubsidy", 0) for result in results)),
    }
    return {"month": month, "platform": "", "items": items, "summary": summary}
