# doc-text-kit · 文档取字工具：PDF / 图片 → 纯文本

从 PDF / 图片里取文字的小工具。**零第三方依赖就能跑**：PDF 文本层用标准库自己解，图片 OCR 在 Windows 上直接调系统自带的 `Windows.Media.Ocr`，其他平台调 `tesseract`。

只有三个 Python 文件是真的干活，没有服务、没有数据库、没有配置文件。

```
python -m doctext extract 论文.pdf          # PDF 文本层
python -m doctext ocr 截图.png               # 图片 OCR
python -m doctext clean draft.txt            # 文本清洗
python -m doctext batch ./docs -r            # 批量：extract -> ocr -> clean
```

要求 Python 3.9+。`pypdf` / `pdfminer.six` / `pypdfium2` 都是**可选加速**，装了就自动用，没装也能跑。

---

## 安装

```bash
git clone <repo> doc-text-kit
cd doc-text-kit
python -m doctext --version     # doc-text-kit 1.0.0
```

也可以直接：

```bash
python doc_text_kit.py extract a.pdf
```

想装加速器（可选）：

```bash
pip install pypdf            # 文本层解析更鲁棒
pip install pypdfium2        # 扫描件整页渲染（没有也能抽页内图片做 OCR）
```

---

## extract：从 PDF 抽文本层

```bash
python -m doctext extract text.pdf
```

真实输出（测试用 PDF：2 页，第 1 页英文含硬换行，第 2 页中文 + 重复页眉 + 页码）：

```
[text.pdf] 引擎=builtin 页数=2 字符数=172
  第 1 页  layer                          135 字符
  第 2 页  layer                           89 字符
  剔除重复页眉页脚 2 行
Document Text Extraction
This is an example of a hard hyphenated line.
Plain paragraph with extra spaces.

中文测试与扫描件识别示例
Second page: the header above repeats on every page.
```

注意三件事：
- `exam-\nple` 变成了 `example`（连字符断词还原）；
- 两页都出现的 `ACME Technical Report` 被当作页眉剔除；
- 页码 `1` / `2` 被剔除；
- 中文走的是 `/ToUnicode` CMap，不是猜的。

扫描件会明确告诉你下一步怎么走：

```
[scan.pdf] 引擎=builtin 页数=1 字符数=0
  第 1 页  文本层为空/乱码 -> 建议 ocr        0 字符  文本层为空

提示：整份文件都没抽到像样的文字，多半是扫描件 —— 追加 --ocr 或走 `ocr` 子命令。
```

加 `--ocr` 直接补上 OCR（先抽页内图片，抽不到再渲染整页）：

```
[scan.pdf] 引擎=builtin 页数=1 字符数=88
  第 1 页  ocr:image                       88 字符  文本层为空
Scanned Page One
This page has n 0 text layer at a 生
Everything here must come from OCR.
```

常用参数：

| 参数 | 说明 |
| --- | --- |
| `-o OUT` | 写文件；多个输入时当成目录 |
| `--engine auto\|builtin\|pypdf\|pdfminer` | 强制指定解析引擎 |
| `--ocr` | 对判定为扫描件的页直接 OCR |
| `--lang zh-Hans` | OCR 语言 |
| `--no-clean` | 不做后处理，原样输出 |
| `--json` | 结构化输出，方便脚本接 |

`--json` 片段：

```json
[
  {
    "path": "text.pdf",
    "engine": "builtin",
    "page_count": 2,
    "chars": 172,
    "pages": [{"index": 1, "source": "layer", "chars": 135, "reason": []}],
    "clean": {"dehyphenated": 1, "dropped_pages": 2, "dropped_headers": 2}
  }
]
```

---

## ocr：图片 / 扫描件

```bash
python -m doctext ocr hello.png
```

```
[hello.png] 引擎=windows-ocr 行数=3 字符数=89
Doc Text Kit OCR Test 2026
The quick brown foxjumps ove r the lazy dog.
中文识别测试：扫描件也能取到文字。
```

Windows 走 `Windows.Media.Ocr`（离线，不联网）：Python 生成一段 PowerShell 脚本写到临时目录，用 `powershell.exe -NoProfile -ExecutionPolicy Bypass` 调 WinRT，脚本把每行文字的包围盒写成 TSV，Python 按 y/x 排序还原阅读顺序。汉字之间被引擎塞的空格会在清洗阶段去掉。

其他平台走 `tesseract`：

```bash
python -m doctext ocr scan.png --lang chi_sim+eng
```

两个引擎都没有时，输出的不是报错，而是可照着做的安装指引：

```
没有可用的 OCR 引擎。两条路任选一条：
  Windows：设置 → 时间和语言 → 语言 → 添加语言，装好语言包后
  Windows.Media.Ocr 即自动可用；或安装 tesseract：
    winget install UB-Mannheim.TesseractOCR
```

---

## clean：文本后处理

```bash
python -m doctext clean sample.txt
```

输入（`sample.txt`）：

```
ACME Technical Report
The quick brown fox jumps over the lazy
dog. This is an exam-
ple of a hard hyphenated line.

1
ACME Technical Report
Another paragraph that got hard-wrapped
into two lines.
2
```

输出：

```
[sample.txt] 198 -> 148 字符，合行 2 处，连字符接词 1 处，剔除页码 2 行，剔除重复页眉页脚 2 行
The quick brown fox jumps over the lazy dog. This is an example of a hard hyphenated line.

Another paragraph that got hard-wrapped into two lines.
```

规则（都是保守规则，宁可少合并不乱合并）：

1. **连字符接词**：`exam-\nple` → `example`；下一行大写开头则保留连字符（`self-\nContained`）；
2. **硬换行合并**：上一行以 `, ; ， 、` 结尾，或下一行小写/CJK 开头，或上一行已经 ≥ 45 字符；
3. **重复页眉页脚**：同一行（数字归一化后）在 ≥ 一半页面出现且长度 ≤ 80 → 剔除；
4. **纯页码**：`3`、`- 3 -`、`Page 3 of 10`、`第 3 页` 一律剔除；
5. **全角半角**：全角数字/字母 → 半角，全角空格 → 空格；**中文标点不动**（不把 `，。：` 变成 `,.:`）；
6. **空白**：行尾空格、连续空格、3 个以上空行压缩；
7. **CJK 空格**：汉字/假名之间、汉字与中文标点之间的空格删除（OCR 常见噪声）。

`-` 表示从 stdin 读：

```bash
type draft.txt | python -m doctext clean -
```

参数：`--no-join`、`--no-dehyphenate`、`--no-headers`、`--no-page-numbers`、`--no-fullwidth`。

---

## batch：目录批量

```bash
python -m doctext batch ./docs -r
```

真实输出（5 个文件：1 个文字版 PDF、1 个扫描版 PDF、3 张图片）：

```
文件名     页数  是否OCR  字符数   耗时
---------  ----  -------  ------  -----
hello.png     1       是      89  0.40s
page1.jpg     1       是      88  0.39s
page1.png     1       是      88  0.37s
scan.pdf      1       是      88  0.35s
text.pdf      2       否     172  0.00s

共 5 个文件，其中 4 个走了 OCR，总字符 525，耗时 1.51s，输出目录 ./docs/out
```

每个文件在 `out/` 下对应一个 `.txt`（UTF-8 无 BOM，LF）。永不 OCR 用 `--no-ocr`，只要原文不清洗用 `--no-clean`，`--json` 给脚本用。

---

## 什么时候判定「这是扫描件」

不靠词典，只看文本层本身的质量，三项加权：

| 检查 | 触发条件 | 说明 |
| --- | --- | --- |
| 有效字符数 | 去空白后 < 24 | 基本没抽到字 |
| 异常字符率 | > 10% | 私有区、`U+FFFD`、控制符 —— 字体缺 ToUnicode 的典型症状 |
| 无法解码字形 | > 30% | 2 字节 CID 一个都映射不出来 |

分数低于 0.55 判为需要 OCR。相比「按语言猜」，这套判据对中日韩文档同样成立 —— 中文页不会被误判成乱码。

PDF 内部的实现选择：

- 对象靠 `N G obj ... endobj` 扫描，不依赖 xref，**xref 坏掉的 PDF 也能读**；
- 支持 `/ObjStm` 对象流（现代 PDF 把对象压进流里，不处理就一页都读不到）；
- 文本算子 `Tj` / `TJ` / `'` / `"`，行位置靠 `Td` / `TD` / `Tm` / `T*` + 字号推算；
- `TJ` 数组里 `< -120` 的位移补一个空格（不然 `Hello` `World` 会粘成 `HelloWorld`）；
- 扫描件优先抽页内图片（DCTDecode 的 JPEG 直接落盘，FlateDecode 的裸位图自己拼 PNG），比渲染整页快得多，也不需要装渲染库。

---

## 目录结构

```
doc-text-kit/
  doctext/__init__.py      版本号
  doctext/__main__.py      argparse：extract / ocr / clean / batch
  doctext/pdf.py           PDF 文本层抽取（标准库 + 可选 pypdf）
  doctext/ocr.py           Windows OCR / tesseract 双路径
  doctext/clean.py         文本清洗规则
  doctext/batch.py         批量调度 + 结果表
  doc_text_kit.py          python -m doctext 兼容入口
  README.md
  LICENSE
```

---

## 已知限制

- **加密 PDF** 不处理，会直接说「已加密，本工具不解密」；
- **JPX / CCITT / JBIG2 编码的图片** 不转码，这类扫描件需要 `pypdfium2` 走整页渲染；
- **没有 ToUnicode 的 CID 字体**（少见，多为老式排版软件产出）抽出来是空的 —— 这种只能 OCR；
- **表格与多栏排版** 按视觉行切，不做栏位还原；
- `TJ` 的字距推断是启发式的，个别 PDF 会出现词间少空格或多空格，跑一遍 `clean` 能修掉大部分。

## 相关项目

同系列的独立小工具，每个都能单独用：

| 项目 | 干什么 |
| --- | --- |
| [text-verify](https://github.com/MJJ01282007/text-verify) | OCR/转录结果与原文逐词比对，标出漏/多/错/拆合 |
| [lemma-lookup](https://github.com/MJJ01282007/lemma-lookup) | 英文查词与词形还原，内置 4.3 万条词形表 |
| [para-reader](https://github.com/MJJ01282007/para-reader) | 双语平行阅读器：逐句对齐、查词、测试（桌面 + 网页） |

本项目的定位：PDF/图片取字：文本层解析 + Windows OCR + 清洗 + 批量。

## License

MIT，见 [LICENSE](LICENSE)。Copyright (c) 2026 MJJ01282007
