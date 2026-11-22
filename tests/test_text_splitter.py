import unittest

from utils.text_splitter import split_text


class TestTextSplitter(unittest.TestCase):
    def test_short_paragraphs_before_long_paragraph_keep_original_order(self):
        """短段落后面跟超长段落时，Chunk顺序必须和原文一致"""
        text = "短标题\n\n短正文\n\n" + ("长" * 400)

        chunks = split_text(
            text,
            chunk_size=350,
            chunk_overlap=50
        )

        self.assertTrue(chunks[0].startswith("短标题"))
        self.assertIn("短正文", chunks[0])
        self.assertTrue(chunks[1].startswith("长"))

    def test_every_chunk_does_not_exceed_chunk_size(self):
        """任何Chunk都不能超过chunk_size"""
        text = "第一段\n\n" + ("A" * 400) + "\n\n" + ("B" * 340)

        chunks = split_text(
            text,
            chunk_size=350,
            chunk_overlap=50
        )

        for chunk in chunks:
            self.assertLessEqual(len(chunk), 350)


if __name__ == "__main__":
    unittest.main()