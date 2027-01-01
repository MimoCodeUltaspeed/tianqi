"""PDF 文本尽力提取（L2）：zlib 解流 + Tj/TJ 操作符。

- 支持未加密、内容流 FlateDecode 的常见 PDF
- 加密/无文本/复杂字体编码 → 如实抛错或返回空，不装懂
"""
from __future__ import annotations

import re
import zlib


class PdfError(Exception):
    """PDF 提取失败；由 tools 转成 ERROR 回喂 LLM。"""


_STREAM_RE = re.compile(rb"<<(.*?)>>\s*stream\r?\n(.*?)\r?\nendstream",
                        re.S)
# 文本显示操作符：(...) Tj / [...] TJ / <hex> Tj
_TJ_RE = re.compile(rb"\((?:\\.|[^\\)])*\)|<[0-9A-Fa-f\s]+>")
_TEXT_OP_RE = re.compile(rb"(?:Tj|TJ)", re.S)


def _decode_pdf_string(raw: bytes) -> str:
    """PDF 字面串 → 文本。

    纯字节循环（零反斜杠字面量，避免转义经多层传递变形）：
    还原 \\n \\r \\t \\b \\f、\\( \\) \\\\ 与八进制 \\ddd；UTF-16BE BOM 感知。
    """
    if raw[:2] == bytes((0xFE, 0xFF)):
        return raw[2:].decode("utf-16-be", "replace")
    bs = 0x5C
    escapes = {ord("n"): 10, ord("r"): 13, ord("t"): 9,
               ord("f"): 12, ord("b"): 8}
    paren_l, paren_r = ord("("), ord(")")
    out = bytearray()
    i, n = 0, len(raw)
    while i < n:
        c = raw[i]
        if c == bs and i + 1 < n:
            nxt = raw[i + 1]
            if nxt in escapes:
                out.append(escapes[nxt])
                i += 2
                continue
            if nxt in (paren_l, paren_r, bs):
                out.append(nxt)
                i += 2
                continue
            if ord("0") <= nxt <= ord("7"):  # 八进制字节
                j = i + 1
                digits = bytearray()
                while (j < n and len(digits) < 3
                       and ord("0") <= raw[j] <= ord("7")):
                    digits.append(raw[j])
                    j += 1
                out.append(int(digits.decode("ascii"), 8) & 0xFF)
                i = j
                continue
            out.append(nxt)  # 未知转义：去掉反斜杠保留原字节
            i += 2
            continue
        out.append(c)
        i += 1
    data = bytes(out)
    try:
        return data.decode("utf-8")  # UTF-8 内容流（含中文）优先
    except UnicodeDecodeError:
        return data.decode("latin-1", "replace")  # WinAnsi/单字节兜底


def extract(data: bytes) -> str:
    """从 PDF 字节流提取文本；失败抛 PdfError。"""
    if not data.startswith(b"%PDF-"):
        raise PdfError("不是 PDF 文件（缺少 %PDF 头）")
    if b"/Encrypt" in data:
        raise PdfError("加密 PDF 不支持，请先解密")

    chunks = []
    for m in _STREAM_RE.finditer(data):
        dict_part, stream = m.group(1), m.group(2)
        if b"FlateDecode" in dict_part:
            try:
                stream = zlib.decompress(stream)
            except zlib.error:
                continue  # 非 zlib 或损坏流 → 跳过（图片等）
        elif b"DCTDecode" in dict_part or b"JPXDecode" in dict_part                 or b"CCITTFaxDecode" in dict_part:
            continue  # 图片流
        # 只处理像内容流的（含文本操作符）
        if not _TEXT_OP_RE.search(stream):
            continue
        for tm in _TJ_RE.finditer(stream):
            token = tm.group(0)
            if token.startswith(b"("):
                text = _decode_pdf_string(token[1:-1])
            else:  # 十六进制串 → UTF-16BE 尝试，失败按 latin-1
                hexstr = re.sub(rb"\s", b"", token[1:-1])
                if len(hexstr) % 2:
                    hexstr += b"0"
                try:
                    raw = bytes.fromhex(hexstr.decode("ascii"))
                except ValueError:
                    continue
                if raw.startswith(b"\xfe\xff"):
                    text = raw[2:].decode("utf-16-be", "replace")
                else:
                    text = raw.decode("latin-1", "replace")
            if text.strip():
                chunks.append(text)
        chunks.append("\n")  # 流边界

    result = "".join(chunks)
    # 压缩空白
    result = re.sub(r"[ \t]+", " ", result)
    result = re.sub(r"\n{3,}", "\n\n", result).strip()
    if not result:
        raise PdfError("未提取到文本（可能为纯图片扫描件或特殊编码）")
    return result
