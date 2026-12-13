import re

import jieba


def split_search_terms(text: str) -> list[str]:
    """中文使用 Jieba 搜索模式，英文术语和连接符编号保留原形。"""
    terms = []
    for part in re.findall(r"[A-Za-z0-9_]+(?:[-.][A-Za-z0-9_]+)*|[\u3400-\u9fff]+", text):
        if part.isascii():
            terms.append(part.lower())
        else:
            terms.extend(jieba.cut_for_search(part, HMM=False))
    return terms
