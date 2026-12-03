# -*- coding: utf-8 -*-
"""命令行入口：extract / ocr / clean / batch。

python -m doctext extract a.pdf
python -m doctext ocr scan.png --lang zh-Hans
python -m doctext clean draft.txt -o draft.clean.txt
python -m doctext batch ./docs
"""

import argparse
import json
import os
import sys

from . import __version__
from . import batch as batch_mod
from . import clean as clean_mod
from . import ocr as ocr_mod
from . import pdf as pdf_mod


def _utf8_stdout():
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass


def _read_text(path):
    with open(path, "rb") as f:
        raw = f.read()
    for enc in ("utf-8-sig", "utf-8", "gb18030"):
        try:
            return raw.decode(enc)
        except UnicodeDecodeError:
            continue
    return raw.decode("utf-8", "replace")


def _write_text(path, text):
    d = os.path.dirname(os.path.abspath(path))
    if d:
        os.makedirs(d, exist_ok=True)
    with open(path, "w", encoding="utf-8", newline="\n") as f:
        f.write(text)


def _emit(text, out, as_json, payload=None):
    if out:
        _write_text(out, text)
        if not as_json:
            print("已写入 %s（%d 字符）" % (out, len(text.strip())))
        return
    if as_json:
        return
    print(text)


# ------------------------------------------------------------------ extract
def cmd_extract(args):
    if args.engine not in ("auto", "builtin", "pypdf", "pdfminer"):
        print("未知引擎：%s" % args.engine, file=sys.stderr)
        return 2
    results = []
    code = 0
    for path in args.paths:
        if not os.path.exists(path):
            print("文件不存在：%s" % path, file=sys.stderr)
            code = 2
            continue
        try:
            data = pdf_mod.extract_pdf(path, engine=args.engine, ocr=args.ocr,
                                       ocr_lang=args.lang)
        except Exception as e:
            print("解析失败：%s -> %s" % (path, e), file=sys.stderr)
            code = 1
            continue
        pages = data["pages"]
        texts = [p["text"] for p in pages]
        ocr_pages = [p["index"] + 1 for p in pages if p["source"].startswith("ocr")]
        if args.no_clean:
            merged = "\n\n".join(t.strip() for t in texts if t.strip())
            stats = {}
        else:
            merged, stats = clean_mod.clean_pages(texts)

        record = {
            "path": path, "engine": data["engine"], "page_count": data["page_count"],
            "ocr_pages": ocr_pages, "chars": len(merged.strip()),
            "pages": [{"index": p["index"] + 1, "source": p["source"],
                       "chars": p["chars"], "reason": p["reason"]} for p in pages],
            "clean": stats,
        }
        results.append(record)

        if not args.json:
            print("[%s] 引擎=%s 页数=%d 字符数=%d"
                  % (os.path.basename(path), data["engine"], data["page_count"],
                     len(merged.strip())))
            for p in pages:
                flag = p["source"]
                if p["source"] == "layer-empty":
                    flag = "文本层为空/乱码 -> 建议 ocr"
                print("  第 %d 页  %-28s %5d 字符  %s"
                      % (p["index"] + 1, flag, p["chars"],
                         "；".join(p["reason"]) if p["reason"] else ""))
            if stats.get("dropped_headers"):
                print("  剔除重复页眉页脚 %d 行" % stats["dropped_headers"])

        out = args.out
        if out and len(args.paths) > 1:
            stem = os.path.splitext(os.path.basename(path))[0] + ".txt"
            out = os.path.join(out, stem) if os.path.isdir(out) or not os.path.splitext(out)[1] else out
        _emit(merged, out, args.json)

        if pages and all(p["chars"] < 24 for p in pages) and not args.ocr and not args.json:
            print("\n提示：整份文件都没抽到像样的文字，多半是扫描件 —— 追加 --ocr 或走 `ocr` 子命令。",
                  file=sys.stderr)

    if args.json:
        print(json.dumps(results, ensure_ascii=False, indent=2))
    return code


# ---------------------------------------------------------------------- ocr
def cmd_ocr(args):
    engines = ocr_mod.available_engines()
    if not engines and not args.json:
        print(ocr_mod.guidance(), file=sys.stderr)
    results = []
    code = 0
    for path in args.paths:
        if not os.path.exists(path):
            print("文件不存在：%s" % path, file=sys.stderr)
            code = 2
            continue
        try:
            lines, how = ocr_mod.ocr_file(path, lang=args.lang, engine=args.engine)
        except Exception as e:
            print("OCR 失败：%s -> %s" % (path, e), file=sys.stderr)
            code = 1
            continue
        text = "\n".join(lines).strip()
        if not args.no_clean:
            text = clean_mod.clean_text(text)
        text = text.rstrip("\n") + "\n"
        results.append({"path": path, "engine": how, "lines": len(lines),
                        "chars": len(text.strip()), "text": text})
        if not args.json:
            print("[%s] 引擎=%s 行数=%d 字符数=%d"
                  % (os.path.basename(path), how, len(lines), len(text.strip())))
        out = args.out
        if out and len(args.paths) > 1:
            out = os.path.join(out, os.path.splitext(os.path.basename(path))[0] + ".txt")
        _emit(text, out, args.json)
    if args.json:
        print(json.dumps(results, ensure_ascii=False, indent=2))
    return code


# -------------------------------------------------------------------- clean
def cmd_clean(args):
    payload = []
    for path in args.paths:
        if path == "-":
            text = sys.stdin.read()
            name = "<stdin>"
        else:
            if not os.path.exists(path):
                print("文件不存在：%s" % path, file=sys.stderr)
                return 2
            text = _read_text(path)
            name = path
        cleaned, stats = clean_mod.clean_pages(
            [text], dehyphenate=not args.no_dehyphenate,
            join_lines=not args.no_join, drop_page_numbers=not args.no_page_numbers,
            drop_headers=not args.no_headers, fullwidth=not args.no_fullwidth)
        if not args.json:
            print("[%s] %d -> %d 字符，合行 %d 处，连字符接词 %d 处，剔除页码 %d 行，剔除重复页眉页脚 %d 行"
                  % (os.path.basename(name), len(text), len(cleaned),
                     stats.get("joined", 0), stats.get("dehyphenated", 0),
                     stats.get("dropped_pages", 0), stats.get("dropped_headers", 0)))
        out = args.out
        if out and len(args.paths) > 1:
            out = os.path.join(out, os.path.splitext(os.path.basename(name))[0] + ".txt")
        _emit(cleaned, out, args.json)
        payload.append({"path": name, "chars_in": len(text), "chars_out": len(cleaned),
                        "stats": stats})
    if args.json:
        print(json.dumps(payload, ensure_ascii=False, indent=2))
    return 0


# -------------------------------------------------------------------- batch
def cmd_batch(args):
    if not os.path.isdir(args.directory):
        print("目录不存在：%s" % args.directory, file=sys.stderr)
        return 2
    files = batch_mod.iter_files(args.directory, args.recursive)
    if not files:
        print("目录里没有 PDF / 图片：%s" % args.directory, file=sys.stderr)
        return 1
    if args.json:
        rows, outdir = batch_mod.run_batch(
            args.directory, args.out, args.recursive, args.lang, args.engine,
            do_clean=not args.no_clean, ocr_enabled=not args.no_ocr)
        print(json.dumps({"outdir": outdir, "files": [
            {k: r[k] for k in ("path", "name", "pages", "ocr_pages", "chars",
                               "seconds", "error", "out")} for r in rows]},
            ensure_ascii=False, indent=2))
    else:
        def progress(i, total, name):
            print("(%d/%d) %s" % (i, total, name), file=sys.stderr)
        rows, outdir = batch_mod.run_batch(
            args.directory, args.out, args.recursive, args.lang, args.engine,
            do_clean=not args.no_clean, ocr_enabled=not args.no_ocr,
            on_progress=None if args.quiet else progress)
        print()
        print(batch_mod.format_table(rows))
        total_ocr = sum(1 for r in rows if r["ocr_pages"])
        print("\n共 %d 个文件，其中 %d 个走了 OCR，总字符 %d，耗时 %.2fs，输出目录 %s"
              % (len(rows), total_ocr, sum(r["chars"] for r in rows),
                 sum(r["seconds"] for r in rows), outdir))
        failed = [r for r in rows if r["error"]]
        for r in failed:
            print("  失败：%s -> %s" % (r["name"], r["error"]), file=sys.stderr)
    return 0 if all(not r["error"] for r in rows) else 1


# --------------------------------------------------------------------- main
def build_parser():
    p = argparse.ArgumentParser(
        prog="doctext",
        description="doc-text-kit：PDF 文本层抽取 / 图片 OCR / 文本清洗 / 批量处理",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="示例：\n"
               "  python -m doctext extract 论文.pdf\n"
               "  python -m doctext extract 扫描件.pdf --ocr\n"
               "  python -m doctext ocr 截图.png --lang zh-Hans\n"
               "  python -m doctext clean draft.txt -o draft.clean.txt\n"
               "  python -m doctext batch ./docs -r\n")
    p.add_argument("-V", "--version", action="version", version="doc-text-kit " + __version__)
    sub = p.add_subparsers(dest="cmd", metavar="{extract,ocr,clean,batch}")

    e = sub.add_parser(
        "extract", help="从 PDF 抽文本层",
        description="从 PDF 抽文本层：优先 pypdf / pdfminer.six，没有就走内置解析器"
                    "（解 FlateDecode + Tj/TJ 算子 + ToUnicode）。抽不出来会提示走 ocr。")
    e.add_argument("paths", nargs="+", metavar="PDF", help="一个或多个 PDF 路径")
    e.add_argument("-o", "--out", help="输出文件（多个输入时视为目录）")
    e.add_argument("--engine", default="auto", choices=["auto", "builtin", "pypdf", "pdfminer"],
                   help="解析引擎，默认 auto（有 pypdf 用 pypdf，否则内置）")
    e.add_argument("--ocr", action="store_true", help="对判定为扫描件的页直接跑 OCR")
    e.add_argument("--lang", help="OCR 语言，如 zh-Hans / en-US；不填用系统默认")
    e.add_argument("--no-clean", action="store_true", help="不做后处理，原样输出")
    e.add_argument("--json", action="store_true", help="以 JSON 输出")
    e.set_defaults(func=cmd_extract)

    o = sub.add_parser(
        "ocr", help="图片 / 扫描件 OCR",
        description="对图片做 OCR：Windows 用系统 Windows.Media.Ocr，"
                    "其他平台用 tesseract；都没有会打印手动安装指引。")
    o.add_argument("paths", nargs="+", metavar="IMAGE", help="图片路径（png/jpg/bmp/tif）")
    o.add_argument("-o", "--out", help="输出文件（多个输入时视为目录）")
    o.add_argument("--lang", help="语言，如 zh-Hans / en-US / eng+chi_sim；不填自动")
    o.add_argument("--engine", default="auto", choices=["auto", "windows", "tesseract"],
                   help="强制指定引擎")
    o.add_argument("--no-clean", action="store_true", help="不做文本清洗")
    o.add_argument("--json", action="store_true", help="以 JSON 输出")
    o.set_defaults(func=cmd_ocr)

    c = sub.add_parser(
        "clean", help="文本后处理",
        description="清洗文本：连字符断行还原（exam-\\nple -> example）、硬换行合并、"
                    "重复页眉页脚与页码剔除、全角半角规整。可用 `-` 从 stdin 读。")
    c.add_argument("paths", nargs="+", metavar="TXT", help="文本文件，`-` 表示 stdin")
    c.add_argument("-o", "--out", help="输出文件（多个输入时视为目录）")
    c.add_argument("--no-join", action="store_true", help="不合并硬换行")
    c.add_argument("--no-dehyphenate", action="store_true", help="不处理行尾连字符")
    c.add_argument("--no-headers", action="store_true", help="不剔除重复页眉页脚")
    c.add_argument("--no-page-numbers", action="store_true", help="不剔除纯页码行")
    c.add_argument("--no-fullwidth", action="store_true", help="不做全角转半角")
    c.add_argument("--json", action="store_true", help="以 JSON 输出")
    c.set_defaults(func=cmd_clean)

    b = sub.add_parser(
        "batch", help="目录批量处理",
        description="对目录下所有 PDF / 图片跑 extract ->（必要时）ocr -> clean，"
                    "结果写 out/，并打印 文件名/页数/是否OCR/字符数/耗时 表格。")
    b.add_argument("directory", metavar="DIR", help="待处理目录")
    b.add_argument("-o", "--out", help="输出目录，默认 <DIR>/out")
    b.add_argument("-r", "--recursive", action="store_true", help="递归子目录")
    b.add_argument("--lang", help="OCR 语言")
    b.add_argument("--engine", default="auto", choices=["auto", "builtin", "pypdf", "pdfminer"],
                   help="PDF 文本层引擎")
    b.add_argument("--no-ocr", action="store_true", help="完全不跑 OCR")
    b.add_argument("--no-clean", action="store_true", help="不做后处理")
    b.add_argument("-q", "--quiet", action="store_true", help="不打印进度")
    b.add_argument("--json", action="store_true", help="以 JSON 输出")
    b.set_defaults(func=cmd_batch)
    return p


def main(argv=None):
    _utf8_stdout()
    parser = build_parser()
    args = parser.parse_args(argv)
    if not getattr(args, "cmd", None):
        parser.print_help()
        return 0
    try:
        return args.func(args) or 0
    except KeyboardInterrupt:
        print("\n已中断", file=sys.stderr)
        return 130


if __name__ == "__main__":
    raise SystemExit(main())
