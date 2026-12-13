from io import BytesIO
from unittest import TestCase

from docx import Document
from openpyxl import Workbook
from openpyxl.worksheet.table import Table
from pypdf import PdfReader, PdfWriter

from tools import rag_tool
from utils import document_parser, text_splitter


def save(obj):
    data = BytesIO()
    obj.save(data)
    return data.getvalue()


def chunks(name, data, size=350):
    return text_splitter.split_document(document_parser.parse_document(name, data), size, 15)


class StructuredChunksTest(TestCase):
    def test_text_keeps_boundary_and_separate_metadata(self):
        elements = document_parser.parse_document("note.txt", "甲乙丙。丁戊己。庚辛".encode())
        chunks = text_splitter.split_document(elements, 6, 2)
        self.assertEqual([c["content"] for c in chunks], ["甲乙丙。", "丙。丁戊己。", "己。庚辛"])
        self.assertEqual([c["metadata"]["chunk_index"] for c in chunks], [0, 1, 2])

    def test_unbroken_text_stops_at_end(self):
        self.assertEqual(text_splitter._recursive_text("abcdefgh", 5, 2), ["abcde", "defgh"])


    def test_markdown_heading_path_fences_and_long_body(self):
        data = ("# 主章\n## 空章\n## 实操\n~~~python\n# 只是注释\n~~~\n"
                + "句子需要有停顿。" * 55 + "\n## 下一节\n只属于下一节").encode()
        result = chunks("guide.md", data, 100)
        self.assertGreater(len(result), 3)
        self.assertTrue(all(len(chunk["content"]) <= 100 for chunk in result))
        self.assertTrue(all(chunk["metadata"]["section_path"] == "主章/实操" for chunk in result[:-1]))
        self.assertIn("# 只是注释", result[0]["content"])
        self.assertEqual(result[-1]["metadata"]["section_path"], "主章/下一节")

    def test_docx_body_and_table_follow_original_order(self):
        doc = Document()
        doc.add_heading("设备", 1)
        doc.add_paragraph("前文")
        row = doc.add_table(rows=1, cols=2).rows[0]
        row.cells[0].text = "机柜"
        row.cells[1].text = "数量"
        doc.add_paragraph("后文")
        result = chunks("equipment.docx", save(doc))
        self.assertEqual([c["metadata"]["content_type"] for c in result], ["text", "table", "text"])
        self.assertTrue(all(c["metadata"]["section_path"] == "设备" for c in result))
        self.assertIn("机柜", result[1]["content"])

    def test_xlsx_preserves_gaps_and_only_repeats_verified_header(self):
        book = Workbook()
        ws = book.active
        ws.title = "工单"
        ws.append(["十月工单"])
        ws.merge_cells("A1:C1")
        ws.append(["编号", "责任人", "数量"])
        for n in range(12):
            ws.append([f"T-{n:02}", None, 3])
        ws.add_table(Table(displayName="Tickets", ref="A2:C14"))
        book.create_sheet("无表头").append(["项目甲", None, 7])

        result = chunks("tickets.xlsx", save(book), 65)
        first_sheet = [c for c in result if c["metadata"]["sheet_name"] == "工单"]
        table_chunks = [c for c in first_sheet if c["metadata"].get("has_header")]
        self.assertGreater(len(table_chunks), 1)
        self.assertTrue(all("编号 | 责任人 | 数量" in c["content"] for c in table_chunks))
        self.assertIn("T-00 |  | 3", table_chunks[0]["content"])
        self.assertEqual(first_sheet[0]["metadata"]["merged_ranges"], ["A1:C1"])
        self.assertFalse(result[-1]["metadata"].get("has_header"))

    def test_pdf_keeps_page_and_uses_exact_bookmark_only(self):
        from pathlib import Path
        fixture = next(Path(__file__).parent.rglob("rag_eval_pages.pdf"))
        pdf = PdfReader(fixture)
        title = pdf.pages[0].extract_text(extraction_mode="layout").strip().splitlines()[0].strip()
        writer = PdfWriter(clone_from=pdf)
        writer.add_outline_item(title, 0)
        writer.add_outline_item("不存在于正文的标题", 1)
        data = BytesIO()
        writer.write(data)
        result = chunks("pages.pdf", data.getvalue())
        self.assertEqual(result[0]["metadata"]["page_number"], 1)
        self.assertEqual(result[0]["metadata"]["section_path"], title)
        self.assertIn(2, {c["metadata"]["page_number"] for c in result})
        self.assertFalse(any(c["metadata"].get("section_path") == "不存在于正文的标题" for c in result))


class HybridTest(TestCase):
    def test_keyword_order_deduplication_and_limit(self):
        query = "OR or A-1 A-1 " + " ".join(str(i) for i in range(40))
        words = rag_tool._keyword_query(query).split(" OR ")
        self.assertEqual(words[:3], ['"or"', '"a-1"', '"0"'])
        self.assertEqual(len(words), 32)
        self.assertEqual(words[-1], '"29"')


    def test_rank_fusion_uses_id_and_keeps_single_route_hits(self):
        dense = [(3, "dense", None), (2, "shared", {"source": "s"}), (1, "same text", {})]
        sparse = [(2, "shared", {"source": "s"}), (4, "same text", {})]
        fused = rag_tool.fuse_rankings(dense, sparse)
        self.assertEqual([r[0] for r in fused], [2, 3, 4, 1])
        self.assertEqual(rag_tool.fuse_rankings([], sparse), sparse)
        self.assertEqual(rag_tool.fuse_rankings(dense, []), dense)
        self.assertEqual(rag_tool.fuse_rankings([], []), [])



class SourceContextTest(TestCase):
    def test_title_only_files_have_searchable_content(self):
        md = "# 只有标题\n## 安装说明".encode()
        word = Document()
        word.add_heading("安装说明", 1)
        for name, data in (("title.md", md), ("title.docx", save(word))):
            with self.subTest(name=name):
                self.assertIn("安装说明", chunks(name, data)[0]["content"])

    def test_oversized_table_cell_keeps_row_and_column_identity(self):
        table = {
            "headers": [["编号", "备注"]],
            "rows": [["R-21", "内部资料 | 变更说明\n" * 35]],
            "metadata": {"content_type": "table"},
        }
        result = text_splitter.split_document([table], 80, 10)
        self.assertGreater(len(result), 2)
        self.assertIn("第1行第1列", result[0]["content"])
        self.assertTrue(all("第1行第2列" in c["content"] for c in result[1:]))
        self.assertTrue(all("编号 | 备注" in c["content"] for c in result))
        self.assertTrue(all(len(c["content"]) <= 80 for c in result))
        self.assertIn(r"\|", result[1]["content"])

    def test_reference_includes_source_position(self):
        item = {"source": "guide.pdf", "content": "来源上下文", "page_number": 3}
        reference = rag_tool.format_reference(item)
        self.assertIn("guide.pdf", reference)
        self.assertIn("第3页", reference)
        self.assertTrue(reference.endswith("来源上下文"))
