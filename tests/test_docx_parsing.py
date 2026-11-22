import unittest
from io import BytesIO
from pathlib import Path

from docx import Document as WordDocument
from docx.table import Table

from utils.document_parser import extract_document, get_docx_table_text


def document_to_bytes(document):
    file_buffer = BytesIO()
    document.save(file_buffer)
    return file_buffer.getvalue()


class TestDocxParsing(unittest.TestCase):

    def test_paragraph_table_paragraph_order(self):
        document = WordDocument()

        document.add_paragraph("段落A")

        table = document.add_table(rows=1, cols=2)
        table.cell(0, 0).text = "单元格A"
        table.cell(0, 1).text = "单元格B"

        document.add_paragraph("段落B")

        text = extract_document(
            "order.docx",
            document_to_bytes(document)
        )

        self.assertLess(
            text.index("段落A"),
            text.index("单元格A")
        )

        self.assertLess(
            text.index("单元格B"),
            text.index("段落B")
        )

    def test_two_rows_three_columns_and_empty_cell(self):
        document = WordDocument()

        table = document.add_table(rows=2, cols=3)

        values = [
            ["A1", "", "C1"],
            ["A2", "B2", "C2"]
        ]

        for row_index, row_values in enumerate(values):
            for column_index, value in enumerate(row_values):
                table.cell(row_index, column_index).text = value

        table_text = get_docx_table_text(table)

        self.assertIn("A1 |  | C1", table_text)
        self.assertIn("A2 | B2 | C2", table_text)

    def test_empty_table_returns_empty_text(self):
        document = WordDocument()

        table = document.add_table(rows=2, cols=2)

        self.assertEqual(
            get_docx_table_text(table),
            ""
        )

    def test_headings_are_kept_as_normal_text(self):
        document = WordDocument()

        document.add_paragraph("第一阶段：基础")
        document.add_paragraph("第12天：内容")
        document.add_paragraph("普通正文")

        text = extract_document(
            "headings.docx",
            document_to_bytes(document)
        )

        self.assertIn("第一阶段：基础", text)
        self.assertIn("第12天：内容", text)
        self.assertIn("普通正文", text)

    def test_high_level_api_returns_paragraph_and_table(self):
        document = WordDocument()

        document.add_paragraph("段落")
        document.add_table(rows=1, cols=1)

        blocks = list(document.iter_inner_content())

        self.assertEqual(len(blocks), 2)
        self.assertFalse(isinstance(blocks[0], Table))
        self.assertTrue(isinstance(blocks[1], Table))

    def test_real_docx_keeps_table_in_original_order(self):
        """
        使用项目自带的真实DOCX测试：
        段落、表格、段落的顺序在解析后必须保持一致。
        """

        fixture_path = (
            Path(__file__).parent
            / "fixtures"
            / "rag_eval"
            / "rag_eval_table.docx"
        )

        self.assertTrue(
            fixture_path.exists(),
            f"测试文件不存在: {fixture_path}"
        )

        document = WordDocument(fixture_path)

        blocks = list(document.iter_inner_content())

        # 找到第一个包含内容的表格。
        table_index = -1
        table_text = ""

        for index, block in enumerate(blocks):
            if isinstance(block, Table):
                current_table_text = get_docx_table_text(block)

                if current_table_text:
                    table_index = index
                    table_text = current_table_text
                    break

        self.assertNotEqual(
            table_index,
            -1,
            "真实DOCX中没有找到有效表格"
        )

        # 找到表格前最近的非空段落。
        previous_text = ""

        for index in range(table_index - 1, -1, -1):
            block = blocks[index]

            if not isinstance(block, Table):
                text = block.text.strip()

                if text:
                    previous_text = text
                    break

        self.assertTrue(
            previous_text,
            "没有找到表格前的正文"
        )

        # 找到表格后最近的非空段落。
        next_text = ""

        for block in blocks[table_index + 1:]:
            if not isinstance(block, Table):
                text = block.text.strip()

                if text:
                    next_text = text
                    break

        self.assertTrue(
            next_text,
            "没有找到表格后的正文"
        )

        # 使用真实文件重新走项目解析函数。
        with open(fixture_path, "rb") as file:
            file_content = file.read()

        extracted_text = extract_document(
            "rag_eval_table.docx",
            file_content
        )

        # 从表格中找一条真实命令作为定位标记。
        command_line = ""

        for line in table_text.splitlines():
            if line.startswith("git "):
                command_line = line
                break

        self.assertTrue(
            command_line,
            "表格中没有找到git命令"
        )

        # 最终验证：
        # 表格前正文 < 表格命令 < 表格后正文
        self.assertLess(
            extracted_text.index(previous_text),
            extracted_text.index(command_line)
        )

        self.assertLess(
            extracted_text.index(command_line),
            extracted_text.index(next_text)
        )


if __name__ == "__main__":
    unittest.main()