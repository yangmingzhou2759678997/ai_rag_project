import re

from utils.logger import logger


def split_text(text: str, chunk_size: int = 350, chunk_overlap: int = 50) -> list[str]:
    """优先按自然段落切分，超长段落再按固定长度切分。"""
    if not text or not text.strip():
        return []

    if chunk_size <= 0:
        raise ValueError("chunk_size 必须大于 0")

    if chunk_overlap < 0 or chunk_overlap >= chunk_size:
        raise ValueError("chunk_overlap 必须大于等于 0，并且小于 chunk_size")

    # 先按照自然段落切分。
    paragraphs = re.split(r"\n\s*\n", text)

    chunks = []
    current_chunk = ""

    for para in paragraphs:
        # 清理段落内部多余空白。
        para = re.sub(r"\s+", " ", para).strip()

        if not para:
            continue

        # 如果单个段落本身已经超过 chunk_size，
        # 必须先保存前面已经积累的内容，保证原文顺序不会被打乱。
        if len(para) > chunk_size:
            if current_chunk:
                chunks.append(current_chunk.strip())
                current_chunk = ""

            start = 0
            step = chunk_size - chunk_overlap

            while start < len(para):
                end = start + chunk_size
                sub_chunk = para[start:end].strip()

                if sub_chunk:
                    chunks.append(sub_chunk)

                # 已经切到段落末尾，不需要继续计算下一块。
                if end >= len(para):
                    break

                start += step

            continue

        # 当前块还是空的，直接用当前段落开始一个新块。
        if not current_chunk:
            current_chunk = para
            continue

        # 尝试把当前段落加入已有块。
        candidate = current_chunk + "\n" + para

        # 没超过 chunk_size，可以继续合并。
        if len(candidate) <= chunk_size:
            current_chunk = candidate
            continue

        # 超过上限，先保存已经完成的当前块。
        chunks.append(current_chunk.strip())

        # 新块尽量保留上一块末尾的一部分内容作为 overlap。
        # 同时保证加入 overlap 以后，新块仍然不会超过 chunk_size。
        overlap_text = ""

        if chunk_overlap > 0:
            available_overlap = chunk_size - len(para) - 1

            if available_overlap > 0:
                overlap_length = min(chunk_overlap, available_overlap)
                overlap_text = current_chunk[-overlap_length:].strip()

        if overlap_text:
            current_chunk = overlap_text + "\n" + para
        else:
            current_chunk = para

    # 保存最后一个还没有写入 chunks 的块。
    if current_chunk:
        chunks.append(current_chunk.strip())

    logger.info(f" 语义切分完毕：共切出 {len(chunks)} 块高质量片段。")

    return chunks