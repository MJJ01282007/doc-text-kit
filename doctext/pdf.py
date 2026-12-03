# -*- coding: utf-8 -*-
"""PDF 文本层抽取：纯标准库实现，pypdf / pdfminer.six 存在时优先使用。

内置解析器的边界：
  * 对象用 `N G obj ... endobj` 扫描得到，不依赖 xref（xref 坏掉的 PDF 也能读）；
  * 支持 /ObjStm 对象流、FlateDecode / ASCIIHexDecode / ASCII85Decode；
  * 文本按内容流算子走：BT/ET、Tf、TL、Td/TD/Tm/T*、Tj/TJ/'/"；
  * 字形到 Unicode 走 /ToUnicode CMap（codespacerange + bfchar + bfrange），
    没有 CMap 的简单字体按 cp1252 兜底，Type0 无 CMap 的记为「无法解码」；
  * 加密 PDF、需要 JPX/CCITT 解码的图像不在处理范围，会明确给出下一步提示。
"""

import base64
import os
import re
import struct
import zlib

__all__ = [
    "PDFError",
    "Document",
    "extract_pdf",
    "extract_text_pages",
    "page_images",
    "needs_ocr",
    "text_quality",
    "render_page_png",
]

WHITESPACE = b"\x00\t\n\x0c\r "
DELIM = b"()<>[]{}/%"


class PDFError(Exception):
    """PDF 解析失败。"""


# --------------------------------------------------------------------------
# 词法
# --------------------------------------------------------------------------
class Name(str):
    """PDF 名字对象（/Foo），值不含前导斜杠。"""


class PdfString(bytes):
    """PDF 字符串对象（(..) 或 <..>）。"""


class Op(bytes):
    """内容流里的算子（Tj / TJ / Td ...）。"""


class Ref(object):
    """间接引用 N G R。"""

    __slots__ = ("num", "gen")

    def __init__(self, num, gen):
        self.num = num
        self.gen = gen

    def __repr__(self):
        return "Ref(%d,%d)" % (self.num, self.gen)

    def __eq__(self, other):
        return isinstance(other, Ref) and other.num == self.num

    def __hash__(self):
        return hash(("Ref", self.num))


def _skip_ws(s, i):
    n = len(s)
    while i < n:
        c = s[i:i + 1]
        if c in WHITESPACE:
            i += 1
        elif c == b"%":
            j = s.find(b"\n", i)
            i = n if j < 0 else j + 1
        else:
            break
    return i


_LIT_ESC = {
    b"n": b"\n", b"r": b"\r", b"t": b"\t", b"b": b"\b",
    b"f": b"\f", b"(": b"(", b")": b")", b"\\": b"\\",
}


def _parse_literal(s, i):
    i += 1
    depth = 1
    out = bytearray()
    n = len(s)
    while i < n:
        c = s[i:i + 1]
        if c == b"\\":
            nxt = s[i + 1:i + 2]
            if nxt in _LIT_ESC:
                out += _LIT_ESC[nxt]
                i += 2
            elif nxt and nxt in b"01234567":
                m = re.match(rb"[0-7]{1,3}", s[i + 1:i + 4])
                out.append(int(m.group(0), 8) & 0xFF)
                i += 1 + len(m.group(0))
            elif nxt == b"\r":
                i += 3 if s[i + 2:i + 3] == b"\n" else 2
            elif nxt == b"\n":
                i += 2
            else:
                out += nxt
                i += 2
            continue
        if c == b"(":
            depth += 1
        elif c == b")":
            depth -= 1
            if depth == 0:
                return PdfString(bytes(out)), i + 1
        out += c
        i += 1
    raise PDFError("字符串未闭合")


def parse_value(s, i):
    """解析一个 PDF 值，返回 (值, 下一个位置)。"""
    i = _skip_ws(s, i)
    if i >= len(s):
        raise PDFError("意外结束")
    c = s[i:i + 1]
    if c == b"<":
        if s[i:i + 2] == b"<<":
            i += 2
            d = {}
            while True:
                i = _skip_ws(s, i)
                if i >= len(s):
                    raise PDFError("字典未闭合")
                if s[i:i + 2] == b">>":
                    return d, i + 2
                if s[i:i + 1] != b"/":
                    raise PDFError("字典键不是名字")
                k, i = parse_value(s, i)
                v, i = parse_value(s, i)
                d[str(k)] = v
        j = s.find(b">", i)
        if j < 0:
            raise PDFError("十六进制串未闭合")
        hx = re.sub(rb"[^0-9A-Fa-f]", b"", s[i + 1:j])
        if len(hx) % 2:
            hx += b"0"
        return PdfString(bytes.fromhex(hx.decode())), j + 1
    if c == b"[":
        i += 1
        arr = []
        while True:
            i = _skip_ws(s, i)
            if i >= len(s):
                raise PDFError("数组未闭合")
            if s[i:i + 1] == b"]":
                return arr, i + 1
            v, i = parse_value(s, i)
            arr.append(v)
    if c == b"(":
        return _parse_literal(s, i)
    if c == b"/":
        j = i + 1
        while j < len(s) and s[j:j + 1] not in WHITESPACE and s[j:j + 1] not in DELIM:
            j += 1
        return Name(s[i + 1:j].decode("latin-1")), j
    # 数字 / 关键字 / 算子
    j = i
    while j < len(s) and s[j:j + 1] not in WHITESPACE and s[j:j + 1] not in DELIM:
        j += 1
    tok = s[i:j]
    if not tok:
        raise PDFError("空 token")
    if re.fullmatch(rb"[+-]?\d+", tok):
        # 可能是 "N G R"
        k = _skip_ws(s, j)
        if k > j:
            m = re.match(rb"(\d{1,5})\s+R(?![A-Za-z])", s[k:k + 24])
            if m:
                return Ref(int(tok), int(m.group(1))), k + m.end()
        return int(tok), j
    if re.fullmatch(rb"[+-]?(?:\d+\.\d*|\.\d+)", tok):
        return float(tok), j
    if tok == b"true":
        return True, j
    if tok == b"false":
        return False, j
    if tok == b"null":
        return None, j
    return Op(tok), j


# --------------------------------------------------------------------------
# 流解码
# --------------------------------------------------------------------------
def _decode_bytes(data, filter_name):
    if filter_name in ("FlateDecode", "Fl"):
        try:
            return zlib.decompress(data)
        except zlib.error:
            try:
                return zlib.decompress(data, -15)
            except zlib.error:
                return b""
    if filter_name in ("ASCIIHexDecode", "AHx"):
        hx = re.sub(rb"[^0-9A-Fa-f]", b"", data.split(b">")[0])
        if len(hx) % 2:
            hx += b"0"
        try:
            return bytes.fromhex(hx.decode())
        except ValueError:
            return b""
    if filter_name in ("ASCII85Decode", "A85"):
        body = data.strip()
        if body.startswith(b"<~"):
            body = body[2:]
        if not body.endswith(b"~>"):
            body += b"~>"
        try:
            return base64.a85decode(body, adobe=True)
        except ValueError:
            return b""
    return b""


class Stream(object):
    """带解码缓存的流对象。"""

    __slots__ = ("dict", "raw", "_data", "filters")

    def __init__(self, d, raw):
        self.dict = d
        self.raw = raw
        self._data = None
        self.filters = d.get("Filter")

    def data(self):
        if self._data is None:
            filters = self.filters
            if filters is None:
                self._data = self.raw
            else:
                if not isinstance(filters, list):
                    filters = [filters]
                out = self.raw
                for f in filters:
                    out = _decode_bytes(out, str(f))
                    if not out:
                        break
                self._data = out
        return self._data


# --------------------------------------------------------------------------
# ToUnicode CMap
# --------------------------------------------------------------------------
def _utf16be(hex_str):
    try:
        raw = bytes.fromhex(hex_str)
    except ValueError:
        return ""
    if len(raw) % 2:
        raw = b"\x00" + raw
    return raw.decode("utf-16-be", "replace")


class CMap(object):
    """只关心 bfchar / bfrange / codespacerange 的极简 CMap。"""

    def __init__(self, data):
        self.map = {}
        self.ranges = []          # (字节长度, 下界, 上界)
        self.sizes = [1, 2]
        try:
            self._parse(data.decode("latin-1"))
        except Exception:          # CMap 坏掉就当没有
            pass

    def _parse(self, t):
        for blk in re.finditer(r"begincodespacerange(.*?)endcodespacerange", t, re.S):
            for lo, hi in re.findall(r"<([0-9A-Fa-f\s]+)>\s*<([0-9A-Fa-f\s]+)>", blk.group(1)):
                lo = re.sub(r"\s", "", lo)
                hi = re.sub(r"\s", "", hi)
                n = max(1, len(lo) // 2)
                self.ranges.append((n, int(lo, 16), int(hi, 16)))
        if self.ranges:
            self.sizes = sorted({r[0] for r in self.ranges}, reverse=True)
        for blk in re.finditer(r"beginbfchar(.*?)endbfchar", t, re.S):
            for src, dst in re.findall(r"<([0-9A-Fa-f\s]+)>\s*<([0-9A-Fa-f\s]+)>", blk.group(1)):
                src = re.sub(r"\s", "", src)
                dst = re.sub(r"\s", "", dst)
                self.map[(len(src) // 2, int(src, 16))] = _utf16be(dst)
        for blk in re.finditer(r"beginbfrange(.*?)endbfrange", t, re.S):
            body = blk.group(1)
            pat = r"<([0-9A-Fa-f\s]+)>\s*<([0-9A-Fa-f\s]+)>\s*(<[0-9A-Fa-f\s]+>|\[[^\]]*\])"
            for lo, hi, dst in re.findall(pat, body, re.S):
                lo = re.sub(r"\s", "", lo)
                hi = re.sub(r"\s", "", hi)
                n = len(lo) // 2
                a, z = int(lo, 16), int(hi, 16)
                if z - a > 65535:
                    continue
                if dst.startswith("["):
                    for k, item in enumerate(re.findall(r"<([0-9A-Fa-f\s]+)>", dst)):
                        self.map[(n, a + k)] = _utf16be(re.sub(r"\s", "", item))
                else:
                    base = int(re.sub(r"[<>\s]", "", dst), 16)
                    for k in range(z - a + 1):
                        code = base + k
                        if code <= 0x10FFFF:
                            self.map[(n, a + k)] = chr(code)

    def code_len(self, data, i):
        for n in self.sizes:
            chunk = data[i:i + n]
            if len(chunk) < n:
                continue
            code = int.from_bytes(chunk, "big")
            for rn, lo, hi in self.ranges:
                if rn == n and lo <= code <= hi:
                    return n
        return self.sizes[0] if self.sizes else 1

    def decode(self, data):
        out = []
        miss = 0
        i = 0
        n = len(data)
        while i < n:
            ln = self.code_len(data, i) or 1
            code = int.from_bytes(data[i:i + ln], "big")
            ch = self.map.get((ln, code))
            if ch is None:
                miss += 1
            else:
                out.append(ch)
            i += ln
        return "".join(out), miss


class Font(object):
    """字体对象：负责把字符串字节解成文字。"""

    def __init__(self, doc, d):
        self.subtype = str(d.get("Subtype", "")) if isinstance(d, dict) else ""
        self.type0 = self.subtype == "Type0"
        self.cmap = None
        tu = doc.resolve(d.get("ToUnicode")) if isinstance(d, dict) else None
        if isinstance(tu, Stream):
            self.cmap = CMap(tu.data())

    def decode(self, data):
        if self.cmap is not None:
            return self.cmap.decode(data)
        if self.type0:
            return "", max(1, len(data) // 2)
        return data.decode("cp1252", "replace"), 0


# --------------------------------------------------------------------------
# 文档
# --------------------------------------------------------------------------
OBJ_RE = re.compile(rb"(?<![0-9])(\d{1,10})\s+(\d{1,5})\s+obj\b")


class Document(object):
    """极简 PDF 文档：对象表 + 页树 + 流解码。"""

    def __init__(self, data):
        if not data[:1024].lstrip().startswith(b"%PDF"):
            if b"%PDF" not in data[:2048]:
                raise PDFError("不是 PDF 文件（缺少 %PDF 头）")
        self.data = data
        self.objects = {}
        self.trailer = {}
        self.encrypted = False
        self._parse()

    # ---------------------------------------------------------------- 解析
    def _parse(self):
        s = self.data
        for m in OBJ_RE.finditer(s):
            num = int(m.group(1))
            start = m.end()
            end = s.find(b"endobj", start)
            if end < 0:
                end = len(s)
            seg = s[start:end]
            split = self._split_stream(seg)
            try:
                if split is None:
                    val, _ = parse_value(seg, 0)
                    self.objects[num] = val
                else:
                    dpart, spos = split
                    d, _ = parse_value(dpart, 0)
                    if not isinstance(d, dict):
                        d = {}
                    raw = seg[spos:]
                    k = raw.rfind(b"endstream")
                    if k >= 0:
                        raw = raw[:k]
                    raw = raw.rstrip(b"\r\n")
                    self.objects[num] = Stream(d, raw)
            except PDFError:
                continue
        self._load_objstm()
        self._load_trailer()

    @staticmethod
    def _split_stream(seg):
        i = seg.find(b"stream")
        while i >= 0:
            before = seg[i - 1:i] if i else b""
            if before.isalnum():
                i = seg.find(b"stream", i + 6)
                continue
            j = i + 6
            if seg[j:j + 2] == b"\r\n":
                j += 2
            elif seg[j:j + 1] in (b"\n", b"\r"):
                j += 1
            return seg[:i], j
        return None

    def _load_objstm(self):
        for num, obj in list(self.objects.items()):
            if not isinstance(obj, Stream):
                continue
            if str(obj.dict.get("Type", "")) != "ObjStm":
                continue
            try:
                count = int(self.resolve(obj.dict.get("N")) or 0)
                first = int(self.resolve(obj.dict.get("First")) or 0)
            except (TypeError, ValueError):
                continue
            data = obj.data()
            if not data:
                continue
            head = data[:first].split()
            try:
                pairs = [(int(head[i]), int(head[i + 1])) for i in range(0, min(len(head), 2 * count) - 1, 2)]
            except (ValueError, IndexError):
                continue
            for onum, off in pairs:
                if onum in self.objects:
                    continue
                try:
                    val, _ = parse_value(data, first + off)
                except PDFError:
                    continue
                self.objects[onum] = val

    def _load_trailer(self):
        idx = self.data.rfind(b"trailer")
        while idx >= 0:
            try:
                val, _ = parse_value(self.data, idx + 7)
                if isinstance(val, dict):
                    self.trailer = val
                    break
            except PDFError:
                pass
            idx = self.data.rfind(b"trailer", 0, idx)
        if self.trailer.get("Encrypt") is not None:
            self.encrypted = True

    # ---------------------------------------------------------------- 访问
    def resolve(self, v, depth=0):
        while isinstance(v, Ref) and depth < 32:
            v = self.objects.get(v.num)
            depth += 1
        return v

    def catalog(self):
        root = self.resolve(self.trailer.get("Root"))
        if isinstance(root, dict):
            return root
        for obj in self.objects.values():
            if isinstance(obj, dict) and str(obj.get("Type", "")) == "Catalog":
                return obj
        return None

    def pages(self):
        out = []
        root = self.catalog()
        seen = set()

        def walk(node, inherited):
            node = self.resolve(node)
            if not isinstance(node, dict):
                return
            key = id(node)
            if key in seen:
                return
            seen.add(key)
            inh = dict(inherited)
            if "Resources" in node:
                inh["Resources"] = node["Resources"]
            typ = str(node.get("Type", ""))
            if typ == "Pages" or "Kids" in node:
                kids = self.resolve(node.get("Kids")) or []
                if isinstance(kids, list):
                    for kid in kids:
                        walk(kid, inh)
            elif typ == "Page":
                page = dict(node)
                if "Resources" not in page and "Resources" in inh:
                    page["Resources"] = inh["Resources"]
                out.append(page)

        if isinstance(root, dict):
            walk(root.get("Pages"), {})
        if not out:
            keys = sorted(k for k, v in self.objects.items()
                          if isinstance(v, dict) and str(v.get("Type", "")) == "Page")
            for k in keys:
                page = dict(self.objects[k])
                out.append(page)
        return out

    def page_content(self, page):
        ref = page.get("Contents")
        chunks = []
        obj = self.resolve(ref)
        if isinstance(obj, Stream):
            chunks.append(obj.data())
        elif isinstance(obj, list):
            for c in obj:
                c = self.resolve(c)
                if isinstance(c, Stream):
                    chunks.append(c.data())
        return b"\n".join(chunks)

    def page_fonts(self, page):
        res = self.resolve(page.get("Resources"))
        out = {}
        if not isinstance(res, dict):
            return out
        fonts = self.resolve(res.get("Font"))
        if not isinstance(fonts, dict):
            return out
        for name, ref in fonts.items():
            d = self.resolve(ref)
            if isinstance(d, dict):
                out[name] = Font(self, d)
        return out


# --------------------------------------------------------------------------
# 内容流解释
# --------------------------------------------------------------------------
def _num(v, default=0.0):
    if isinstance(v, bool):
        return default
    if isinstance(v, (int, float)):
        return float(v)
    return default


class _TextInterp(object):
    """把一页的内容流解释成按视觉行切分的文本。"""

    def __init__(self, fonts):
        self.fonts = fonts
        self.font = None
        self.size = 10.0
        self.leading = 12.0
        self.y = 0.0
        self.last_y = None
        self.lines = []
        self.cur = []
        self.miss = 0
        self.codes = 0

    def flush(self):
        text = "".join(self.cur).strip()
        if text:
            self.lines.append(text)
        self.cur = []

    def move(self, dy, absolute=None):
        if absolute is not None:
            new_y = absolute
        else:
            new_y = self.y + dy
        self.y = new_y
        if self.last_y is None:
            self.last_y = new_y
            return
        if abs(new_y - self.last_y) > max(1.2, self.size * 0.45):
            self.flush()
            self.last_y = new_y

    def show(self, s):
        if s is None:
            return
        if isinstance(s, str):
            s = s.encode("latin-1", "replace")
        if not isinstance(s, (bytes, bytearray)):
            return
        s = bytes(s)
        if not s:
            return
        self.codes += max(1, len(s))
        if self.font is None:
            txt, miss = s.decode("cp1252", "replace"), 0
        else:
            txt, miss = self.font.decode(s)
        self.miss += miss
        if txt:
            self.cur.append(txt)

    def run(self, data):
        i = 0
        n = len(data)
        stack = []
        while i < n:
            i = _skip_ws(data, i)
            if i >= n:
                break
            if data[i:i + 2] == b"BI":
                j = data.find(b"EI", i)
                i = n if j < 0 else j + 2
                stack = []
                continue
            try:
                v, i = parse_value(data, i)
            except PDFError:
                i += 1
                stack = []
                continue
            if not isinstance(v, Op):
                stack.append(v)
                continue
            self._op(bytes(v), stack)
            stack = []
        self.flush()
        return self.lines

    def _op(self, op, stack):
        try:
            if op == b"BT":
                self.flush()
                self.y = 0.0
                self.last_y = None
            elif op == b"ET":
                self.flush()
            elif op == b"Tf":
                if len(stack) >= 2:
                    name = str(stack[-2])
                    self.font = self.fonts.get(name)
                    self.size = _num(stack[-1], 10.0) or 10.0
            elif op == b"TL":
                if stack:
                    self.leading = _num(stack[-1], 12.0) or 12.0
            elif op in (b"Td", b"TD"):
                if len(stack) >= 2:
                    ty = _num(stack[-1])
                    if op == b"TD" and ty:
                        self.leading = -ty
                    self.move(ty)
            elif op == b"Tm":
                if len(stack) >= 6:
                    self.move(0, absolute=_num(stack[-1]))
            elif op == b"T*":
                self.move(-(self.leading or 12.0))
            elif op == b"Tj":
                self.show(stack[-1] if stack else None)
            elif op == b"'":
                self.move(-(self.leading or 12.0))
                self.show(stack[-1] if stack else None)
            elif op == b'"':
                self.move(-(self.leading or 12.0))
                self.show(stack[-1] if stack else None)
            elif op == b"TJ":
                arr = stack[-1] if stack else None
                if isinstance(arr, list):
                    for item in arr:
                        if isinstance(item, bool):
                            continue
                        if isinstance(item, (int, float)):
                            if item <= -120 and self.cur and not self.cur[-1].endswith(" "):
                                self.cur.append(" ")
                        else:
                            self.show(item)
        except (IndexError, TypeError, ValueError):
            pass


def page_text(page, doc):
    """返回 (文本, 统计)，统计含 codes / miss。"""
    interp = _TextInterp(doc.page_fonts(page))
    lines = interp.run(doc.page_content(page))
    return "\n".join(lines), {"codes": interp.codes, "miss": interp.miss}


# --------------------------------------------------------------------------
# 质量判定
# --------------------------------------------------------------------------
_GOOD_EXTRA = set(" \t\n\r.,;:!?'\"()[]{}<>-–—/\\&%$#@*+=_|~^`…“”‘’《》〈〉「」【】、。，；：？！·")


def _is_good_char(ch):
    o = ord(ch)
    if 0x20 <= o <= 0x7E:
        return True
    if ch in _GOOD_EXTRA:
        return True
    if 0x4E00 <= o <= 0x9FFF:            # CJK 统一表意
        return True
    if 0x3400 <= o <= 0x4DBF:
        return True
    if 0x3040 <= o <= 0x30FF:            # 假名
        return True
    if 0xAC00 <= o <= 0xD7AF:            # 韩文
        return True
    if 0x0400 <= o <= 0x04FF:            # 西里尔
        return True
    if 0x0370 <= o <= 0x03FF:            # 希腊
        return True
    if 0x00A0 <= o <= 0x024F:            # 拉丁扩展
        return True
    if 0x2000 <= o <= 0x206F:            # 通用标点
        return True
    if 0x2E80 <= o <= 0x2FFF:
        return True
    if 0xFF00 <= o <= 0xFFEF:            # 全角
        return True
    return False


def text_quality(text, codes=0, miss=0):
    """返回 (score 0~1, 原因列表)。score 越高越像正常文字层。"""
    t = (text or "").strip()
    reasons = []
    if not t:
        return 0.0, ["文本层为空"]
    bad = sum(1 for ch in t if not _is_good_char(ch))
    bad_ratio = bad / len(t)
    miss_ratio = (miss / codes) if codes else 0.0
    score = 1.0
    if len(t) < 24:
        score -= 0.45
        reasons.append("有效字符太少（%d 个）" % len(t))
    if bad_ratio > 0.10:
        score -= min(0.5, bad_ratio)
        reasons.append("异常字符占 %.0f%%" % (bad_ratio * 100))
    if miss_ratio > 0.30:
        score -= min(0.5, miss_ratio * 0.6)
        reasons.append("%.0f%% 字形无法映射到 Unicode" % (miss_ratio * 100))
    return max(0.0, min(1.0, score)), reasons


def needs_ocr(text, codes=0, miss=0, threshold=0.55):
    """是否判定为扫描件 / 乱码页。"""
    score, reasons = text_quality(text, codes, miss)
    return score < threshold, reasons


# --------------------------------------------------------------------------
# 页内图片（扫描件通常是整页一张图，直接抽出来喂 OCR）
# --------------------------------------------------------------------------
def _png_chunk(tag, data):
    return (struct.pack(">I", len(data)) + tag + data
            + struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF))


def _raw_to_png(raw, width, height, channels):
    stride = width * channels
    if len(raw) < stride * height:
        raw = raw + b"\x00" * (stride * height - len(raw))
    rows = bytearray()
    for r in range(height):
        rows.append(0)
        rows += raw[r * stride:(r + 1) * stride]
    color_type = {1: 0, 3: 2, 4: 6}.get(channels)
    if color_type is None:
        return None
    ihdr = struct.pack(">IIBBBBB", width, height, 8, color_type, 0, 0, 0)
    return (b"\x89PNG\r\n\x1a\n" + _png_chunk(b"IHDR", ihdr)
            + _png_chunk(b"IDAT", zlib.compress(bytes(rows), 6))
            + _png_chunk(b"IEND", b""))


def _image_bytes(stream, doc):
    d = stream.dict
    filters = doc.resolve(d.get("Filter"))
    if filters is None:
        filters = []
    if not isinstance(filters, list):
        filters = [filters]
    names = [str(f) for f in filters]
    if "DCTDecode" in names:
        return ("jpg", stream.raw)
    if names and all(n in ("FlateDecode", "Fl") for n in names):
        parms = doc.resolve(d.get("DecodeParms"))
        if isinstance(parms, dict) and doc.resolve(parms.get("Predictor")):
            return None
        cs = doc.resolve(d.get("ColorSpace"))
        cs_name = str(cs) if not isinstance(cs, list) else "Array"
        channels = {"DeviceGray": 1, "DeviceRGB": 3, "DeviceCMYK": 4}.get(cs_name)
        if channels is None:
            return None
        bpc = doc.resolve(d.get("BitsPerComponent"))
        if bpc != 8:
            return None
        w = doc.resolve(d.get("Width"))
        h = doc.resolve(d.get("Height"))
        if not isinstance(w, int) or not isinstance(h, int) or w <= 0 or h <= 0:
            return None
        if w * h > 40_000_000:
            return None
        data = stream.data()
        if channels == 4:      # CMYK 不转，直接放弃
            return None
        png = _raw_to_png(data, w, h, channels)
        return ("png", png) if png else None
    return None


def page_images(doc, page, max_images=4, min_side=120):
    """返回 [(扩展名, 字节)]，按面积从大到小。"""
    out = []
    res = doc.resolve(page.get("Resources"))
    if not isinstance(res, dict):
        return out
    xobjects = doc.resolve(res.get("XObject"))
    if not isinstance(xobjects, dict):
        return out

    def collect(container, depth):
        if depth > 2:
            return
        for _, ref in container.items():
            st = doc.resolve(ref)
            if not isinstance(st, Stream):
                continue
            sub = str(st.dict.get("Subtype", ""))
            if sub == "Image":
                w = doc.resolve(st.dict.get("Width")) or 0
                h = doc.resolve(st.dict.get("Height")) or 0
                if not isinstance(w, int) or not isinstance(h, int):
                    continue
                if w < min_side or h < min_side:
                    continue
                item = _image_bytes(st, doc)
                if item:
                    out.append((w * h, item))
            elif sub == "Form":
                inner = doc.resolve(st.dict.get("Resources"))
                if isinstance(inner, dict):
                    xo = doc.resolve(inner.get("XObject"))
                    if isinstance(xo, dict):
                        collect(xo, depth + 1)

    collect(xobjects, 0)
    out.sort(key=lambda x: -x[0])
    return [item for _, item in out[:max_images]]


# --------------------------------------------------------------------------
# 可选渲染器（扫描件没有可抽的图片时用）
# --------------------------------------------------------------------------
def renderer_available():
    try:
        import pypdfium2  # noqa: F401
        return "pypdfium2"
    except Exception:
        pass
    try:
        import fitz  # noqa: F401
        return "pymupdf"
    except Exception:
        pass
    if os.name == "nt":
        from shutil import which
        if which("pdftoppm"):
            return "pdftoppm"
    else:
        from shutil import which
        if which("pdftoppm"):
            return "pdftoppm"
    return None


def render_page_png(path, index, out_png, dpi=200):
    """把第 index 页（0 基）渲染成 PNG，返回路径；渲染器不存在返回 None。"""
    engine = renderer_available()
    if engine == "pypdfium2":
        import pypdfium2 as pdfium
        pdf = pdfium.PdfDocument(path)
        page = pdf[index]
        bitmap = page.render(scale=dpi / 72.0)
        bitmap.to_pil().save(out_png)
        return out_png
    if engine == "pymupdf":
        import fitz
        doc = fitz.open(path)
        pix = doc[index].get_pixmap(dpi=dpi)
        pix.save(out_png)
        doc.close()
        return out_png
    if engine == "pdftoppm":
        import subprocess
        import tempfile
        base = os.path.join(tempfile.mkdtemp(prefix="doctext_"), "p")
        subprocess.run(["pdftoppm", "-f", str(index + 1), "-l", str(index + 1),
                        "-r", str(dpi), "-png", path, base],
                       check=False, capture_output=True,
                       creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        for name in os.listdir(os.path.dirname(base)):
            if name.startswith("p") and name.endswith(".png"):
                os.replace(os.path.join(os.path.dirname(base), name), out_png)
                return out_png
        return None
    return None


# --------------------------------------------------------------------------
# 对外主入口
# --------------------------------------------------------------------------
def _pypdf_extract(path):
    from pypdf import PdfReader
    reader = PdfReader(path)
    texts = []
    for page in reader.pages:
        try:
            texts.append(page.extract_text() or "")
        except Exception:
            texts.append("")
    return texts


def _pdfminer_extract(path):
    from pdfminer.high_level import extract_text
    from pdfminer.pdfpage import PDFPage
    with open(path, "rb") as f:
        count = sum(1 for _ in PDFPage.get_pages(f))
    texts = []
    for i in range(count):
        texts.append(extract_text(path, page_numbers=[i]) or "")
    return texts


def extract_text_pages(path, engine="auto"):
    """只用文本层抽取，返回 (页文本列表, 引擎名)。"""
    if engine in ("auto", "pypdf"):
        try:
            texts = _pypdf_extract(path)
            if texts:
                return texts, "pypdf"
        except ImportError:
            if engine == "pypdf":
                raise PDFError("没有安装 pypdf")
        except Exception:
            if engine == "pypdf":
                raise
    if engine in ("auto", "pdfminer"):
        try:
            texts = _pdfminer_extract(path)
            if texts:
                return texts, "pdfminer"
        except ImportError:
            if engine == "pdfminer":
                raise PDFError("没有安装 pdfminer.six")
        except Exception:
            if engine == "pdfminer":
                raise
    if engine in ("auto", "builtin"):
        with open(path, "rb") as f:
            data = f.read()
        doc = Document(data)
        if doc.encrypted:
            raise PDFError("PDF 已加密，本工具不解密")
        pages = doc.pages()
        if not pages:
            raise PDFError("找不到页对象（PDF 结构异常）")
        texts, scores = [], []
        for page in pages:
            text, stats = page_text(page, doc)
            texts.append(text)
            scores.append(stats)
        return texts, "builtin"
    raise PDFError("未知引擎：%s" % engine)


def extract_pdf(path, engine="auto", ocr=False, ocr_lang=None):
    """抽取整份 PDF。

    ocr=False 只跑文本层；ocr=True 时对判定为扫描件的页调 ocr 模块。
    返回 {"path", "engine", "pages":[{index,text,source,chars,reason}], "page_count"}。
    """
    texts, used = extract_text_pages(path, engine)
    result = {"path": path, "engine": used, "page_count": len(texts), "pages": []}
    for i, text in enumerate(texts):
        info = {"index": i, "text": text, "source": "layer",
                "chars": len(text.strip()), "reason": []}
        verdict, reasons = needs_ocr(text)
        info["reason"] = reasons
        if verdict:
            info["source"] = "layer-empty"
        result["pages"].append(info)

    if ocr:
        from . import ocr as ocr_mod
        for info in result["pages"]:
            if info["source"] != "layer-empty":
                continue
            text, how, err = _ocr_pdf_page(path, info["index"], ocr_lang)
            if text:
                info["text"] = text
                info["chars"] = len(text.strip())
                info["source"] = "ocr:%s" % how
            else:
                info["source"] = "ocr-failed"
                info["reason"].append(err or "OCR 未产出文字")
    return result


def _ocr_pdf_page(path, index, lang=None):
    """单页 OCR：优先抽页内图片，其次渲染整页。"""
    from . import ocr as ocr_mod
    import tempfile

    tmpdir = tempfile.mkdtemp(prefix="doctext_pg_")
    try:
        try:
            with open(path, "rb") as f:
                doc = Document(f.read())
            pages = doc.pages()
            if index < len(pages):
                images = page_images(doc, pages[index])
                for k, (ext, blob) in enumerate(images):
                    img = os.path.join(tmpdir, "img%d.%s" % (k, ext))
                    with open(img, "wb") as f:
                        f.write(blob)
                    lines, how = ocr_mod.ocr_file(img, lang=lang)
                    text = "\n".join(lines).strip()
                    if len(text) >= 8:
                        return text, "image", None
        except Exception:
            pass
        png = os.path.join(tmpdir, "page.png")
        if render_page_png(path, index, png) is None:
            return "", None, "没有可用的 PDF 渲染器（可 pip install pypdfium2）"
        lines, how = ocr_mod.ocr_file(png, lang=lang)
        text = "\n".join(lines).strip()
        if not text:
            return "", None, "OCR 未识别出文字"
        return text, how, None
    finally:
        try:
            for name in os.listdir(tmpdir):
                os.remove(os.path.join(tmpdir, name))
            os.rmdir(tmpdir)
        except OSError:
            pass
