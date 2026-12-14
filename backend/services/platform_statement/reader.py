# Copyright (c) 2026 芥子星辰（杭州）智能科技有限公司
# Licensed under the SoloBooks License v2.0.

"""把 CSV / XLSX 对账单读取为统一的 ``SheetData``，不涉及任何平台字段假设。

安全边界（对账单是外部不可信文件）：

- 拒绝含宏的文件（``.xlsm`` / zip 内出现 ``vbaProject.bin``）；
- 限制压缩包解压体积与单表行数，防 zip bomb / 超大文件拖垮进程；
- 只读 ``data_only``，不执行公式；
- 对齐导出工具常见的假 ``dimension`` 元数据问题（``ws.reset_dimensions()``）。
"""
from __future__ import annotations

import csv
import io
import unicodedata
import warnings
import zipfile
from dataclasses import dataclass
from typing import Any, List

from openpyxl import load_workbook

MAX_FILE_BYTES = 30 * 1024 * 1024
MAX_UNCOMPRESSED_BYTES = 120 * 1024 * 1024
MAX_ROWS_PER_SHEET = 200_000

MACRO_EXTENSIONS = {"xlsm", "xltm"}
XLSX_EXTENSIONS = {"xlsx"}
CSV_EXTENSIONS = {"csv", "tsv", "txt"}
SUPPORTED_EXTENSIONS = XLSX_EXTENSIONS | CSV_EXTENSIONS


class StatementReadError(ValueError):
    """文件无法读取（格式不支持、含宏、超出安全限制等）。"""


@dataclass
class SheetData:
    title: str
    rows: List[List[Any]]


def file_extension(filename: str) -> str:
    name = (filename or "").strip().lower()
    return name.rsplit(".", 1)[-1] if "." in name else ""


def read_tabular(content: bytes, filename: str) -> List[SheetData]:
    """读取对账单文件，返回按工作表顺序排列的 ``SheetData`` 列表。"""
    if not content:
        raise StatementReadError("文件内容为空")
    if len(content) > MAX_FILE_BYTES:
        raise StatementReadError(
            f"文件过大（{len(content) / 1024 / 1024:.1f}MB），超过 {MAX_FILE_BYTES // 1024 // 1024}MB 限制"
        )

    extension = file_extension(filename)
    if extension in MACRO_EXTENSIONS:
        raise StatementReadError("暂不支持含宏的 Excel 文件，请另存为普通 .xlsx 后重新上传")
    if extension in XLSX_EXTENSIONS:
        return _read_xlsx(content)
    if extension in CSV_EXTENSIONS:
        return _read_csv(content, delimiter="\t" if extension == "tsv" else None)
    raise StatementReadError(
        f"暂不支持的文件类型：{extension or '未知'}；仅支持 xlsx / csv / tsv"
    )


def _read_xlsx(content: bytes) -> List[SheetData]:
    try:
        with zipfile.ZipFile(io.BytesIO(content)) as archive:
            names = archive.namelist()
            if any(name.lower().endswith("vbaproject.bin") for name in names):
                raise StatementReadError("文件包含宏，已拒绝解析")
            uncompressed = sum(item.file_size for item in archive.infolist())
            if uncompressed > MAX_UNCOMPRESSED_BYTES:
                raise StatementReadError("文件解压后体积异常，已拒绝解析")
    except zipfile.BadZipFile as exc:
        raise StatementReadError("不是有效的 xlsx 文件") from exc

    with warnings.catch_warnings():
        # 部分导出工具不写默认样式，openpyxl 会告警但不影响数据
        warnings.simplefilter("ignore", UserWarning)
        workbook = load_workbook(io.BytesIO(content), read_only=True, data_only=True)

    sheets: List[SheetData] = []
    try:
        for worksheet in workbook.worksheets:
            # 导出工具的 dimension 常是假的（例如全部标成 A1），必须重置后按实际内容扫描
            worksheet.reset_dimensions()
            rows: List[List[Any]] = []
            for index, row in enumerate(worksheet.iter_rows(values_only=True)):
                if index >= MAX_ROWS_PER_SHEET:
                    raise StatementReadError(
                        f"工作表「{worksheet.title}」超过 {MAX_ROWS_PER_SHEET} 行，已拒绝解析"
                    )
                rows.append(list(row))
            _trim_trailing_empty_rows(rows)
            sheets.append(SheetData(title=worksheet.title, rows=rows))
    finally:
        workbook.close()

    if not sheets:
        raise StatementReadError("工作簿中没有工作表")
    return sheets


def _read_csv(content: bytes, *, delimiter: str | None) -> List[SheetData]:
    text = _decode_csv(content)
    if delimiter is None:
        delimiter = _sniff_delimiter(text)
    reader = csv.reader(io.StringIO(text), delimiter=delimiter)
    rows: List[List[Any]] = []
    try:
        for index, row in enumerate(reader):
            if index >= MAX_ROWS_PER_SHEET:
                raise StatementReadError(f"文件超过 {MAX_ROWS_PER_SHEET} 行，已拒绝解析")
            rows.append(list(row))
    except csv.Error as exc:
        raise StatementReadError("CSV 格式有误，无法解析") from exc
    _trim_trailing_empty_rows(rows)
    # CSV 没有工作表概念，统一用一个逻辑名，便于和 xlsx 结果对齐
    name = "csv"
    return [SheetData(title=name, rows=rows)]


def _decode_csv(content: bytes) -> str:
    for encoding in ("utf-8-sig", "gb18030"):
        try:
            return content.decode(encoding)
        except UnicodeDecodeError:
            continue
    raise StatementReadError("文件编码无法识别（支持 UTF-8 / GB18030）")


def _sniff_delimiter(text: str) -> str:
    sample = text[:65536]
    first_line = next((line for line in sample.splitlines() if line.strip()), "")
    # 中文账单表头里逗号/制表符是主流；逐个计数比 Sniffer 更稳
    counts = {",": first_line.count(","), "\t": first_line.count("\t"), ";": first_line.count(";"), "|": first_line.count("|")}
    delimiter, count = max(counts.items(), key=lambda item: item[1])
    return delimiter if count > 0 else ","


def _trim_trailing_empty_rows(rows: List[List[Any]]) -> None:
    while rows and all(_is_blank(cell) for cell in rows[-1]):
        rows.pop()


def _is_blank(value: Any) -> bool:
    if value is None:
        return True
    if isinstance(value, str):
        return not unicodedata.normalize("NFKC", value).strip()
    return False
