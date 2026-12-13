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
        if text.strip():
            return [text]
        return []

    # 所有自然边界都试过了，最后才用固定窗口。
    if not separators:
        chunks = []
        step = size - overlap
        for start in range(0, len(text) - overlap, step):
            chunks.append(text[start:start + size])
        return chunks

    separator = separators[0]
    remaining = separators[1:]
    pieces = text.split(separator)
    if len(pieces) == 1:
        return _recursive_text(text, size, overlap, remaining)

    chunks = []
    current = ""
    for index, piece in enumerate(pieces):
        # split 会去掉分隔符，原来的标点和换行要补回去。
        if index < len(pieces) - 1:
            piece += separator
        if not piece:
            continue

        if len(current) + len(piece) <= size:
            current += piece
            continue

        if current.strip():
            chunks.append(current)

        # 这一段本身就放不下，继续按更细的边界拆，最后一块留着接下文。
        if len(piece) > size:
            parts = _recursive_text(piece, size, overlap, remaining)
            current = ""
            if parts:
                chunks.extend(parts[:-1])
                current = parts[-1]
            continue

        # 先给新段留够空间，再从上一块末尾取重叠文字。
        take = min(overlap, size - len(piece))
        if take > 0:
            current = current[-take:] + piece
        else:
            current = piece

    if current.strip():
        chunks.append(current)
    return chunks


def _escape_cell(value):
    value = value.replace("\\", r"\\")
    value = value.replace("|", r"\|")
    value = value.replace("\r\n", "\n")
    return value.replace("\n", r"\n")


def _split_long_row(cells, row_number, prefix, size, overlap):
    """超长行逐列切分。优先保留表头和行列号，空间不足时先省略表头。"""
    chunks = []
    for column_number, cell in enumerate(cells, 1):
        if not cell:
            continue
        position = f"第{row_number}行第{column_number}列："
        context = prefix + position
        if len(context) >= size:
            context = position
        if len(context) >= size:
            context = ""

        room = size - len(context)
        parts = _recursive_text(cell, room, min(overlap, room - 1))
        for part in parts:
            chunks.append(context + part)
    return chunks


def _split_table(element, size, overlap):
    header_lines = []
    for row in element["headers"]:
        cells = [_escape_cell(value) for value in row]
        header_lines.append(" | ".join(cells))
    headers = "\n".join(header_lines)
    rows = element["rows"]
    if not rows:
        return _recursive_text(headers, size, overlap)
    if len(headers) >= size - 1:
        # 表头占满窗口时单独切分，剩余数据行不再重复表头。
        body = element.copy()
        body["headers"] = []
        return _recursive_text(headers, size, overlap) + _split_table(body, size, overlap)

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
            chunks.extend(_split_long_row(cells, row_number, prefix, size, overlap))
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
        metadata = {}
        for key, value in element["metadata"].items():
            if value:
                metadata[key] = value

        if metadata["content_type"] == "table":
            metadata["has_header"] = bool(element["headers"])
            parts = _split_table(element, chunk_size, chunk_overlap)
        else:
            section = metadata.get("section_path")
            # 章节路径过长时只放进元数据，避免它占用一半以上的正文空间。
            prefix = ""
            if section and len(section) < chunk_size // 2:
                prefix = section + "\n"
            room = chunk_size - len(prefix)
            overlap = min(chunk_overlap, room - 1)
            text = element["content"].strip("\n")
            parts = []
            for piece in _recursive_text(text, room, overlap):
                if piece.strip():
                    parts.append(prefix + piece.strip("\n"))

        for part in parts:
            if part.strip():
                # 每个块独立保存自己的编号，不能共用可修改的字典。
                chunk_metadata = metadata.copy()
                chunk_metadata["chunk_index"] = len(chunks)
                chunks.append({"content": part, "metadata": chunk_metadata})
    return chunks
