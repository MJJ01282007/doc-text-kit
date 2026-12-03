#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""兼容入口：`python doc_text_kit.py extract x.pdf` 等价于 `python -m doctext extract x.pdf`。"""

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from doctext.__main__ import main  # noqa: E402

if __name__ == "__main__":
    raise SystemExit(main())
