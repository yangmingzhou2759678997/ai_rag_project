import os
import re
from io import BytesIO

from docx import Document as WordDocument
from docx.table import Table
from docx.text.paragraph import Paragraph
from openpyxl import load_workbook
from openpyxl.utils.cell import range_boundaries
from pypdf import PdfReader
from pypdf.errors import PdfReadError


def extract_text_file(file_content: bytes) -> str:
    """读取UTF-8编码的TXT或Markdown文件。"""
    try:
        return file_content.decode("utf-8-sig")
    except UnicodeDecodeError:
        raise ValueError("TXT或Markdown文件必须使用UTF-8编码")


def extract_pdf(file_content: bytes) -> str:
    """提取带文字层PDF中的文字，并保留简单的页面标记。"""
    pdf_reader = PdfReader(BytesIO(file_content))
    page_text_list = []

    for page_number, page in enumerate(pdf_reader.pages, start=1):
        page_text = page.extract_text(extraction_mode="layout")

        if page_text and page_text.strip():
            page_text_list.append(f"第{page_number}页：\n{page_text.strip()}")

    return "\n\n".join(page_text_list)


def get_docx_table_text(table: Table) -> str:
    """把DOCX表格按行转换成简单文本。"""
    row_text_list = []

    for row in table.rows:
        cell_text_list = []

        for cell in row.cells:
            cell_text_list.append(cell.text.strip())

        if any(cell_text_list):
            row_text_list.append(" | ".join(cell_text_list))

    if not row_text_list:
        return ""

    return "【表格】\n" + "\n".join(row_text_list)


def extract_docx(file_content: bytes) -> str:
    """使用python-docx高层API，按原顺序提取段落和表格。"""
    word_document = WordDocument(BytesIO(file_content))
    content_list = []

    for block in word_document.iter_inner_content():
        text = ""

        if isinstance(block, Paragraph):
            text = block.text.strip()
        elif isinstance(block, Table):
            text = get_docx_table_text(block)

        if text:
            content_list.append(text)

    return "\n\n".join(content_list)


def extract_xlsx(file_content: bytes) -> str:
    """按工作表和行读取XLSX单元格中的值。"""
    workbook = load_workbook(BytesIO(file_content), read_only=True, data_only=True)
    sheet_text_list = []

    try:
        for sheet in workbook.worksheets:
            row_text_list = []

            for row in sheet.iter_rows(values_only=True):
                cell_text_list = []

                for value in row:
                    if value is None:
                        cell_text_list.append("")
                    else:
                        cell_text_list.append(str(value).strip())

                while cell_text_list and not cell_text_list[-1]:
                    cell_text_list.pop()

                if any(cell_text_list):
                    row_text_list.append(" | ".join(cell_text_list))

            if row_text_list:
                sheet_text = f"【工作表：{sheet.title}】\n" + "\n".join(row_text_list)
                sheet_text_list.append(sheet_text)
    finally:
        workbook.close()

    return "\n\n".join(sheet_text_list)


def extract_document(file_name: str, file_content: bytes) -> str:
    """根据文件扩展名调用对应的文本提取函数。"""
    file_extension = os.path.splitext(file_name)[1].lower()

    if file_extension == ".txt" or file_extension == ".md":
        return extract_text_file(file_content)

    if file_extension == ".pdf":
        return extract_pdf(file_content)

    if file_extension == ".docx":
        return extract_docx(file_content)

    if file_extension == ".xlsx":
        return extract_xlsx(file_content)

    raise ValueError("当前只支持txt、md、pdf、docx、xlsx文件")


def _text_element(text, **metadata):
    return {"content": text, "metadata": {"content_type": "text", **metadata}}


def _table_element(rows, headers=None, **metadata):
    return {
        "rows": rows,
        "headers": headers or [],
        "metadata": {"content_type": "table", **metadata},
    }


def _set_heading(headings, level, title):
    """遇到新标题时，只保留它上面的父级。例如 1/2/3 遇到新的 2 后变成 1/新2。"""
    for old_level in list(headings):
        if old_level >= level:
            del headings[old_level]
    headings[level] = title


def parse_markdown(text):
    """按 ATX 标题分段，围栏代码中的 # 仍然属于正文。"""
    elements = []
    headings = {}
    lines = []
    title_lines = []
    fence = ""
    for line in text.splitlines():
        marker = re.match(r"^ {0,3}(\x60{3,}|~{3,})(.*)$", line)
        if fence:
            lines.append(line)
            # 结束围栏必须同符号、长度足够，且后面只有空白。
            if marker:
                closing = marker.group(1)
                tail = marker.group(2).strip()
                if closing[0] == fence[0] and len(closing) >= len(fence) and not tail:
                    fence = ""
            continue
        if marker:
            fence = marker.group(1)
            lines.append(line)
            continue
        heading = re.match(r"^ {0,3}(#{1,6})[ \t]+(.+?)\s*$", line)
        if not heading:
            lines.append(line)
            continue
        if any(line.strip() for line in lines):
            elements.append(_text_element("\n".join(lines), section_path="/".join(headings.values())))
        level = len(heading.group(1))
        title = re.sub(r"\s+#+$", "", heading.group(2)).strip()
        _set_heading(headings, level, title)
        title_lines.append(title)
        lines = []
    if any(line.strip() for line in lines):
        elements.append(_text_element("\n".join(lines), section_path="/".join(headings.values())))
    if not elements and title_lines:
        elements.append(_text_element("\n".join(title_lines), section_path="/".join(headings.values())))
    return elements


def _read_docx_table(table):
    """合并单元格只读一次，其余位置补空列，避免后面的数据错位。"""
    headers = []
    rows = []
    seen_cells = set()
    reading_headers = True
    for row in table.rows:
        values = [""] * row.grid_cols_before
        for cell in row.cells:
            if cell._tc in seen_cells:
                values.append("")
            else:
                values.append(cell.text.strip())
                seen_cells.add(cell._tc)
        values.extend([""] * row.grid_cols_after)

        # 只有从表格开头连续标为“重复标题”的行才算表头。
        if reading_headers:
            header_flag = row._tr.xpath(
                "./w:trPr/w:tblHeader[not(@w:val='0' or @w:val='false' or @w:val='off')]"
            )
            reading_headers = bool(header_flag)
        if not any(values):
            continue
        if reading_headers:
            headers.append(values)
        else:
            rows.append(values)
    return headers, rows


def parse_docx(file_content):
    elements = []
    headings = {}
    paragraphs = []
    title_lines = []
    document = WordDocument(BytesIO(file_content))
    for block in document.iter_inner_content():
        heading = None
        if isinstance(block, Paragraph) and block.style is not None:
            heading = re.fullmatch(r"Heading ([1-9])", block.style.name or "")
        if isinstance(block, Paragraph) and not heading:
            if block.text.strip():
                paragraphs.append(block.text.strip())
            continue
        section = "/".join(headings.values())
        if paragraphs:
            elements.append(_text_element("\n\n".join(paragraphs), section_path=section))
            paragraphs = []
        if heading and block.text.strip():
            level = int(heading.group(1))
            title = block.text.strip()
            _set_heading(headings, level, title)
            title_lines.append(title)
        elif isinstance(block, Table):
            headers, rows = _read_docx_table(block)
            if headers or rows:
                elements.append(_table_element(rows, headers, section_path=section))
    if paragraphs:
        elements.append(_text_element("\n\n".join(paragraphs), section_path="/".join(headings.values())))
    if not elements and title_lines:
        elements.append(_text_element("\n".join(title_lines), section_path="/".join(headings.values())))
    return elements


def _pdf_bookmarks(reader, outline, headings, parents=()):
    parent = parents
    for item in outline:
        if isinstance(item, list):
            _pdf_bookmarks(reader, item, headings, parent)
        else:
            title = (getattr(item, "title", None) or "").strip()
            parent = (*parents, title) if title else parents
            if title:
                try:
                    page_index = reader.get_destination_page_number(item)
                except (ValueError, TypeError, KeyError, PdfReadError):
                    continue
                if page_index is not None and page_index >= 0:
                    headings.setdefault(page_index, []).append((title, "/".join(parent)))


def parse_pdf(file_content):
    """页码始终保留。只把与页面独立文本行对应的书签当作标题。"""
    reader = PdfReader(BytesIO(file_content))
    headings, elements = {}, []
    try:
        _pdf_bookmarks(reader, reader.outline, headings)
    except (ValueError, TypeError, KeyError, PdfReadError, RecursionError):
        headings = {}
    section = ""
    for index, page in enumerate(reader.pages):
        text = page.extract_text(extraction_mode="layout") or ""
        lines = text.splitlines()
        page_metadata = {"page_number": index + 1}
        start = 0
        for title, path in headings.get(index, []):
            matches = [i for i, line in enumerate(lines) if line.strip() == title]
            if len(matches) != 1 or matches[0] < start:
                continue
            end = matches[0]
            if any(line.strip() for line in lines[start:end]):
                elements.append(_text_element("\n".join(lines[start:end]), section_path=section, **page_metadata))
            section, start = path, end + 1
        if any(line.strip() for line in lines[start:]):
            elements.append(_text_element("\n".join(lines[start:]), section_path=section, **page_metadata))
        elif start:
            elements.append(_text_element(lines[start - 1], section_path=section, **page_metadata))
    return elements


def parse_xlsx(file_content):
    """保留空列和合并区域，只有明确声明的一行 Excel 表头才重复。"""
    elements = []
    workbook = load_workbook(BytesIO(file_content), data_only=True)
    try:
        for sheet in workbook.worksheets:
            metadata = {"sheet_name": sheet.title}
            merged_ranges = sorted(str(region) for region in sheet.merged_cells.ranges)
            if merged_ranges:
                metadata["merged_ranges"] = merged_ranges
            header_row, last_row = None, None
            tables = list(sheet.tables.values())
            if len(tables) == 1 and tables[0].headerRowCount == 1:
                left, first, right, last = range_boundaries(tables[0].ref)
                if left == 1 and right >= sheet.max_column:
                    header_row, last_row = first, last

            rows, headers = [], []
            for index, row in enumerate(sheet.iter_rows(values_only=True), start=1):
                if index == header_row or (last_row is not None and index == last_row + 1):
                    if rows or headers:
                        elements.append(_table_element(rows, headers, **metadata))
                    rows, headers = [], []
                values = []
                for value in row:
                    if value is None:
                        values.append("")
                    else:
                        values.append(str(value).strip())
                if any(values):
                    if index == header_row:
                        headers = [values]
                    else:
                        rows.append(values)
            if rows or headers:
                elements.append(_table_element(rows, headers, **metadata))
    finally:
        workbook.close()
    return elements


def parse_document(file_name: str, file_content: bytes) -> list[dict]:
    """为上传入口提取有顺序的正文与表格元素。"""
    extension = os.path.splitext(file_name)[1].lower()
    if extension == ".md":
        return parse_markdown(extract_text_file(file_content))
    if extension == ".docx":
        return parse_docx(file_content)
    if extension == ".pdf":
        return parse_pdf(file_content)
    if extension == ".xlsx":
        return parse_xlsx(file_content)
    return [_text_element(extract_document(file_name, file_content))]
