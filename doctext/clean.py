# -*- coding: utf-8 -*-
"""文本后处理：硬换行合并、连字符断词还原、重复页眉页脚、全半角规整。

规则都是「有据可依」的保守规则，宁可少合并不乱合并：
  * `exam-\\nple` -> `example`（下一行以小写字母开头才去连字符）
  * 上一行以 , ; ， 、 或长度 >= 45 结尾/起始、下一行小写或 CJK 开头 -> 合行
  * 同一行在 >= 一半页面上重复出现 -> 判为页眉/页脚剔除
  * 纯页码行、`Page 3 of 10`、`第 3 页` 一律剔除
"""

import re
import unicodedata

__all__ = ["clean_text", "clean_pages", "normalize_chars", "find_repeated_lines",
           "DEFAULT_OPTIONS"]

DEFAULT_OPTIONS = {
    "dehyphenate": True,
    "join_lines": True,
    "drop_page_numbers": True,
    "drop_headers": True,
    "fullwidth": True,
    "cjk_space": True,
    "keep_blank_lines": 1,
}

_LIGATURES = {
    "\ufb00": "ff", "\ufb01": "fi", "\ufb02": "fl", "\ufb03": "ffi",
    "\ufb04": "ffl", "\ufb05": "st", "\ufb06": "st",
}

_INVISIBLE = dict.fromkeys(map(ord, "\u200b\u200c\u200d\u2060\ufeff\u00ad"), None)

PAGE_ONLY = re.compile(
    r"^\s*(?:[-–—\[(（]?\s*\d{1,4}\s*[-–—\])）]?"
    r"|第\s*\d+\s*页(?:\s*[，,/共]\s*\d+\s*页)?"
    r"|page\s+\d+(?:\s*(?:of|/)\s*\d+)?"
    r"|\d+\s*/\s*\d+)\s*$",
    re.I,
)

_SENT_END = tuple("。！？；：.!?;:…”’\"')）】》")
_SOFT_END = (",", ";", "，", "、", "；")


def _is_cjk(ch):
    o = ord(ch)
    return (0x4E00 <= o <= 0x9FFF or 0x3400 <= o <= 0x4DBF
            or 0x3040 <= o <= 0x30FF or 0xAC00 <= o <= 0xD7AF
            or 0xF900 <= o <= 0xFAFF)


def normalize_chars(text, fullwidth=True):
    """隐形字符、控制符、连字、全角 ASCII -> 半角。返回 (文本, 替换计数)。"""
    changed = 0
    out = []
    for ch in text:
        o = ord(ch)
        if ch in _INVISIBLE:
            changed += 1
            continue
        if ch == "\u00a0":
            out.append(" ")
            changed += 1
            continue
        if ch in _LIGATURES:
            out.append(_LIGATURES[ch])
            changed += 1
            continue
        if fullwidth:
            if o == 0x3000:
                out.append(" ")
                changed += 1
                continue
            # 只收字母数字：中文标点（，。！？：）保持原样，避免把中文正文弄成英文标点
            if 0xFF10 <= o <= 0xFF19 or 0xFF21 <= o <= 0xFF3A or 0xFF41 <= o <= 0xFF5A:
                out.append(chr(o - 0xFEE0))
                changed += 1
                continue
        if o < 0x20 and ch not in "\n\t":
            changed += 1
            continue
        if 0x7F <= o <= 0x9F:
            changed += 1
            continue
        out.append(ch)
    return "".join(out), changed


def find_repeated_lines(pages, ratio=0.5, max_len=80):
    """跨页重复出现、且短的行，视为页眉页脚。返回集合（去数字后的键）。"""
    if not pages or len(pages) < 2:
        return set()
    need = max(2, int(round(len(pages) * ratio)))
    counter = {}
    for page in pages:
        seen = set()
        for line in page.splitlines():
            key = _header_key(line)
            if key is None or key in seen:
                continue
            seen.add(key)
            counter[key] = counter.get(key, 0) + 1
    return {k for k, c in counter.items() if c >= need and len(k) <= max_len}


def _header_key(line):
    t = line.strip()
    if not t or len(t) > 80:
        return None
    key = re.sub(r"\d+", "#", t)
    key = re.sub(r"\s+", " ", key).strip()
    if len(key) < 3:
        return None
    return key


def _dehyphenate(prev, nxt):
    """上一行以连字符结尾时尝试接词。返回合并结果或 None。"""
    if not prev.endswith("-"):
        return None
    stem = prev[:-1]
    if not stem:
        return None
    first = nxt[:1]
    if first.islower():
        return stem + nxt
    if first.isupper():
        return prev + nxt          # 保留连字符：self-\nContained
    return None


def _join_blocks(lines, opts):
    """块内合行。返回 (行列表, 统计)。"""
    stats = {"dehyphenated": 0, "joined": 0}
    out = []
    for raw in lines:
        ln = raw.strip()
        if not ln:
            continue
        if not out:
            out.append(ln)
            continue
        prev = out[-1]
        if opts["dehyphenate"]:
            merged = _dehyphenate(prev, ln)
            if merged is not None:
                out[-1] = merged
                stats["dehyphenated"] += 1
                continue
        if opts["join_lines"] and _should_join(prev, ln):
            joiner = "" if (_is_cjk(prev[-1:]) and _is_cjk(ln[:1])) else " "
            out[-1] = prev + joiner + ln
            stats["joined"] += 1
            continue
        out.append(ln)
    return out, stats


def _should_join(prev, nxt):
    if len(prev) < 2 or len(nxt) < 2:
        return False
    if prev.endswith(_SENT_END):
        return False
    if prev.rstrip().endswith(_SOFT_END):
        return True
    first = nxt[:1]
    if first.islower() and prev[-1:].isalnum():
        return True
    if _is_cjk(first) and _is_cjk(prev[-1:]):
        return True
    if len(prev) >= 45:
        return True
    return False


def clean_text(text, **kwargs):
    """清洗一段文本，返回字符串。"""
    opts = dict(DEFAULT_OPTIONS)
    opts.update({k: v for k, v in kwargs.items() if k in DEFAULT_OPTIONS})
    result, _ = _clean(text, opts)
    return result


def _clean(text, opts, drop_set=None):
    stats = {"normalized": 0, "dehyphenated": 0, "joined": 0,
             "dropped_pages": 0, "dropped_headers": 0, "blank_removed": 0}
    if not text:
        return "", stats
    t = text.replace("\r\n", "\n").replace("\r", "\n")
    t, n = normalize_chars(t, opts["fullwidth"])
    stats["normalized"] = n

    blocks = re.split(r"\n[ \t]*\n", t)
    out_blocks = []
    for block in blocks:
        lines = block.split("\n")
        kept = []
        for raw in lines:
            ln = raw.strip()
            if not ln:
                continue
            if opts["drop_page_numbers"] and PAGE_ONLY.match(ln):
                stats["dropped_pages"] += 1
                continue
            if drop_set and opts["drop_headers"]:
                key = _header_key(ln)
                if key and key in drop_set:
                    stats["dropped_headers"] += 1
                    continue
            kept.append(ln)
        if not kept:
            continue
        joined, st = _join_blocks(kept, opts)
        stats["joined"] += st["joined"]
        stats["dehyphenated"] += st["dehyphenated"]
        if joined:
            out_blocks.append("\n".join(joined))

    text = "\n\n".join(out_blocks)
    if opts.get("cjk_space", True):
        # OCR 常在汉字之间塞空格（"中 文 识 别"），汉字/假名之间的空格一律去掉
        text, n = re.subn(r"(?<=[\u3400-\u9fff\u3040-\u30ff])[ \t]+"
                          r"(?=[\u3400-\u9fff\u3040-\u30ff])", "", text)
        # 汉字与中文标点之间同样不留空格
        text, n2 = re.subn(r"(?<=[\u3001-\u303f\uff01-\uff60])[ \t]+|[ \t]+"
                           r"(?=[\u3001-\u303f\uff01-\uff60])", "", text)
        stats["cjk_spaces"] = n + n2
    if opts["keep_blank_lines"] == 0:
        text = text.replace("\n", " ")
    text = re.sub(r"[ \t]+\n", "\n", text)
    text = re.sub(r"[ \t]{2,}", " ", text)
    text = re.sub(r"\n{3,}", "\n\n", text)
    return text.strip() + "\n", stats


def clean_pages(pages, **kwargs):
    """按页清洗并剔除跨页重复的页眉页脚。返回 (文本, 统计)。"""
    opts = dict(DEFAULT_OPTIONS)
    opts.update({k: v for k, v in kwargs.items() if k in DEFAULT_OPTIONS})
    # 只有一段文本时，用空行切出的「块」充当伪页，否则页眉检测没有依据
    scope = pages
    if opts["drop_headers"] and len(pages) == 1:
        scope = [b for b in re.split(r"\n[ \t]*\n", pages[0]) if b.strip()]
    drop = find_repeated_lines(scope) if opts["drop_headers"] else set()
    total = {"normalized": 0, "dehyphenated": 0, "joined": 0,
             "dropped_pages": 0, "dropped_headers": 0, "blank_removed": 0}
    parts = []
    for page in pages:
        text, st = _clean(page, opts, drop)
        for k in total:
            total[k] += st.get(k, 0)
        if text.strip():
            parts.append(text.strip())
    return "\n\n".join(parts).strip() + "\n", total
