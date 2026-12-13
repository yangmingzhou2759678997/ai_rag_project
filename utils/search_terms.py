import re

import jieba


def split_search_terms(text: str) -> list[str]:
    """中文使用 Jieba 搜索模式，英文术语和连接符编号保留原形。"""
    # 前两段一起识别英文、数字和带连接符的编号，最后一段匹配中文。
    pattern = (
        r"[A-Za-z0-9_]+"
        r"(?:[-.][A-Za-z0-9_]+)*"
        r"|[\u3400-\u9fff]+"
    )
    terms = []
    for part in re.findall(pattern, text):
        if part.isascii():
            terms.append(part.lower())
        else:
            terms.extend(jieba.cut_for_search(part, HMM=False))
    return terms
