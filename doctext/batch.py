# -*- coding: utf-8 -*-
"""批量调度：目录里的 PDF / 图片逐个走 extract -> (必要时) ocr -> clean，输出到 out/。

结果表列：文件名 / 页数 / 是否 OCR / 字符数 / 耗时。
"""

import os
import time
import unicodedata

from . import clean as clean_mod
from . import ocr as ocr_mod
from . import pdf as pdf_mod

__all__ = ["iter_files", "run_batch", "format_table", "process_file"]

PDF_EXTS = {".pdf"}
IMAGE_EXTS = ocr_mod.IMAGE_EXTS


def iter_files(directory, recursive=False):
    """返回 [(路径, 'pdf'|'image')]，跳过隐藏文件与 out 目录。"""
    items = []
    if not os.path.isdir(directory):
        raise RuntimeError("目录不存在：%s" % directory)
    if recursive:
        walker = os.walk(directory)
    else:
        walker = [(directory, [], os.listdir(directory))]
    for root, dirs, files in walker:
        dirs[:] = sorted(d for d in dirs if not d.startswith(".") and d not in ("out", "__pycache__"))
        for name in sorted(files):
            if name.startswith("."):
                continue
            ext = os.path.splitext(name)[1].lower()
            if ext in PDF_EXTS:
                items.append((os.path.join(root, name), "pdf"))
            elif ext in IMAGE_EXTS:
                items.append((os.path.join(root, name), "image"))
    return items


def process_file(path, lang=None, engine="auto", do_clean=True, ocr_enabled=True):
    """处理单个文件，返回结果字典（不含异常抛出）。"""
    t0 = time.time()
    row = {"path": path, "name": os.path.basename(path), "kind": "",
           "pages": 0, "ocr_pages": 0, "chars": 0, "seconds": 0.0,
           "text": "", "error": "", "engine": ""}
    try:
        ext = os.path.splitext(path)[1].lower()
        if ext == ".pdf":
            row["kind"] = "pdf"
            data = pdf_mod.extract_pdf(path, engine="auto" if engine == "auto" else engine,
                                       ocr=ocr_enabled, ocr_lang=lang)
            row["engine"] = data["engine"]
            row["pages"] = data["page_count"]
            row["ocr_pages"] = sum(1 for p in data["pages"] if p["source"].startswith("ocr"))
            pages = [p["text"] for p in data["pages"]]
            if not any(p.strip() for p in pages) and ocr_enabled:
                row["error"] = "无文本层且 OCR 无产出（可安装 pypdfium2 走整页渲染）"
        else:
            row["kind"] = "image"
            row["pages"] = 1
            row["engine"] = "ocr"
            lines, how = ocr_mod.ocr_file(path, lang=lang, engine=engine)
            row["ocr_pages"] = 1
            row["engine"] = how
            pages = ["\n".join(lines)]

        if do_clean:
            text, stats = clean_mod.clean_pages(pages)
            row["clean_stats"] = stats
        else:
            text = "\n\n".join(p.strip() for p in pages if p.strip()) + "\n"
        row["text"] = text
        row["chars"] = len(text.strip())
    except Exception as e:
        row["error"] = str(e) or e.__class__.__name__
        row["text"] = ""
    row["seconds"] = time.time() - t0
    return row


def _width(s):
    w = 0
    for ch in s:
        w += 2 if unicodedata.east_asian_width(ch) in ("W", "F") else 1
    return w


def _pad(s, width, align="left"):
    gap = max(0, width - _width(s))
    return s + " " * gap if align == "left" else " " * gap + s


def format_table(rows):
    """对齐输出（中日韩字符按 2 列宽）。"""
    header = ["文件名", "页数", "是否OCR", "字符数", "耗时"]
    data = []
    for r in rows:
        ocr_flag = "是" if r["ocr_pages"] else "否"
        if r["error"]:
            ocr_flag = "失败"
        data.append([r["name"], str(r["pages"]), ocr_flag,
                     "{:,}".format(r["chars"]), "%.2fs" % r["seconds"]])
    widths = [_width(h) for h in header]
    for line in data:
        for i, cell in enumerate(line):
            widths[i] = max(widths[i], _width(cell))
    out = ["  ".join(_pad(header[i], widths[i], "left" if i == 0 else "right")
                     for i in range(len(header)))]
    out.append("  ".join("-" * w for w in widths))
    for line in data:
        out.append("  ".join(_pad(line[i], widths[i], "right" if i >= 1 else "left")
                             for i in range(len(header))))
    return "\n".join(out)


def run_batch(directory, outdir=None, recursive=False, lang=None, engine="auto",
              do_clean=True, ocr_enabled=True, on_progress=None):
    """跑整个目录，返回 (rows, outdir)。"""
    files = iter_files(directory, recursive)
    outdir = outdir or os.path.join(directory, "out")
    os.makedirs(outdir, exist_ok=True)
    rows = []
    for i, (path, _kind) in enumerate(files, 1):
        if on_progress:
            on_progress(i, len(files), os.path.basename(path))
        row = process_file(path, lang=lang, engine=engine,
                           do_clean=do_clean, ocr_enabled=ocr_enabled)
        stem = os.path.splitext(os.path.basename(path))[0]
        target = os.path.join(outdir, stem + ".txt")
        n = 1
        while os.path.exists(target) and any(r["out"] == target for r in rows):
            n += 1
            target = os.path.join(outdir, "%s_%d.txt" % (stem, n))
        row["out"] = target
        if row["text"]:
            with open(target, "w", encoding="utf-8", newline="\n") as f:
                f.write(row["text"])
        rows.append(row)
    return rows, outdir
