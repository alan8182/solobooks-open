# Copyright (c) 2026 芥子星辰（杭州）智能科技有限公司
# Licensed under the SoloBooks License v2.0.

"""通用平台对账单 dry-run 解析器（不写库、不生成凭证）。

用法::

    venv/bin/python scripts/parse_platform_statement.py path/to/statement.xlsx
    venv/bin/python scripts/parse_platform_statement.py statement.csv --profile huilaimi
    venv/bin/python scripts/parse_platform_statement.py statement.xlsx --json --limit 20

退出码：0 解析成功；1 文件无法识别/读取；2 有行级错误。
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parents[1]
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from services.platform_statement import (  # noqa: E402
    ProfileError,
    StatementParseError,
    StatementReadError,
    parse_statement,
)


def _print_human(result, limit: int) -> None:
    totals = result.totals
    print(f"文件：{result.filename}")
    print(f"模板：{result.profile_label}（{result.profile_key}）")
    print(f"工作表：{result.sheet_title}（表头第 {result.header_row} 行）")
    print(f"期间：{result.date_from or '—'} ~ {result.date_to or '—'}")
    print(
        "计入：{sale} 笔销售 + {refund} 笔退款；忽略：{void} 笔关闭/失败、{unknown} 笔未知状态".format(
            sale=totals.sale_count,
            refund=totals.refund_count,
            void=totals.void_count,
            unknown=totals.unknown_count,
        )
    )
    print(f"销售金额：{totals.sales_amount:.2f}")
    print(f"退款金额：{totals.refund_amount:.2f}")
    print(f"手续费：{totals.fee_amount:.2f}")
    print(f"结算净额：{totals.net_amount:.2f}")
    if result.unknown_statuses:
        print(f"未知状态：{'、'.join(result.unknown_statuses)}")

    rows = result.rows[:limit]
    if rows:
        print(f"\n前 {len(rows)} 行：")
        for row in rows:
            print(
                f"  {row.occurred_date}  {row.kind:<6}  {row.order_no or row.dedup_key:<32}  "
                f"gross={row.gross_amount:>10.2f}  fee={row.fee_amount:>8.2f}  net={row.net_amount:>10.2f}"
                + ("  [fee=derived]" if row.fee_source == "derived" else "")
            )
    if result.warnings:
        print(f"\n提醒（{len(result.warnings)}）：")
        for item in result.warnings[:20]:
            print(f"  - {item}")
        if len(result.warnings) > 20:
            print(f"  … 另有 {len(result.warnings) - 20} 条")
    if result.errors:
        print(f"\n错误（{len(result.errors)}）：")
        for item in result.errors[:20]:
            print(f"  - 第 {item['row']} 行：{item['reason']}")
        if len(result.errors) > 20:
            print(f"  … 另有 {len(result.errors) - 20} 条")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="通用平台对账单 dry-run 解析（不写库）")
    parser.add_argument("file", help="对账单文件路径（xlsx / csv / tsv）")
    parser.add_argument("--profile", default="", help="指定模板 key；缺省按内容自动识别")
    parser.add_argument("--limit", type=int, default=5, help="打印的明细行数，0 表示不打印")
    parser.add_argument("--json", action="store_true", help="输出完整 JSON（含规范行）")
    parser.add_argument("--no-raw", action="store_true", help="JSON 中不包含原始行列")
    args = parser.parse_args(argv)

    path = Path(args.file)
    try:
        content = path.read_bytes()
    except OSError as exc:
        print(f"无法读取文件：{exc}", file=sys.stderr)
        return 1

    try:
        result = parse_statement(
            content,
            filename=path.name,
            profile=args.profile or None,
            include_raw=not args.no_raw,
        )
    except (StatementParseError, StatementReadError, ProfileError) as exc:
        print(f"解析失败：{exc}", file=sys.stderr)
        return 1

    if args.json:
        payload = result.to_dict(
            include_rows=True,
            include_raw=not args.no_raw,
            limit=args.limit or None,
        )
        print(json.dumps(payload, ensure_ascii=False, indent=2))
    else:
        _print_human(result, args.limit)

    return 2 if result.errors else 0


if __name__ == "__main__":
    raise SystemExit(main())
