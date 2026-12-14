# Copyright (c) 2026 芥子星辰（杭州）智能科技有限公司
# Licensed under the SoloBooks License v2.0.

"""期初健康基线（Opening Health Baseline）适配器。

在期初余额过账落库时，复用 ``health_scan_service.run_health_scan(mode="balance", use_ai=False)``
的确定性规则引擎，对导入的历史期初余额做一次轻量、非阻断的基线快照：

1. 隔离启用前历史风险，清晰界定「启用前历史余额」与「启用后梭罗记账期间」的责任边界；
2. 提前向老板/会计揭示历史遗留挂账或涉税隐患，并给出启用后的合规消化路径；
3. 严禁修改任何期初数字，也严禁因基线计算异常阻断期初保存。
"""
from __future__ import annotations

from datetime import datetime, timezone
from decimal import Decimal
import json
import re
from typing import Any

from core.money import ZERO, money, money_text
from services.health_scan_service import DIMENSION_DEFS, run_health_scan

BASELINE_SCHEMA_VERSION = "1.0"
BASELINE_ENGINE_VERSION = "PAIN-V2-OPENING"

BASELINE_DISCLAIMER = (
    "本基线报告基于本次导入的期初余额快照自动生成，仅客观记录启用梭罗记账前的历史账面状态，"
    "用于厘清历史遗留事项与后续记账边界。期初数据应忠实承接原账面余额，切勿为追求高分擅自篡改期初数；"
    "相关事项请在启用后的正常记账期间按合规路径逐步消化。"
)

# 新设纯净公司跳过基线的允许科目集合（仅银行存款 + 实收资本）
_MINIMAL_NEW_COMPANY_CODES = frozenset({"1002", "3001"})

# 期初场景不适用或需特殊处理的规则
_PRUNED_RULES = frozenset({"R-04"})  # 试算平衡已由 save_opening_balances 强校验保障


def _fmt_yuan(amount: Decimal) -> str:
    return f"¥{amount:,.2f}"


def _map_company_profile(
    company_payload: dict[str, Any] | None,
    start_period: str,
) -> dict[str, str]:
    """将 SoloBooks Company.payload 映射为 health_scan_service 认可的 profile 口径。"""
    payload = company_payload or {}

    raw_type = str(
        payload.get("type")
        or payload.get("entityType")
        or payload.get("companyType")
        or ""
    ).strip()
    lower_type = raw_type.lower()
    if "个体" in raw_type or lower_type in ("individual", "sole_trader"):
        company_type = "INDIVIDUAL"
    elif "个人独资" in raw_type or "个独" in raw_type or lower_type in ("sole_proprietor", "sole"):
        company_type = "SOLE_PROPRIETOR"
    elif "一人" in raw_type or lower_type in ("opc", "one_person", "one_person_ltd"):
        company_type = "OPC"
    elif "有限" in raw_type or lower_type in ("ltd", "llc", "limited", "company"):
        company_type = "LTD"
    else:
        company_type = "UNKNOWN"

    raw_vat = str(payload.get("taxpayerType") or payload.get("vatType") or "").strip().lower()
    if raw_vat in ("general", "general_taxpayer", "一般纳税人"):
        vat_type = "GENERAL"
    else:
        # SoloBooks 默认小规模纳税人
        vat_type = "SMALL_SCALE"

    raw_std = str(payload.get("accountingStandard") or "").strip().lower()
    if raw_std in ("enterprise", "cas", "企业会计准则"):
        accounting_standard = "ENTERPRISE"
    else:
        accounting_standard = "SMALL_ENTERPRISE"

    return {
        "companyType": company_type,
        "accountingStandard": accounting_standard,
        "vatType": vat_type,
        "period": start_period,
    }


def _aggregate_opening_rows(
    items: list[dict[str, Any]],
    ytd_items: list[dict[str, Any]] | None,
    account_map: dict[str, Any] | None = None,
) -> tuple[list[dict[str, Any]], set[str], bool]:
    """按科目编码汇总期初资产负债行与损益本年累计行。

    ``health_scan_service._normalize_rows`` 禁止重复科目编码（期初导入按客商或银行账户
    拆分时同一科目会出现多行）以及父子科目编码同时出现，因此必须在适配层先行归集。

    返回 ``(rows, nonzero_balance_codes, has_nonzero_ytd)``。
    """
    buckets: dict[str, dict[str, Any]] = {}
    nonzero_balance_codes: set[str] = set()
    has_nonzero_ytd = False

    def _resolve_name(code: str, raw_name: str) -> str:
        if raw_name:
            return raw_name
        if account_map and code in account_map:
            acc = account_map[code]
            return str(getattr(acc, "name", "") or "")
        return ""

    for item in items or []:
        code = str(item.get("account_code") or "").strip()
        if not code:
            continue
        name = _resolve_name(code, str(item.get("account_name") or "").strip())
        d = money(item.get("debit_balance") or ZERO)
        c = money(item.get("credit_balance") or ZERO)
        if d == ZERO and c == ZERO:
            continue
        nonzero_balance_codes.add(code)
        entry = buckets.setdefault(
            code,
            {"account_code": code, "account_name": name, "debit": ZERO, "credit": ZERO, "ytd_debit": ZERO, "ytd_credit": ZERO},
        )
        if not entry["account_name"] and name:
            entry["account_name"] = name
        entry["debit"] += d
        entry["credit"] += c

    for yi in ytd_items or []:
        code = str(yi.get("account_code") or "").strip()
        if not code or code in ("3103", "3104006"):
            continue
        name = _resolve_name(code, str(yi.get("account_name") or "").strip())
        d = money(yi.get("debit_balance") or ZERO)
        c = money(yi.get("credit_balance") or ZERO)
        if d == ZERO and c == ZERO:
            continue
        has_nonzero_ytd = True
        entry = buckets.setdefault(
            code,
            {"account_code": code, "account_name": name, "debit": ZERO, "credit": ZERO, "ytd_debit": ZERO, "ytd_credit": ZERO},
        )
        if not entry["account_name"] and name:
            entry["account_name"] = name
        entry["ytd_debit"] += d
        entry["ytd_credit"] += c

    # 防御性剔除父子前缀重叠（期初写入前已校验末级科目，此处仅作兜底保护）
    numeric_codes = sorted(c for c in buckets if re.fullmatch(r"\d{4,}", c))
    parent_codes_to_drop: set[str] = set()
    for idx, code in enumerate(numeric_codes):
        for nxt in numeric_codes[idx + 1 :]:
            if nxt.startswith(code):
                parent_codes_to_drop.add(code)
                break
            if not nxt.startswith(code[:4]):
                break

    rows: list[dict[str, Any]] = []
    for code in sorted(buckets):
        if code in parent_codes_to_drop:
            continue
        b = buckets[code]
        rows.append(
            {
                "account_code": code,
                "account_name": b["account_name"],
                "debit_balance": money_text(b["debit"]),
                "credit_balance": money_text(b["credit"]),
                "ytd_debit": money_text(b["ytd_debit"]),
                "ytd_credit": money_text(b["ytd_credit"]),
            }
        )

    return rows, nonzero_balance_codes, has_nonzero_ytd


def _build_dual_copy(
    code: str,
    raw_flag: dict[str, Any] | None,
    *,
    is_non_ltd: bool,
    start_period: str,
) -> dict[str, Any]:
    """将体检引擎的营销向痛点文案改写为温和、客观、区分老板/会计双视角的基线项文案。"""
    amount = (raw_flag or {}).get("amount", "")
    exposure = (raw_flag or {}).get("estimatedExposure", "")
    legal_basis = (raw_flag or {}).get("legalBasis", "")
    amt_suffix = f"（{amount}）" if amount else ""

    if code == "R-01":
        if is_non_ltd:
            return {
                "bossTitle": f"历史往来款挂账偏高{amt_suffix}",
                "bossDesc": f"导入前账面「其他应收款/备用金」余额 {amount or '较大'}。个体户/个独业主提取利润无需缴纳 20% 分红个税，但建议明确区分业主提款与日常经营费用。",
                "bossSuggestion": "启用后在往来明细中核对历史挂账对象，属业主提款的按规范结转，个人消费不混入经营成本。",
                "accountingTitle": f"期初 1221 其他应收款借方挂账{amt_suffix}",
                "accountingDesc": f"历史期初 1221 科目借方余额 {amount or '偏高'}，需核实是否包含未清理备用金或业主个人支用，防范个人消费混入税前扣除。",
                "accountingSuggestion": "核对 1221 客商辅助明细，启用后按合规凭据逐笔冲销或转入业主提款科目。",
                "ctaLabel": "查看往来余额",
                "ctaRouteBoss": "/reports/advance-balances",
                "ctaRouteAccounting": "/reports/sub-ledger",
                "legalBasis": legal_basis,
                "estimatedExposure": "",
            }
        return {
            "bossTitle": f"历史股东/个人往来挂账偏高{amt_suffix}",
            "bossDesc": (
                f"导入前账面「其他应收款/备用金」已有 {amount or '大额'} 挂账。"
                "如果其中包含股东借款且跨年未还，按税法口径可能面临 20% 个人所得税风险。"
            ),
            "bossSuggestion": "先核对这笔历史挂账是谁借的、用途是什么；启用后通过合规报销、归还公户或依法分红逐步消化。",
            "accountingTitle": f"期初 1221 其他应收款借方挂账{amt_suffix}",
            "accountingDesc": (
                f"启用前 1221 科目借方余额 {amount or '较高'}。"
                + (f"{exposure}。" if exposure else "若涉及自然人股东借款跨年未归还，存在视同股息红利征收 20% 个税风险。")
            ),
            "accountingSuggestion": "核查 1221 期初客商明细，区分员工备用金、业务押金与股东借款，在后续会计期间通过报销或还款凭证消化。",
            "ctaLabel": "查看往来余额",
            "ctaRouteBoss": "/reports/advance-balances",
            "ctaRouteAccounting": "/reports/sub-ledger",
            "legalBasis": legal_basis,
            "estimatedExposure": exposure,
        }

    if code == "R-02":
        return {
            "bossTitle": f"历史个人垫资/其他应付款挂账{amt_suffix}",
            "bossDesc": f"导入前账面「其他应付款」挂账 {amount or '偏高'}，常见于老板长期私卡垫付公司开销或外部资金拆借。",
            "bossSuggestion": "保留好历史垫资的转账记录与票据证明，启用后在梭罗记账走规范的垫资还款流程，公户回款更有据可查。",
            "accountingTitle": f"期初 2241 其他应付款贷方挂账{amt_suffix}",
            "accountingDesc": f"启用前 2241 科目贷方余额 {amount or '较大'}，多为历史股东垫资或关联方往来；后续公户偿还时需具备完整资金往来证据链。",
            "accountingSuggestion": "梳理 2241 客商明细并备存历史垫付银行回单/借款协议，启用后按笔核销。",
            "ctaLabel": "查看往来余额",
            "ctaRouteBoss": "/reports/advance-balances",
            "ctaRouteAccounting": "/reports/sub-ledger",
            "legalBasis": legal_basis,
            "estimatedExposure": "",
        }

    if code == "R-03":
        return {
            "bossTitle": f"历史未分配利润贴近零值{amt_suffix}",
            "bossDesc": f"导入前账面未分配利润仅 {amount or '接近 0'}。若公司长期处于微利或零利润状态，申请银行经营贷或面对税务评估时容易被重点关注。",
            "bossSuggestion": "如实记录后续经营收入与成本发票，让新账本逐步沉淀真实、连续的盈利表现。",
            "accountingTitle": f"期初未分配利润净额接近零{amt_suffix}",
            "accountingDesc": f"历史期初未分配利润净额 {amount or '接近 0'}，需关注是否存在长期微利/微亏或人为做平利润表迹象。",
            "accountingSuggestion": "保持期初原数不变，启用后按权责发生制与小企业会计准则如实核算损益。",
            "ctaLabel": "查看资产负债表",
            "ctaRouteBoss": "/reports/balance-sheet",
            "ctaRouteAccounting": "/reports/balance-sheet",
            "legalBasis": legal_basis,
            "estimatedExposure": "",
        }

    if code == "R-05":
        return {
            "bossTitle": "账面含研发投入，建议同步建立研发辅助账",
            "bossDesc": "期初账面存在研发支出相关科目，若留存规范的研发项目辅助账，汇算清缴时有机会享受 100% 研发费用加计扣除优惠。",
            "bossSuggestion": "后续研发人员薪酬、技术外包与云算力支出建议按项目归集，留好立项与工时备查资料。",
            "accountingTitle": "期初含研发支出科目，建议配套研发辅助账",
            "accountingDesc": "检测到期初存在 4301/研发支出相关余额，申报高新或科技型中小企业加计扣除需同步备存研发费用辅助账。",
            "accountingSuggestion": "核对历史研发项目立项资料，启用后按研发项目维度规范归集费用明细。",
            "ctaLabel": "查看财务报表",
            "ctaRouteBoss": "/reports/balance-sheet",
            "ctaRouteAccounting": "/reports/sub-ledger",
            "legalBasis": "科技型中小企业研发费用税前加计扣除管理办法",
            "estimatedExposure": "",
        }

    if code == "R-06":
        tax_name = "经营所得个人所得税" if is_non_ltd else "企业所得税"
        return {
            "bossTitle": f"历史固定资产尚未计提折旧{amt_suffix}",
            "bossDesc": f"导入前账面有 {amount or '大额'} 固定资产，但累计折旧为 0。漏提折旧会让成本少记，导致{tax_name}白白多交。",
            "bossSuggestion": "前往「固定资产」核对资产购入与启用日期，启用后由系统按月自动计提折旧。",
            "accountingTitle": f"期初 1601 固定资产有余额但 1602 累计折旧为零{amt_suffix}",
            "accountingDesc": f"期初 1601 原值 {amount or '较大'}、1602 累计折旧为 0，若资产早已投用，存在漏提折旧导致成本少计、多缴{tax_name}的可能。",
            "accountingSuggestion": "核实资产卡片购置及投用日期；历史期间如已漏提，请评估是否需按税法口径处理，并确保后续月份正常计提。",
            "ctaLabel": "去核对固定资产",
            "ctaRouteBoss": "/assets",
            "ctaRouteAccounting": "/assets",
            "legalBasis": legal_basis,
            "estimatedExposure": "",
        }

    if code == "R-07":
        return {
            "bossTitle": f"历史账面库存现金偏高{amt_suffix}",
            "bossDesc": f"导入前账面「库存现金」余额 {amount or '偏高'}。小微企业保险柜通常不会存放大量现金，多为历史无票支出或个人支用未平账形成。",
            "bossSuggestion": "盘点实际手持现金，对历史上已花掉但缺票的支出，启用后逐步补充合规凭证或按往来清理。",
            "accountingTitle": f"期初 1001 库存现金余额偏高{amt_suffix}",
            "accountingDesc": f"启用前 1001 库存现金借方余额 {amount or '异常偏高'}，存在白条抵库、私户代收付或无票支出未入账信号。",
            "accountingSuggestion": "与出纳或老板盘点实存现金，查明账实差异原因并在启用后的账期中规范消化，切勿直接倒改期初数。",
            "ctaLabel": "查看资产负债表",
            "ctaRouteBoss": "/reports/balance-sheet",
            "ctaRouteAccounting": "/reports/sub-ledger",
            "legalBasis": legal_basis,
            "estimatedExposure": "",
        }

    if code == "R-08":
        return {
            "bossTitle": f"历史预收客户款项余额较大{amt_suffix}",
            "bossDesc": f"导入前账面「预收账款/合同负债」挂账 {amount or '较大'}。如果对应服务或商品其实已经交付，长期不转收入容易被税务关注。",
            "bossSuggestion": "对照历史合同核对哪些已经交付完成，启用后按实际履约进度及时结转收入。",
            "accountingTitle": f"期初 2203/2205 预收款项大额挂账{amt_suffix}",
            "accountingDesc": f"启用前预收账款/合同负债贷方余额 {amount or '较高'}，需核实是否存在已履约未确认收入的跨期延迟确认风险。",
            "accountingSuggestion": "逐户核对预收款客商明细与合同交付节点，已满足收入确认条件的在后续期间及时结转营业收入并申报纳税。",
            "ctaLabel": "查看往来明细",
            "ctaRouteBoss": "/reports/balance-sheet",
            "ctaRouteAccounting": "/reports/sub-ledger",
            "legalBasis": legal_basis,
            "estimatedExposure": "",
        }

    if code == "R-09":
        return {
            "bossTitle": "历史账面实收资本为零",
            "bossDesc": "导入前账面未体现股东实缴出资。新《公司法》规定 5 年实缴期限，且零实收资本在银行贷款或商业合作评估中容易扣分。",
            "bossSuggestion": "如果股东之前其实已经往公户打过投资款，核对一下老账是否误记进了「其他应付款」。",
            "accountingTitle": "期初 3001 实收资本余额为零",
            "accountingDesc": "期初实收资本贷方余额为 0，需结合公司章程关注五年实缴安排，并排查历史股东出资是否误挂入 2241 其他应付款。",
            "accountingSuggestion": "核对工商认缴/实缴公示与银行入资回单；如确未实缴则后续按实际出资时点入账即可。",
            "ctaLabel": "查看资产负债表",
            "ctaRouteBoss": "/reports/balance-sheet",
            "ctaRouteAccounting": "/reports/balance-sheet",
            "legalBasis": legal_basis,
            "estimatedExposure": "",
        }

    if code == "R-10":
        return {
            "bossTitle": f"历史账面出现「负库存」{amt_suffix}",
            "bossDesc": f"导入前存货科目出现 {amount or ''} 负数余额，通常是因为老账里先开了销售发票，但采购发票或入库单漏记了，税务比对容易标红。",
            "bossSuggestion": "核对一下历史采购单据和实际库存数量，启用后及时补齐进项票和入库记录。",
            "accountingTitle": f"期初存货科目（1403/1405/1408）贷方负库存{amt_suffix}",
            "accountingDesc": f"启用前存货类科目存在贷方余额 {amount or ''}（负库存），系历史销售结转先于采购入库或漏记进项所致，进销存比对风险高。",
            "accountingSuggestion": "盘点实物库存并排查历史未达采购发票/暂估入库，在后续账期补齐入库与成本核算。",
            "ctaLabel": "查看资产负债表",
            "ctaRouteBoss": "/reports/balance-sheet",
            "ctaRouteAccounting": "/reports/sub-ledger",
            "legalBasis": legal_basis,
            "estimatedExposure": "",
        }

    if code == "R-11":
        return {
            "bossTitle": f"本年累计业务招待费已超营收 5‰ 参考线{amt_suffix}",
            "bossDesc": f"导入的本年累计业务招待费达 {amount or '较高水平'}，已超过营业收入的 5‰ 参考线，年底汇算清缴时超出部分需要纳税调增。",
            "bossSuggestion": "后续记账时注意区分单据性质：出差餐补记「差旅费」、员工聚餐记「福利费」，别全塞进业务招待费。",
            "accountingTitle": f"期初本年累计 5602002 业务招待费超 5‰ 限额{amt_suffix}",
            "accountingDesc": f"年中建账承接的本年累计业务招待费 {amount or ''} 已超过对应营业收入的 5‰，年度汇算清缴将产生纳税调增。",
            "accountingSuggestion": "复核启用前招待费归类是否混入差旅或福利性质支出；启用后严格按业务实质分科目核算。",
            "ctaLabel": "查看税务申报",
            "ctaRouteBoss": "/tax-filing",
            "ctaRouteAccounting": "/tax-filing",
            "legalBasis": legal_basis,
            "estimatedExposure": "",
        }

    if code == "R-12":
        return {
            "bossTitle": f"历史增值税科目口径或方向异常{amt_suffix}",
            "bossDesc": "导入前老账的应交增值税科目存在小规模混用一般纳税人科目，或「销项税额」方向挂反的情况，容易导致账面税额与报税表对不上。",
            "bossSuggestion": "对照最近一期增值税申报表核对一下历史留底税额，启用后梭罗记账会自动按您的纳税人身份规范记税。",
            "accountingTitle": f"期初 2221 应交增值税科目串户或销项税额借方倒挂{amt_suffix}",
            "accountingDesc": (raw_flag or {}).get("desc") or "期初 2221 科目存在纳税人身份混用或销项税额借方异常余额。",
            "accountingSuggestion": "核对最近一期增值税申报表与完税凭证，在启用后的开放期间通过规范调整分录将历史串户/尾差结转归位。",
            "ctaLabel": "查看税务申报",
            "ctaRouteBoss": "/tax-filing",
            "ctaRouteAccounting": "/reports/sub-ledger",
            "legalBasis": legal_basis,
            "estimatedExposure": "",
        }

    if code == "R-13":
        return {
            "bossTitle": f"本年累计营收已逼近小规模 500 万红线{amt_suffix}",
            "bossDesc": f"导入的本年累计营业收入已达 {amount or '400 万以上'}，接近小规模纳税人连续 12 个月 500 万元临界线，超线后需转为一般纳税人。",
            "bossSuggestion": "提前关注后续开票节奏，必要时提前测算一般纳税人进项抵扣与税负变化。",
            "accountingTitle": f"期初本年累计营收逼近小规模 500 万临界值{amt_suffix}",
            "accountingDesc": f"年中建账承接的本年累计营业收入已达 {amount or '400 万元以上'}，需重点监控连续 12 个月滚动应税销售额是否触发一般纳税人强制登记。",
            "accountingSuggestion": "核对近 12 个月已申报增值税销售额，提前做好一般纳税人资格衔接与进项筹划预案。",
            "ctaLabel": "查看税务申报",
            "ctaRouteBoss": "/tax-filing",
            "ctaRouteAccounting": "/tax-filing",
            "legalBasis": legal_basis,
            "estimatedExposure": "",
        }

    if code == "R-14":
        return {
            "bossTitle": f"年中启用（{start_period}）未录入本年累计损益",
            "bossDesc": f"您选择在 {start_period} 中途建账，但本次未录入建账前的本年累计收入与费用。如果不补录，今年的全年利润表和所得税汇算数据会少算前几个月。",
            "bossSuggestion": "如果公司是今年新成立且此前没有收入支出，可忽略此提示；若是老公司中途迁入，建议核对原账本的本年累计损益。",
            "accountingTitle": f"年中建账（{start_period}）未录入损益本年累计发生额",
            "accountingDesc": f"当前启用期间为 {start_period}（非 1 月），但本次期初未包含损益类本年累计（YTD）发生额，将导致利润表本年累计列与企税年报口径不完整。",
            "accountingSuggestion": "若属启用月之前无经营发生的新设主体可忽略；若属老账年中迁移，可核对原账本 1 月至启用前月末的损益累计发生额后评估重导。",
            "ctaLabel": "了解期初设置",
            "ctaRouteBoss": "/reports/balance-sheet",
            "ctaRouteAccounting": "/mine/opening",
            "legalBasis": "《小企业会计准则》利润表本年累计金额列报口径",
            "estimatedExposure": "",
        }

    if code == "R-15":
        return {
            "bossTitle": f"历史往来款出现方向倒挂{amt_suffix}",
            "bossDesc": (raw_flag or {}).get("desc") or f"导入前老账的应收/应付往来科目出现反向余额（{amount or '多笔'}），通常是钱付了但发票没入账，或费用随手挂错了科目。",
            "bossSuggestion": "先核对这些倒挂往来对应的合同与发票，启用后补齐进项票或按真实业务归位。",
            "accountingTitle": f"期初往来科目反向余额（借贷倒挂）{amt_suffix}",
            "accountingDesc": (raw_flag or {}).get("desc") or f"期初往来科目存在方向倒挂余额 {amount or ''}，需核查未达票据或重分类事项。",
            "accountingSuggestion": "逐户核对反向挂账客商明细，区分未达发票、预付/预收或串科目，在启用后的开放账期做重分类或核销。",
            "ctaLabel": "查看往来明细",
            "ctaRouteBoss": "/reports/advance-balances",
            "ctaRouteAccounting": "/reports/sub-ledger",
            "legalBasis": legal_basis,
            "estimatedExposure": "",
        }

    if code == "R-16":
        return {
            "bossTitle": f"疑似原代账把同一家公司拆挂成两户未对冲{amt_suffix}",
            "bossDesc": (raw_flag or {}).get("desc") or f"同一往来科目下出现借贷金额一分不差的记录（{amount or ''}），大概率是同一供应商/客户名称略有差异，付款和入票各挂各的没对冲。",
            "bossSuggestion": "核对一下这两笔等额往来是不是同一家公司，确认后启用账套做一笔往来对冲就能清零。",
            "accountingTitle": f"期初同科目借贷等额未对冲（疑似客商串户）{amt_suffix}",
            "accountingDesc": (raw_flag or {}).get("desc") or f"同科目下存在借贷等额未对冲明细（{amount or ''}），疑似客商简称/主体更名导致串户虚增往来。",
            "accountingSuggestion": "核实借贷双方主体关系，确认属同一客商后在启用期间录入往来对冲凭证清零挂账。",
            "ctaLabel": "核对往来明细",
            "ctaRouteBoss": "/reports/advance-balances",
            "ctaRouteAccounting": "/reports/sub-ledger",
            "legalBasis": legal_basis,
            "estimatedExposure": "",
        }

    if code == "R-17":
        return {
            "bossTitle": f"部分历史往来挂账没写是谁（无主挂账）{amt_suffix}",
            "bossDesc": (raw_flag or {}).get("desc") or f"老账里有 {amount or ''} 的往来款没标明具体公司或个人名字，日后对账、催款或还款时很容易变成糊涂账。",
            "bossSuggestion": "向原代账要一下明细账确认对手方，启用后把往来对象补清楚。",
            "accountingTitle": f"期初往来科目缺失客商辅助核算{amt_suffix}",
            "accountingDesc": (raw_flag or {}).get("desc") or f"期初存在未挂接客商辅助核算的往来余额（{amount or ''}），影响往来账龄与对账追溯。",
            "accountingSuggestion": "核查原账明细账明确对手方，后续账期通过往来调整转入对应客商辅助明细。",
            "ctaLabel": "查看往来明细",
            "ctaRouteBoss": "/reports/advance-balances",
            "ctaRouteAccounting": "/reports/sub-ledger",
            "legalBasis": legal_basis,
            "estimatedExposure": "",
        }

    if code == "R-18":
        return {
            "bossTitle": f"历史预付款占比偏高，可能有服务已花但缺票{amt_suffix}",
            "bossDesc": (raw_flag or {}).get("desc") or f"导入前「预付账款」余额达 {amount or '较高水平'}，已高于公司账面资金或占总资产比例偏高，常见于外包/采购钱已付但发票未入账。",
            "bossSuggestion": "核对大额预付对应的服务是否已经用完，已消费的尽快催发票入账，避免成本少记多交税。",
            "accountingTitle": f"期初 1123 预付账款占比异常{amt_suffix}",
            "accountingDesc": (raw_flag or {}).get("desc") or f"期初 1123 预付账款余额 {amount or ''} 占比偏高，存在已履约未取票、成本费用滞后入账风险。",
            "accountingSuggestion": "逐户核对预付账款合同与履约节点，督促供应商补开发票并在后续期间结转成本费用。",
            "ctaLabel": "查看资产负债表",
            "ctaRouteBoss": "/reports/balance-sheet",
            "ctaRouteAccounting": "/reports/sub-ledger",
            "legalBasis": legal_basis,
            "estimatedExposure": "",
        }

    if code == "R-19":
        return {
            "bossTitle": f"历史累计亏损偏高，已侵蚀账面净资产{amt_suffix}",
            "bossDesc": (raw_flag or {}).get("desc") or "导入前账面累计亏损较高或净资产为负，申请银行经营贷或参与商业招投标时容易被直接扣分。",
            "bossSuggestion": "核查历史上股东投入的资金是否误挂进了「其他应付款」而非「实收资本」，后续如实沉淀盈利。",
            "accountingTitle": f"期初累计亏损或净资产为负（权益侵蚀）{amt_suffix}",
            "accountingDesc": (raw_flag or {}).get("desc") or "期初所有者权益为负或累计未弥补亏损超过货币资金，需关注资不抵债与持续经营信用指标。",
            "accountingSuggestion": "核对实收资本实缴与历史股东垫资口径，启用后准确核算损益并持续监控净资产结构。",
            "ctaLabel": "查看资产负债表",
            "ctaRouteBoss": "/reports/balance-sheet",
            "ctaRouteAccounting": "/reports/balance-sheet",
            "legalBasis": legal_basis,
            "estimatedExposure": "",
        }

    if code == "R-20":
        return {
            "bossTitle": f"老账遗留多笔零散小额挂账尾差{amt_suffix}",
            "bossDesc": (raw_flag or {}).get("desc") or "往来表里散落多笔几百元以下的小额挂账，多半是银行网银费、支付宝/微信手续费或零星尾差没清理。",
            "bossSuggestion": "启用后顺手把这批无需收付的小尾巴清理掉，让往来表更清爽。",
            "accountingTitle": f"期初存在多笔零散小额往来尾差{amt_suffix}",
            "accountingDesc": (raw_flag or {}).get("desc") or "期初往来科目存在多笔 500 元以下零散挂账，疑似手续费/通道费错挂或历史尾差未核销。",
            "accountingSuggestion": "复核小额往来性质，确认无需收付的在启用后按审批流程计入当期损益清理。",
            "ctaLabel": "查看往来明细",
            "ctaRouteBoss": "/reports/advance-balances",
            "ctaRouteAccounting": "/reports/sub-ledger",
            "legalBasis": legal_basis,
            "estimatedExposure": "",
        }

    # 兜底
    return {
        "bossTitle": (raw_flag or {}).get("painTitle") or (raw_flag or {}).get("name") or code,
        "bossDesc": (raw_flag or {}).get("desc") or "",
        "bossSuggestion": (raw_flag or {}).get("fix") or "",
        "accountingTitle": (raw_flag or {}).get("name") or code,
        "accountingDesc": (raw_flag or {}).get("desc") or "",
        "accountingSuggestion": (raw_flag or {}).get("fix") or "",
        "ctaLabel": "查看财务报表",
        "ctaRouteBoss": "/reports/balance-sheet",
        "ctaRouteAccounting": "/reports/sub-ledger",
        "legalBasis": legal_basis,
        "estimatedExposure": exposure,
    }


_OPENING_AI_REVIEW_PROMPT = """你是一位精通中国小微企业财税审计、代理记账交接排雷的「首席 AI 财务官」。
用户刚从原代账导出了一份期初科目余额表（含客商明细），确定性规则引擎已筛出一批硬性问题。请你站在老会计+老板双视角，做一次**语义级深度复核**，重点抓出规则写不死的脏账模式：
1. 相似客商名称跨借贷串户（如「XX人力资源有限公司」与「XX科技有限公司」金额一致或接近但未对冲）；
2. 支付渠道/银行/原代账公司/自然人错挂在应收/应付/预收/其他应付款（如财付通、支付宝备付金、某银行分行挂在应付预收，或自然人姓名挂在负债借方）；
3. 灵活用工/人力外包/财税咨询等特殊服务商长期挂在预付账款，疑似服务已消耗但缺票未结转成本；
4. 结合已命中规则，给出一句客观、温和、非恐吓的老板版与会计版综合交接诊断。

## 硬性约束
1. 严禁编造任何输入中不存在的科目编码、客商名称或金额；每条发现的 `accountCodes` 必须严格来自输入明细中的真实 `account_code`。
2. 不要简单重复规则已完整说清的通用条文，聚焦「客商语义、主体关联、科目错配」这类只有读懂中文业务含义才能看出的问题；如果确实没有额外语义发现，`findings` 可返回空数组 `[]`。
3. 严禁建议用户“直接修改期初数”；期初数应忠实承接，所有清理动作必须在启用后的正常账期完成。
4. 最多输出 4 条高质量 `findings`，严格输出纯 JSON 对象（不要 Markdown 代码块）：
{
  "summaryBoss": "一句话老板大白话交接总结（不超过70字）",
  "summaryAccounting": "一句话专业会计口径交接总结（不超过80字）",
  "findings": [
    {
      "severity": "HIGH 或 MEDIUM 或 LOW",
      "accountCodes": ["2202"],
      "amount": "¥6,422.66",
      "bossTitle": "不超过24字的老板大白话标题",
      "bossDesc": "不超过90字的问题说明与业务含义",
      "bossSuggestion": "不超过60字的启用后处理建议",
      "accountingTitle": "不超过26字的会计专业标题",
      "accountingDesc": "不超过90字的会计口径说明",
      "accountingSuggestion": "不超过60字的规范账务处理建议"
    }
  ]
}"""


def _sanitize_ai_review(
    raw: Any,
    valid_codes: set[str],
) -> dict[str, Any] | None:
    """校验并清洗 LLM 输出或前端回传的 cached_ai_review，防幻觉与脏数据。"""
    if not isinstance(raw, dict):
        return None
    status = str(raw.get("status") or "ready").strip()
    if status not in ("ready", "fallback", "disabled"):
        status = "ready"
    summary_boss = str(raw.get("summaryBoss") or "").strip()[:140]
    summary_acc = str(raw.get("summaryAccounting") or "").strip()[:160]
    raw_findings = raw.get("findings")
    clean_findings: list[dict[str, Any]] = []
    if isinstance(raw_findings, list):
        for item in raw_findings:
            if not isinstance(item, dict):
                continue
            codes_raw = item.get("accountCodes") or []
            if isinstance(codes_raw, str):
                codes_raw = [codes_raw]
            codes = [str(c).strip() for c in codes_raw if str(c).strip()]
            if valid_codes and codes:
                matched_codes = [c for c in codes if c in valid_codes or any(vc.startswith(c) or c.startswith(vc) for vc in valid_codes)]
                if not matched_codes:
                    continue
                codes = matched_codes[:3]
            sev = str(item.get("severity") or "MEDIUM").upper()
            if sev not in ("HIGH", "MEDIUM", "LOW"):
                sev = "MEDIUM"
            boss_title = str(item.get("bossTitle") or "").strip()[:40]
            acc_title = str(item.get("accountingTitle") or boss_title).strip()[:44]
            if not boss_title:
                continue
            clean_findings.append(
                {
                    "severity": sev,
                    "accountCodes": codes,
                    "amount": str(item.get("amount") or "").strip()[:32],
                    "bossTitle": boss_title,
                    "bossDesc": str(item.get("bossDesc") or "").strip()[:180],
                    "bossSuggestion": str(item.get("bossSuggestion") or "").strip()[:120],
                    "accountingTitle": acc_title,
                    "accountingDesc": str(item.get("accountingDesc") or item.get("bossDesc") or "").strip()[:180],
                    "accountingSuggestion": str(item.get("accountingSuggestion") or item.get("bossSuggestion") or "").strip()[:120],
                }
            )
            if len(clean_findings) >= 4:
                break
    if not summary_boss and not summary_acc and not clean_findings:
        return None
    return {
        "status": status,
        "summaryBoss": summary_boss,
        "summaryAccounting": summary_acc,
        "findings": clean_findings,
    }


def run_opening_ai_deep_review(
    *,
    partner_rows: list[dict[str, Any]],
    ytd_items: list[dict[str, Any]] | None,
    profile: dict[str, str],
    triggered_items: list[dict[str, Any]],
) -> dict[str, Any] | None:
    """调用 LLM 对期初客商明细做语义级深度复核（不修改确定性分数，失败自动降级）。"""
    from config import LLM_API_KEY
    from services.llm import safe_chat_text_json

    if not LLM_API_KEY or not partner_rows:
        return None

    valid_codes = {str(r.get("account_code") or "").strip() for r in partner_rows if r.get("account_code")}
    # 按金额重要性排序截取前 60 条非零明细，控制 token 成本与延迟
    sorted_rows = sorted(
        partner_rows,
        key=lambda r: max(abs(money(r.get("debit_balance") or ZERO)), abs(money(r.get("credit_balance") or ZERO))),
        reverse=True,
    )[:60]
    compact_rows = [
        {
            "account_code": r["account_code"],
            "account_name": r.get("account_name") or "",
            "partner_name": r.get("partner_name") or "",
            "debit": r["debit_balance"],
            "credit": r["credit_balance"],
        }
        for r in sorted_rows
    ]
    compact_ytd = [
        {
            "account_code": str(yi.get("account_code") or "").strip(),
            "account_name": str(yi.get("account_name") or "").strip(),
            "debit": money_text(money(yi.get("debit_balance") or ZERO)),
            "credit": money_text(money(yi.get("credit_balance") or ZERO)),
        }
        for yi in (ytd_items or [])
        if money(yi.get("debit_balance") or ZERO) != ZERO or money(yi.get("credit_balance") or ZERO) != ZERO
    ][:25]

    payload = {
        "companyProfile": profile,
        "openingBalanceDetails": compact_rows,
        "ytdProfitLossSummary": compact_ytd,
        "alreadyTriggeredRules": [
            {"code": it["code"], "title": it["accountingTitle"], "amount": it.get("amount", "")}
            for it in triggered_items
        ],
    }
    raw = safe_chat_text_json(
        _OPENING_AI_REVIEW_PROMPT,
        json.dumps(payload, ensure_ascii=False),
        fallback={},
        scene="opening_baseline_ai_review",
        max_retries=1,
        temperature=0.2,
        max_tokens=1200,
    )
    if not isinstance(raw, dict) or not raw:
        return None
    raw["status"] = "ready"
    return _sanitize_ai_review(raw, valid_codes)


def build_opening_health_baseline(
    *,
    items: list[dict[str, Any]],
    ytd_items: list[dict[str, Any]] | None,
    company_payload: dict[str, Any] | None,
    start_period: str,
    fiscal_year: int,
    generation: int = 1,
    account_map: dict[str, Any] | None = None,
    use_ai: bool = False,
    cached_ai_review: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """生成期初健康基线快照（确定性规则 < 10ms；可选 use_ai=True 叠加 LLM 语义深度复核）。"""
    generated_at = datetime.now(timezone.utc).isoformat(timespec="seconds")
    profile = _map_company_profile(company_payload, start_period)
    is_non_ltd = profile["companyType"] in ("INDIVIDUAL", "SOLE_PROPRIETOR")

    try:
        pmonth = int(start_period.split("-")[1])
    except Exception:
        pmonth = 1

    merged_rows, nonzero_balance_codes, has_nonzero_ytd = _aggregate_opening_rows(
        items, ytd_items, account_map=account_map
    )

    # 纯净新公司跳过条件：无 YTD，且仅有银行存款(1002)/实收资本(3001)等极简开账科目
    if (
        not has_nonzero_ytd
        and nonzero_balance_codes
        and nonzero_balance_codes.issubset(_MINIMAL_NEW_COMPANY_CODES)
    ):
        return {
            "schemaVersion": BASELINE_SCHEMA_VERSION,
            "engineVersion": BASELINE_ENGINE_VERSION,
            "status": "skipped",
            "skipReason": "new_company_minimal",
            "generatedAt": generated_at,
            "startPeriod": start_period,
            "fiscalYear": fiscal_year,
            "generation": generation,
            "companyProfile": profile,
            "totalScore": None,
            "healthLevel": "CLEAN_START",
            "levelLabel": "纯净开账",
            "summaryBoss": "本次期初仅含基础银行资金与实收资本，账面结构干净清晰，暂无历史遗留挂账。",
            "summaryAccounting": "本次期初余额仅涉及 1002/3001 基础建账科目，无历史往来或复杂遗留挂账，已自动跳过历史风险基线排查。",
            "disclaimer": BASELINE_DISCLAIMER,
            "counts": {"focus": 0, "notice": 0, "passed": 0},
            "dimensions": [],
            "items": [],
            "passedChecks": [],
        }

    if not merged_rows:
        return {
            "schemaVersion": BASELINE_SCHEMA_VERSION,
            "engineVersion": BASELINE_ENGINE_VERSION,
            "status": "skipped",
            "skipReason": "empty_rows",
            "generatedAt": generated_at,
            "startPeriod": start_period,
            "fiscalYear": fiscal_year,
            "generation": generation,
            "companyProfile": profile,
            "totalScore": None,
            "healthLevel": "CLEAN_START",
            "levelLabel": "无期初数据",
            "summaryBoss": "本次未检测到非零期初余额，暂无需生成历史基线。",
            "summaryAccounting": "本次期初无非零科目余额，已跳过期初健康基线评估。",
            "disclaimer": BASELINE_DISCLAIMER,
            "counts": {"focus": 0, "notice": 0, "passed": 0},
            "dimensions": [],
            "items": [],
            "passedChecks": [],
        }

    # 保留原始客商级非零明细传入规则引擎，避免按科目汇总时把反向挂账与串户抵消
    partner_rows: list[dict[str, Any]] = []
    for item in items or []:
        code = str(item.get("account_code") or "").strip()
        if not code:
            continue
        d = money(item.get("debit_balance") or ZERO)
        c = money(item.get("credit_balance") or ZERO)
        if d == ZERO and c == ZERO:
            continue
        name = str(item.get("account_name") or "").strip()
        if not name and account_map and code in account_map:
            name = str(getattr(account_map[code], "name", "") or "")
        partner_rows.append(
            {
                "account_code": code,
                "account_name": name,
                "partner_name": str(item.get("partner_name") or "").strip(),
                "debit_balance": money_text(d),
                "credit_balance": money_text(c),
            }
        )

    scan = run_health_scan(
        mode="balance",
        rows=merged_rows,
        answers={},
        profile=profile,
        balanceMeta={
            "period": start_period,
            "balanceType": "opening",
            "currencyUnit": "yuan",
            "confirmed": True,
            "complete": True,
        },
        use_ai=False,
        partner_rows=partner_rows,
    )

    flags_by_code = {f["code"]: f for f in scan.get("flags") or []}
    checks_by_code = {c["code"]: c for c in scan.get("checks") or []}

    # 判断是否存在研发支出科目（用于 R-05 温和提示）
    has_rd_account = any(
        r["account_code"].startswith("4301")
        or any(k in r["account_name"] for k in ("研发支出", "研发费用"))
        for r in merged_rows
    )

    # 判断是否具备历史经营痕迹（用于 R-03 未分配利润贴近零的降噪）
    has_operating_history = (
        len(nonzero_balance_codes) >= 4
        or has_nonzero_ytd
        or any(
            c.startswith(("1122", "2202", "1601", "1405", "1403"))
            for c in nonzero_balance_codes
        )
    )

    baseline_items: list[dict[str, Any]] = []
    passed_checks: list[dict[str, Any]] = []
    # 用于按裁剪后的规则重新计算四维得分
    dim_applicable: dict[str, bool] = {k: False for k, _ in DIMENSION_DEFS}
    dim_deductions: dict[str, int] = {k: 0 for k, _ in DIMENSION_DEFS}

    for code, check in checks_by_code.items():
        if code in _PRUNED_RULES:
            continue
        dim = check.get("dimension") or "governance"
        status = check.get("status")

        # R-05 特殊处理：仅有限公司且存在研发支出科目时给出 0 扣分温馨提示
        if code == "R-05":
            if (not is_non_ltd) and has_rd_account:
                dim_applicable[dim] = True
                copy = _build_dual_copy("R-05", None, is_non_ltd=is_non_ltd, start_period=start_period)
                baseline_items.append(
                    {
                        "code": "R-05",
                        "tier": "notice",
                        "severity": "INFO",
                        "dimension": dim,
                        "deduction": 0,
                        "amount": "",
                        **copy,
                    }
                )
            continue

        # R-03 降噪：无历史经营痕迹时跳过；有经营痕迹时降级为温和 notice（轻扣 4 分）
        if code == "R-03":
            if status == "RISK" and has_operating_history:
                dim_applicable[dim] = True
                dim_deductions[dim] += 4
                raw_flag = flags_by_code.get(code)
                copy = _build_dual_copy(code, raw_flag, is_non_ltd=is_non_ltd, start_period=start_period)
                baseline_items.append(
                    {
                        "code": code,
                        "tier": "notice",
                        "severity": "LOW",
                        "dimension": dim,
                        "deduction": 4,
                        "amount": (raw_flag or {}).get("amount", ""),
                        **copy,
                    }
                )
            elif status == "PASS":
                dim_applicable[dim] = True
                passed_checks.append(
                    {
                        "code": code,
                        "name": check.get("name", ""),
                        "dimension": dim,
                        "observed": check.get("observed", ""),
                    }
                )
            continue

        if status == "PASS":
            dim_applicable[dim] = True
            passed_checks.append(
                {
                    "code": code,
                    "name": check.get("name", ""),
                    "dimension": dim,
                    "observed": check.get("observed", ""),
                }
            )
            continue

        if status != "RISK":
            continue

        dim_applicable[dim] = True
        raw_flag = flags_by_code.get(code) or {}
        raw_sev = str(raw_flag.get("severity") or "MEDIUM").upper()
        raw_ded = int(raw_flag.get("deduction") or check.get("deduction") or 0)

        # 分级映射：focus vs notice
        if code in ("R-09", "R-20"):
            tier = "notice"
            severity = "LOW"
            deduction = 4 if code == "R-09" else raw_ded
        elif code == "R-17":
            tier = "notice"
            severity = "MEDIUM"
            deduction = raw_ded
        elif code == "R-02" and raw_sev == "MEDIUM":
            tier = "notice"
            severity = "MEDIUM"
            deduction = 6
        else:
            tier = "focus"
            severity = "HIGH" if raw_sev in ("CRITICAL", "HIGH") else "MEDIUM"
            deduction = raw_ded

        dim_deductions[dim] += deduction
        copy = _build_dual_copy(code, raw_flag, is_non_ltd=is_non_ltd, start_period=start_period)
        baseline_items.append(
            {
                "code": code,
                "tier": tier,
                "severity": severity,
                "dimension": dim,
                "deduction": deduction,
                "amount": raw_flag.get("amount", ""),
                **copy,
            }
        )

    # R-14：期初专属软规则——年中启用但未录入损益本年累计
    if pmonth > 1 and not has_nonzero_ytd:
        dim_applicable["governance"] = True
        copy = _build_dual_copy("R-14", None, is_non_ltd=is_non_ltd, start_period=start_period)
        baseline_items.append(
            {
                "code": "R-14",
                "tier": "notice",
                "severity": "INFO",
                "dimension": "governance",
                "deduction": 0,
                "amount": "",
                **copy,
            }
        )

    # 排序：focus 优先于 notice，同级按 severity、deduction 降序
    tier_order = {"focus": 0, "notice": 1}
    sev_order = {"HIGH": 0, "MEDIUM": 1, "LOW": 2, "INFO": 3}
    baseline_items.sort(
        key=lambda x: (
            tier_order.get(x["tier"], 9),
            sev_order.get(x["severity"], 9),
            -int(x.get("deduction") or 0),
            x["code"],
        )
    )

    # 计算四维得分与总分
    dimensions: list[dict[str, Any]] = []
    scored_dims: list[int] = []
    for dim_key, dim_name in DIMENSION_DEFS:
        if not dim_applicable.get(dim_key):
            dimensions.append(
                {
                    "key": dim_key,
                    "name": dim_name,
                    "score": None,
                    "status": "NA",
                    "statusLabel": "本次不涉及",
                    "issueCount": 0,
                }
            )
            continue
        dim_score = max(0, 100 - dim_deductions[dim_key])
        scored_dims.append(dim_score)
        issue_count = sum(1 for it in baseline_items if it["dimension"] == dim_key)
        if dim_score < 60:
            d_status, d_label = "HIGH_ATTENTION", "待优先梳理"
        elif dim_score < 85 or issue_count > 0:
            d_status, d_label = "ATTENTION", "含待核事项"
        else:
            d_status, d_label = "HEALTHY", "状态稳健"
        dimensions.append(
            {
                "key": dim_key,
                "name": dim_name,
                "score": dim_score,
                "status": d_status,
                "statusLabel": d_label,
                "issueCount": issue_count,
            }
        )

    total_deduction = sum(int(it.get("deduction") or 0) for it in baseline_items)
    total_score = (max(15, 100 - total_deduction) if total_deduction > 0 else 100) if scored_dims else 100
    focus_items = [it for it in baseline_items if it["tier"] == "focus"]
    notice_items = [it for it in baseline_items if it["tier"] == "notice"]

    if total_score >= 85 and not focus_items:
        health_level = "HEALTHY"
        level_label = "期初底子稳健"
    elif total_score >= 85:
        health_level = "HEALTHY_WITH_FOCUS"
        level_label = "整体稳健 · 含历史待核项"
    elif total_score >= 65:
        health_level = "ATTENTION"
        level_label = "存在历史遗留待理项"
    else:
        health_level = "HIGH_ATTENTION"
        level_label = "历史挂账较多 · 建议优先梳理"

    if not focus_items and not notice_items:
        summary_boss = "本次导入的期初余额结构清晰，未发现明显历史挂账或异常项，可以安心开启后续记账。"
        summary_accounting = "期初余额各项核心规则均已通过，未检出历史往来异常、负库存或税会口径冲突，可作为基准账面启用。"
    elif focus_items:
        top_boss = focus_items[0]["bossTitle"]
        top_acc = focus_items[0]["accountingTitle"]
        notice_part = f"，另有 {len(notice_items)} 项温馨提示" if notice_items else ""
        summary_boss = (
            f"在启用前的历史期初余额中，发现 {len(focus_items)} 项需要重点关注的遗留事项{notice_part}，"
            f"建议优先留意「{top_boss}」，启用后逐步理顺即可。"
        )
        summary_accounting = (
            f"期初基线检出 {len(focus_items)} 项历史重点待核事项{notice_part}，"
            f"首要项为「{top_acc}」；期初数保持忠实承接，请在启用后的会计期间按合规路径消化。"
        )
    else:
        top_boss = notice_items[0]["bossTitle"]
        top_acc = notice_items[0]["accountingTitle"]
        summary_boss = f"期初整体底子较稳健，有 {len(notice_items)} 项启用前温馨提示（如「{top_boss}」），后续记账时顺手核对即可。"
        summary_accounting = f"期初核心风控项均正常，检出 {len(notice_items)} 项建议核对的提示事项（如「{top_acc}」）。"

    valid_codes = {r["account_code"] for r in partner_rows if r.get("account_code")}
    ai_review: dict[str, Any] | None = None
    if cached_ai_review is not None:
        ai_review = _sanitize_ai_review(cached_ai_review, valid_codes)
    elif use_ai:
        ai_review = run_opening_ai_deep_review(
            partner_rows=partner_rows,
            ytd_items=ytd_items,
            profile=profile,
            triggered_items=baseline_items,
        )

    return {
        "schemaVersion": BASELINE_SCHEMA_VERSION,
        "engineVersion": BASELINE_ENGINE_VERSION,
        "status": "ready",
        "skipReason": None,
        "generatedAt": generated_at,
        "startPeriod": start_period,
        "fiscalYear": fiscal_year,
        "generation": generation,
        "companyProfile": profile,
        "totalScore": total_score,
        "healthLevel": health_level,
        "levelLabel": level_label,
        "summaryBoss": summary_boss,
        "summaryAccounting": summary_accounting,
        "disclaimer": BASELINE_DISCLAIMER,
        "counts": {
            "focus": len(focus_items),
            "notice": len(notice_items),
            "passed": len(passed_checks),
        },
        "dimensions": dimensions,
        "items": baseline_items,
        "passedChecks": passed_checks,
        "aiReview": ai_review,
    }
