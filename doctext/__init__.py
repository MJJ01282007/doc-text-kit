# -*- coding: utf-8 -*-
"""doc-text-kit：PDF / 图片取文本的独立小工具。

四个子命令：
    extract  PDF 文本层抽取
    ocr      图片 / 扫描件 OCR
    clean    文本后处理
    batch    批量 extract -> ocr -> clean

全部只用标准库；pypdf / pdfminer.six / pypdfium2 / PyMuPDF 存在时自动加速。
"""

__version__ = "1.0.0"
__all__ = ["__version__"]
