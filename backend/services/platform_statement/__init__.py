# Copyright (c) 2026 芥子星辰（杭州）智能科技有限公司
# Licensed under the SoloBooks License v2.0.

"""通用平台结算对账单解析与导入。

- ``reader``：CSV/XLSX → 工作表行（含安全限制）；
- ``profiles``：声明式模板加载/匹配/表头定位；
- ``engine``：文件 + 模板 → 规范行与汇总；
- ``types``：规范行、汇总与解析结果；
- ``bill_adapter``：接入平台账单导入管线（预览、逐笔/汇总凭证、记录查询）。

新平台接入 = 一个 JSON 模板 + ``bill_adapter.STATEMENT_PLATFORMS`` 登记，
不再需要平台专属的解析/导入代码。
"""
from services.platform_statement.engine import (
    StatementParseError,
    detect_statement_profile,
    parse_statement,
)
from services.platform_statement.profiles import ProfileError, get_profile, load_builtin_profiles
from services.platform_statement.reader import StatementReadError
from services.platform_statement.types import (
    KIND_REFUND,
    KIND_SALE,
    KIND_UNKNOWN,
    KIND_VOID,
    StatementParseResult,
    StatementRow,
    StatementTotals,
)

__all__ = [
    "KIND_REFUND",
    "KIND_SALE",
    "KIND_UNKNOWN",
    "KIND_VOID",
    "ProfileError",
    "StatementParseError",
    "StatementParseResult",
    "StatementReadError",
    "StatementRow",
    "StatementTotals",
    "detect_statement_profile",
    "get_profile",
    "load_builtin_profiles",
    "parse_statement",
]
