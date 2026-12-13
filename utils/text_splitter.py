import re

from utils.logger import logger


def split_text(text: str, chunk_size: int = 300, chunk_overlap: int = 30) -> list[str]:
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

def _recursive_text(text, size, overlap, separators=("\n\n", "\n", "。", "！", "？", "；", ". ", " ")):
    """超长正文先找较自然的边界，找不到才退回固定字符。"""
    if len(text) <= size:
        return [text] if text.strip() else []
    if not separators:
        return [text[start:start + size] for start in range(0, len(text) - overlap, size - overlap)]

    pieces = text.split(separators[0])
    if len(pieces) == 1:
        return _recursive_text(text, size, overlap, separators[1:])
    chunks, current = [], ""
    for index, piece in enumerate(pieces):
        if index < len(pieces) - 1:
            piece += separators[0]
        if not piece:
            continue
        if len(current) + len(piece) > size:
            if current.strip():
                chunks.append(current)
            take = min(overlap, max(0, size - len(piece)))
            current = (current[-take:] if take else "") + piece
            if len(current) > size:
                parts = _recursive_text(current, size, overlap, separators[1:])
                chunks.extend(parts[:-1])
                current = parts[-1] if parts else ""
        else:
            current += piece
    if current.strip():
        chunks.append(current)
    return chunks


def _escape_cell(value):
    return value.replace("\\", r"\\").replace("|", r"\|").replace("\r\n", "\n").replace("\n", r"\n")


def _split_table(element, size, overlap):
    headers = "\n".join(" | ".join(_escape_cell(value) for value in row) for row in element["headers"])
    rows = element["rows"]
    if not rows:
        return _recursive_text(headers, size, overlap)
    if len(headers) >= size - 1:
        return _recursive_text(headers, size, overlap) + _split_table(
            {**element, "headers": []}, size, overlap
        )

    prefix = headers + "\n" if headers else ""
    room = size - len(prefix)
    chunks, current = [], ""
    for row_number, values in enumerate(rows, 1):
        cells = [_escape_cell(value) for value in values]
        row = " | ".join(cells)
        if len(row) > room:
            if current:
                chunks.append(prefix + current)
                current = ""
            # 长单元格的每个续片都带数据行、列序号，避免备注被误读成另一列。
            for column_number, cell in enumerate(cells, 1):
                if not cell:
                    continue
                column_prefix = f"第{row_number}行第{column_number}列："
                context = prefix + column_prefix if len(prefix + column_prefix) < size else column_prefix
                if len(context) >= size:
                    context = ""
                cell_room = size - len(context)
                for part in _recursive_text(cell, cell_room, min(overlap, cell_room - 1)):
                    chunks.append(context + part)
            continue
        candidate = f"{current}\n{row}" if current else row
        if len(candidate) > room:
            chunks.append(prefix + current)
            current = row
        else:
            current = candidate
    if current:
        chunks.append(prefix + current)
    return chunks


def split_document(elements: list[dict], chunk_size: int, chunk_overlap: int) -> list[dict]:
    """按元素类型分流，并用统一结构返回 Chunk。"""
    if chunk_size <= 0 or not 0 <= chunk_overlap < chunk_size:
        raise ValueError("切分参数必须满足 0 <= overlap < size")
    chunks = []
    for element in elements:
        metadata = {key: value for key, value in element["metadata"].items() if value}
        if metadata["content_type"] == "table":
            metadata["has_header"] = bool(element["headers"])
            parts = _split_table(element, chunk_size, chunk_overlap)
        else:
            section = metadata.get("section_path")
            prefix = section + "\n" if section and len(section) < chunk_size // 2 else ""
            room = chunk_size - len(prefix)
            parts = [
                prefix + part.strip("\n") for part in _recursive_text(
                    element["content"].strip("\n"), room, min(chunk_overlap, room - 1)
                ) if part.strip()
            ]
        for part in parts:
            if part.strip():
                chunks.append({"content": part, "metadata": {**metadata, "chunk_index": len(chunks)}})
    return chunks
