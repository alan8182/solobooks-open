# Copyright (c) 2026 芥子星辰（杭州）智能科技有限公司
# Licensed under the SoloBooks License v2.0.

"""三方平台对账单 Profile 持久化存储（租户私有 + 全网全局沉淀与热修）。

三层优先级：
1. ``builtin_profiles/*.json``（代码仓库内置）
2. ``global_platform_bill_profiles``（管理员审核晋升 / 免发版热修，60s 进程内 TTL 缓存）
3. ``platform_bill_profiles``（租户私有模板，按 company_id 严格隔离）
"""
from __future__ import annotations

import hashlib
import logging
import re
import time
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Tuple

from sqlalchemy import select
from sqlalchemy.exc import OperationalError, ProgrammingError

from db.models import Company, GlobalPlatformBillProfile, PlatformBillProfile
from db.session import session_scope
from services.platform_statement.profiles import (
    ProfileError,
    load_builtin_profiles,
    normalize_text,
    validate_profile_dict,
)

logger = logging.getLogger(__name__)

_GLOBAL_CACHE_TTL_SECONDS = 60.0
_global_cache_expires_at: float = 0.0
_global_cache_data: Optional[Dict[str, Dict[str, Any]]] = None

_LONG_DIGITS_RE = re.compile(r"\d{8,}")
_LEGAL_SUFFIXES = (
    "有限责任公司",
    "股份有限公司",
    "有限公司",
    "工作室",
    "经营部",
)
_INDUSTRY_LEGAL_SUFFIXES = (
    "餐饮管理有限公司",
    "智能科技有限公司",
    "电子商务有限公司",
    "科技有限公司",
    "商贸有限公司",
    "餐饮有限公司",
)


def compute_header_fingerprint(profile_data: Dict[str, Any]) -> str:
    """对 required_headers 归一化排序后计算 SHA-256，用于跨租户聚类发现高频新平台。"""
    match = profile_data.get("match") if isinstance(profile_data, dict) else None
    sheet = match.get("sheet") if isinstance(match, dict) else None
    headers = sheet.get("required_headers") if isinstance(sheet, dict) else None
    if not isinstance(headers, list) or not headers:
        return ""
    normalized = sorted({normalize_text(h) for h in headers if normalize_text(h)})
    if not normalized:
        return ""
    payload = "|".join(normalized).encode("utf-8")
    return hashlib.sha256(payload).hexdigest()[:32]


def _extract_company_tokens(company_name: str) -> List[str]:
    """提取公司全称、去后缀简称与去地域简称，按长度降序返回以便优先命中更完整的词。"""
    raw = str(company_name or "").strip()
    if not raw:
        return []
    tokens = {raw}
    for suffix_group in (_LEGAL_SUFFIXES, _INDUSTRY_LEGAL_SUFFIXES):
        for suffix in sorted(suffix_group, key=len, reverse=True):
            if raw.endswith(suffix) and len(raw) > len(suffix) + 1:
                core = raw[: -len(suffix)].strip()
                if len(core) >= 2:
                    tokens.add(core)
                if len(core) >= 4:
                    tokens.add(core[2:])
                break
    return sorted((t for t in tokens if len(t) >= 2), key=lambda t: (-len(t), t))


def scan_profile_privacy_risks(
    profile_data: Dict[str, Any],
    *,
    company_name: str = "",
) -> List[str]:
    """扫描 Profile JSON 中可能泄露租户私有信息的字段，供晋升审核脱敏。"""
    warnings: List[str] = []
    if not isinstance(profile_data, dict):
        return warnings

    fields_to_check: List[Tuple[str, str]] = []
    label = str(profile_data.get("label") or "").strip()
    if label:
        fields_to_check.append(("平台显示名称 label", label))

    match = profile_data.get("match") or {}
    for kw in match.get("keywords") or []:
        fields_to_check.append(("文件名关键词 match.keywords", str(kw)))

    recon = profile_data.get("reconciliation") or {}
    for kw in recon.get("bank_keywords") or []:
        fields_to_check.append(("银行摘要关键词 bank_keywords", str(kw)))

    company_tokens = _extract_company_tokens(company_name)

    for field_label, val in fields_to_check:
        if _LONG_DIGITS_RE.search(val):
            warnings.append(f"{field_label} 含连续 8 位以上数字「{val}」，疑似商户号或门店编号")
        for token in company_tokens:
            if token in val:
                warnings.append(f"{field_label} 包含提交公司名称「{token}」，建议脱敏后再全网发布")
                break
    return warnings


def invalidate_global_profile_cache() -> None:
    """写操作后立即失效全局模板 TTL 缓存。"""
    global _global_cache_expires_at, _global_cache_data
    _global_cache_expires_at = 0.0
    _global_cache_data = None


async def load_global_profile_map(*, force_refresh: bool = False) -> Dict[str, Dict[str, Any]]:
    """读取全网生效的全局模板映射（60s 进程内 TTL 缓存）。"""
    global _global_cache_expires_at, _global_cache_data
    now = time.monotonic()
    if not force_refresh and _global_cache_data is not None and now < _global_cache_expires_at:
        return {k: dict(v) for k, v in _global_cache_data.items()}

    try:
        async with session_scope() as session:
            rows = (
                await session.execute(
                    select(GlobalPlatformBillProfile).where(
                        GlobalPlatformBillProfile.is_active.is_(True)
                    )
                )
            ).scalars().all()
    except (OperationalError, ProgrammingError):
        return {}

    result: Dict[str, Dict[str, Any]] = {}
    for row in rows:
        if isinstance(row.profile_json, dict):
            result[row.profile_key] = dict(row.profile_json)

    _global_cache_data = result
    _global_cache_expires_at = now + _GLOBAL_CACHE_TTL_SECONDS
    return {k: dict(v) for k, v in result.items()}


async def load_effective_profile_map(company_id: str) -> Dict[str, Dict[str, Any]]:
    """合并 global（全网生效）与当前租户的私有模板（租户同名覆盖 global）。

    已晋升为全局标准模板的旧租户记录仍保留在映射中，以保证历史凭证反查不断裂，
    但会附加 ``_promoted_legacy=True`` 标记，让新上传账单优先匹配标准全局模板。
    """
    merged = await load_global_profile_map()
    cid = str(company_id or "").strip()
    if not cid:
        return merged
    try:
        async with session_scope() as session:
            rows = (
                await session.execute(
                    select(PlatformBillProfile).where(
                        PlatformBillProfile.company_id == cid,
                        PlatformBillProfile.is_active.is_(True),
                    )
                )
            ).scalars().all()
    except (OperationalError, ProgrammingError):
        return merged

    for row in rows:
        if isinstance(row.profile_json, dict):
            prof = dict(row.profile_json)
            if row.promotion_status == "promoted" and row.promoted_global_key and row.promoted_global_key != row.profile_key:
                prof["_promoted_legacy"] = True
            merged[row.profile_key] = prof
    return merged


async def load_company_profile_map(company_id: str) -> Dict[str, Dict[str, Any]]:
    """兼容入口：返回对当前公司生效的全部动态模板（global + 当前租户私有）。"""
    return await load_effective_profile_map(company_id)


async def record_profile_usage(company_id: str, profile_key: str) -> None:
    """在平台账单实际成功导入入账后递增使用次数，自动将高质量租户模板推入候选池。"""
    cid = str(company_id or "").strip()
    key = str(profile_key or "").strip().lower()
    if not cid or not key:
        return
    try:
        async with session_scope() as session:
            row: Optional[PlatformBillProfile] = (
                await session.execute(
                    select(PlatformBillProfile).where(
                        PlatformBillProfile.company_id == cid,
                        PlatformBillProfile.profile_key == key,
                    )
                )
            ).scalars().first()
            if row is None:
                return
            row.import_success_count = int(row.import_success_count or 0) + 1
            row.last_used_at = datetime.now(timezone.utc)
            if not row.header_fingerprint and isinstance(row.profile_json, dict):
                row.header_fingerprint = compute_header_fingerprint(row.profile_json)
            if row.promotion_status == "private":
                row.promotion_status = "candidate"
            await session.flush()
    except (OperationalError, ProgrammingError):
        logger.debug("skip record_profile_usage for %s/%s (table not ready)", cid, key)


async def list_company_profiles(
    company_id: str,
    *,
    include_builtin: bool = True,
) -> List[Dict[str, Any]]:
    """列出租户可见的模板（include_builtin=True 时含 builtin + global）。"""
    items: List[Dict[str, Any]] = []
    if include_builtin:
        builtins = load_builtin_profiles()
        globals_map = await load_global_profile_map()
        combined_official = {**builtins, **globals_map}
        for key, prof in combined_official.items():
            origin = "global" if key in globals_map else "builtin"
            items.append({
                "key": key,
                "profileKey": key,
                "label": str(prof.get("label") or key),
                "version": int(prof.get("version") or 1),
                "scope": origin,
                "editable": False,
                "isActive": True,
                "profile": dict(prof),
            })

    cid = str(company_id or "").strip()
    if cid:
        try:
            async with session_scope() as session:
                rows = (
                    await session.execute(
                        select(PlatformBillProfile)
                        .where(PlatformBillProfile.company_id == cid)
                        .order_by(PlatformBillProfile.updated_at.desc())
                    )
                ).scalars().all()
            for row in rows:
                items.append({
                    "id": row.id,
                    "key": row.profile_key,
                    "profileKey": row.profile_key,
                    "label": row.label,
                    "version": row.version,
                    "scope": "tenant",
                    "editable": True,
                    "isActive": bool(row.is_active),
                    "importSuccessCount": int(row.import_success_count or 0),
                    "promotionStatus": row.promotion_status or "private",
                    "promotedGlobalKey": row.promoted_global_key or "",
                    "createdBy": row.created_by,
                    "updatedAt": row.updated_at.isoformat() if row.updated_at else "",
                    "profile": dict(row.profile_json) if isinstance(row.profile_json, dict) else {},
                })
        except (OperationalError, ProgrammingError):
            logger.debug("platform_bill_profiles table not ready for company %s", cid)
    return items


async def upsert_company_profile(
    company_id: str,
    user_id: str,
    profile_data: Dict[str, Any],
) -> Dict[str, Any]:
    """校验并保存/更新租户级平台模板。"""
    validated = validate_profile_dict(profile_data)
    key = validated["key"]
    if key in load_builtin_profiles():
        raise ProfileError(f"「{key}」为系统内置模板标识，请更换一个自定义标识（如 {key}_custom）")
    fingerprint = compute_header_fingerprint(validated)

    async with session_scope() as session:
        existing: Optional[PlatformBillProfile] = (
            await session.execute(
                select(PlatformBillProfile).where(
                    PlatformBillProfile.company_id == company_id,
                    PlatformBillProfile.profile_key == key,
                )
            )
        ).scalars().first()
        if existing is not None:
            existing.label = validated["label"]
            existing.version = int(existing.version or 1) + 1
            validated["version"] = existing.version
            existing.profile_json = validated
            existing.header_fingerprint = fingerprint
            existing.is_active = True
            row = existing
        else:
            row = PlatformBillProfile(
                company_id=company_id,
                profile_key=key,
                label=validated["label"],
                version=validated["version"],
                profile_json=validated,
                header_fingerprint=fingerprint,
                is_active=True,
                promotion_status="private",
                created_by=user_id,
            )
            session.add(row)
        await session.flush()
        return {
            "id": row.id,
            "key": row.profile_key,
            "profileKey": row.profile_key,
            "label": row.label,
            "version": row.version,
            "scope": "tenant",
            "editable": True,
            "isActive": bool(row.is_active),
            "headerFingerprint": row.header_fingerprint,
            "profile": dict(row.profile_json),
        }


async def delete_company_profile(company_id: str, profile_key: str) -> bool:
    """删除租户自定义模板；不允许删除内置模板。"""
    key = str(profile_key or "").strip().lower()
    if key in load_builtin_profiles():
        raise ProfileError("系统内置模板不支持删除")
    async with session_scope() as session:
        existing = (
            await session.execute(
                select(PlatformBillProfile).where(
                    PlatformBillProfile.company_id == company_id,
                    PlatformBillProfile.profile_key == key,
                )
            )
        ).scalars().first()
        if existing is None:
            return False
        await session.delete(existing)
        await session.flush()
        return True


# ---------------------------------------------------------------------------
# P2 平台管理员：候选聚合、脱敏晋升、全局热修与导出
# ---------------------------------------------------------------------------


async def list_promotion_candidates(
    *,
    include_all: bool = False,
) -> List[Dict[str, Any]]:
    """按 header_fingerprint 聚合租户自定义模板候选，供管理后台审核沉淀。"""
    try:
        async with session_scope() as session:
            stmt = select(PlatformBillProfile).where(PlatformBillProfile.is_active.is_(True))
            if not include_all:
                stmt = stmt.where(PlatformBillProfile.promotion_status.in_(("candidate", "private")))
            rows = (
                await session.execute(
                    stmt.order_by(
                        PlatformBillProfile.import_success_count.desc(),
                        PlatformBillProfile.updated_at.desc(),
                    )
                )
            ).scalars().all()

            company_ids = {r.company_id for r in rows}
            company_names: Dict[str, str] = {}
            if company_ids:
                comp_rows = (
                    await session.execute(
                        select(Company.company_id, Company.payload).where(
                            Company.company_id.in_(company_ids)
                        )
                    )
                ).all()
                company_names = {
                    str(cid): str((payload or {}).get("name") or (payload or {}).get("companyName") or "")
                    for cid, payload in comp_rows
                }

            global_rows = (
                await session.execute(select(GlobalPlatformBillProfile))
            ).scalars().all()
            global_by_fp = {
                r.header_fingerprint: r.profile_key
                for r in global_rows
                if r.header_fingerprint and r.is_active
            }
    except (OperationalError, ProgrammingError):
        return []

    clusters: Dict[str, Dict[str, Any]] = {}
    for row in rows:
        if not include_all and int(row.import_success_count or 0) < 1 and row.promotion_status != "candidate":
            continue
        prof = dict(row.profile_json) if isinstance(row.profile_json, dict) else {}
        fp = row.header_fingerprint or compute_header_fingerprint(prof) or f"id:{row.id}"
        comp_name = company_names.get(row.company_id, "")
        warnings = scan_profile_privacy_risks(prof, company_name=comp_name)

        entry = {
            "id": row.id,
            "companyId": row.company_id,
            "companyName": comp_name,
            "profileKey": row.profile_key,
            "label": row.label,
            "version": int(row.version or 1),
            "importSuccessCount": int(row.import_success_count or 0),
            "lastUsedAt": row.last_used_at.isoformat() if row.last_used_at else "",
            "promotionStatus": row.promotion_status or "private",
            "promotedGlobalKey": row.promoted_global_key or "",
            "sanitizeWarnings": warnings,
            "profile": prof,
        }

        cluster = clusters.get(fp)
        if cluster is None:
            clusters[fp] = {
                "headerFingerprint": fp,
                "existingGlobalKey": global_by_fp.get(fp, ""),
                "representative": entry,
                "tenantCount": 1,
                "companyIds": {row.company_id},
                "totalImportCount": entry["importSuccessCount"],
                "items": [entry],
            }
        else:
            cluster["companyIds"].add(row.company_id)
            cluster["tenantCount"] = len(cluster["companyIds"])
            cluster["totalImportCount"] += entry["importSuccessCount"]
            cluster["items"].append(entry)

    result: List[Dict[str, Any]] = []
    for cluster in clusters.values():
        cluster.pop("companyIds", None)
        result.append(cluster)

    result.sort(
        key=lambda c: (c["tenantCount"], c["totalImportCount"]),
        reverse=True,
    )
    return result


async def list_global_profiles() -> Dict[str, List[Dict[str, Any]]]:
    """列出全部内置模板与数据库全局生效/停用模板（供管理后台查看与热修）。"""
    builtin_items = [
        {
            "profileKey": key,
            "label": str(prof.get("label") or key),
            "version": int(prof.get("version") or 1),
            "scope": "builtin",
            "isActive": True,
            "headerFingerprint": compute_header_fingerprint(prof),
            "profile": dict(prof),
        }
        for key, prof in load_builtin_profiles().items()
    ]

    global_items: List[Dict[str, Any]] = []
    try:
        async with session_scope() as session:
            rows = (
                await session.execute(
                    select(GlobalPlatformBillProfile).order_by(
                        GlobalPlatformBillProfile.updated_at.desc()
                    )
                )
            ).scalars().all()
        for row in rows:
            global_items.append({
                "id": row.id,
                "profileKey": row.profile_key,
                "label": row.label,
                "version": int(row.version or 1),
                "scope": "global",
                "isActive": bool(row.is_active),
                "sourceOrigin": row.source_origin or "promoted",
                "promotedFromProfileId": row.promoted_from_profile_id or "",
                "promotedBy": row.promoted_by or "",
                "headerFingerprint": row.header_fingerprint or "",
                "updatedAt": row.updated_at.isoformat() if row.updated_at else "",
                "profile": dict(row.profile_json) if isinstance(row.profile_json, dict) else {},
            })
    except (OperationalError, ProgrammingError):
        pass

    return {"builtin": builtin_items, "global": global_items}


async def upsert_global_profile(
    admin_user_id: str,
    profile_data: Dict[str, Any],
    *,
    source_origin: str = "hotfix",
    promoted_from_profile_id: str = "",
) -> Dict[str, Any]:
    """新建或热修全网生效的全局平台模板（允许覆盖同名 builtin 模板用于紧急热修）。"""
    validated = validate_profile_dict(profile_data, allow_reserved=False)
    key = validated["key"]
    fp = compute_header_fingerprint(validated)

    async with session_scope() as session:
        existing: Optional[GlobalPlatformBillProfile] = (
            await session.execute(
                select(GlobalPlatformBillProfile).where(
                    GlobalPlatformBillProfile.profile_key == key
                )
            )
        ).scalars().first()
        if existing is not None:
            existing.label = validated["label"]
            existing.version = int(existing.version or 1) + 1
            validated["version"] = existing.version
            existing.profile_json = validated
            existing.header_fingerprint = fp
            existing.is_active = True
            existing.source_origin = source_origin
            if promoted_from_profile_id:
                existing.promoted_from_profile_id = promoted_from_profile_id
            existing.promoted_by = admin_user_id
            row = existing
        else:
            row = GlobalPlatformBillProfile(
                profile_key=key,
                label=validated["label"],
                version=validated["version"],
                profile_json=validated,
                header_fingerprint=fp,
                is_active=True,
                source_origin=source_origin,
                promoted_from_profile_id=promoted_from_profile_id,
                promoted_by=admin_user_id,
            )
            session.add(row)
        await session.flush()
        payload = {
            "id": row.id,
            "profileKey": row.profile_key,
            "label": row.label,
            "version": int(row.version or 1),
            "scope": "global",
            "isActive": bool(row.is_active),
            "sourceOrigin": row.source_origin,
            "headerFingerprint": row.header_fingerprint,
            "profile": dict(row.profile_json),
        }

    invalidate_global_profile_cache()
    return payload


async def promote_tenant_profile(
    tenant_profile_id: str,
    admin_user_id: str,
    *,
    override_profile: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """将租户候选模板脱敏晋升为全网生效的全局模板。

    不删除原租户记录，仅将其（及同指纹的其它候选租户记录）标记为 ``promoted``，
    确保原租户历史凭证不断裂，新上传账单自动收口到标准全局模板。
    """
    async with session_scope() as session:
        tenant_row: Optional[PlatformBillProfile] = await session.get(
            PlatformBillProfile, tenant_profile_id
        )
        if tenant_row is None:
            raise ProfileError(f"未找到租户候选模板：{tenant_profile_id}")
        raw_profile = dict(override_profile) if isinstance(override_profile, dict) else dict(tenant_row.profile_json or {})
        tenant_fp = tenant_row.header_fingerprint or compute_header_fingerprint(raw_profile)

    saved_global = await upsert_global_profile(
        admin_user_id,
        raw_profile,
        source_origin="promoted",
        promoted_from_profile_id=tenant_profile_id,
    )
    global_key = saved_global["profileKey"]

    async with session_scope() as session:
        # 标记源租户及同表头指纹的其它候选租户为已晋升（保留历史可读性）
        stmt = select(PlatformBillProfile).where(PlatformBillProfile.id == tenant_profile_id)
        if tenant_fp:
            stmt = select(PlatformBillProfile).where(
                (PlatformBillProfile.id == tenant_profile_id)
                | (
                    (PlatformBillProfile.header_fingerprint == tenant_fp)
                    & (PlatformBillProfile.promotion_status.in_(("candidate", "private")))
                )
            )
        matched_rows = (await session.execute(stmt)).scalars().all()
        for r in matched_rows:
            r.promotion_status = "promoted"
            r.promoted_global_key = global_key
        await session.flush()

    return saved_global


async def reject_tenant_profile(tenant_profile_id: str) -> Dict[str, Any]:
    """标记租户候选为忽略（不影响该租户自身继续使用该模板）。"""
    async with session_scope() as session:
        row: Optional[PlatformBillProfile] = await session.get(
            PlatformBillProfile, tenant_profile_id
        )
        if row is None:
            raise ProfileError(f"未找到租户候选模板：{tenant_profile_id}")
        row.promotion_status = "rejected"
        await session.flush()
        return {
            "id": row.id,
            "profileKey": row.profile_key,
            "promotionStatus": row.promotion_status,
        }


async def toggle_global_profile(profile_key: str, *, is_active: bool) -> Dict[str, Any]:
    """启停全局模板。"""
    key = str(profile_key or "").strip().lower()
    async with session_scope() as session:
        row: Optional[GlobalPlatformBillProfile] = (
            await session.execute(
                select(GlobalPlatformBillProfile).where(
                    GlobalPlatformBillProfile.profile_key == key
                )
            )
        ).scalars().first()
        if row is None:
            raise ProfileError(f"未找到全局模板：{key}")
        row.is_active = bool(is_active)
        await session.flush()
        payload = {
            "id": row.id,
            "profileKey": row.profile_key,
            "label": row.label,
            "isActive": bool(row.is_active),
        }
    invalidate_global_profile_cache()
    return payload
