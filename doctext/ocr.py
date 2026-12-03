# -*- coding: utf-8 -*-
"""图片 / 扫描件 OCR：Windows 自带 Windows.Media.Ocr，其他平台走 tesseract。

Windows 路径通过一段临时生成的 PowerShell 脚本调用 WinRT（见 OCR_PS1_SOURCE），
脚本把每行文字的包围盒写成 TSV，Python 侧按 y/x 排序还原阅读顺序。
tesseract 路径直接 `tesseract img stdout`，不需要中间文件。
"""

import os
import shutil
import subprocess
import sys
import tempfile

__all__ = ["ocr_file", "ocr_bytes", "available_engines", "guidance", "image_size"]

IMAGE_EXTS = {".png", ".jpg", ".jpeg", ".bmp", ".tif", ".tiff", ".gif", ".webp"}

# 与 cet4-reader/desktop/tools/ocr_win.ps1 同源，加了多处引擎回退。
# 注意：脚本以 UTF-8 无 BOM 落盘，注释与字符串全部保持 ASCII，
# 这样 Windows PowerShell 5.1 按 ANSI 读取也不会出现乱码或解析失败。
OCR_PS1_SOURCE = r"""param(
    [Parameter(Mandatory = $true)][string]$Path,
    [Parameter(Mandatory = $true)][string]$Out,
    [string]$Lang = ''
)
$ErrorActionPreference = 'Stop'
Add-Type -AssemblyName System.Runtime.WindowsRuntime | Out-Null
$asTaskGeneric = ([System.WindowsRuntimeSystemExtensions].GetMethods() | Where-Object {
        $_.Name -eq 'AsTask' -and $_.GetParameters().Count -eq 1 -and
        $_.GetParameters()[0].ParameterType.Name -eq 'IAsyncOperation`1'
    })[0]
function Await($WinRtTask, $ResultType) {
    $asTask = $asTaskGeneric.MakeGenericMethod($ResultType)
    $netTask = $asTask.Invoke($null, @($WinRtTask))
    $netTask.Wait(-1) | Out-Null
    $netTask.Result
}
[Windows.Media.Ocr.OcrEngine, Windows.Foundation, ContentType = WindowsRuntime] | Out-Null
[Windows.Graphics.Imaging.BitmapDecoder, Windows.Foundation, ContentType = WindowsRuntime] | Out-Null
[Windows.Storage.StorageFile, Windows.Foundation, ContentType = WindowsRuntime] | Out-Null
[Windows.Globalization.Language, Windows.Foundation, ContentType = WindowsRuntime] | Out-Null

$engine = $null
if ($Lang -ne '') {
    try {
        $engine = [Windows.Media.Ocr.OcrEngine]::TryCreateFromLanguage(
            [Windows.Globalization.Language]::new($Lang))
    } catch { $engine = $null }
}
if ($null -eq $engine) {
    $engine = [Windows.Media.Ocr.OcrEngine]::TryCreateFromUserProfileLanguages()
}
if ($null -eq $engine) { Write-Error 'no OCR language pack installed'; exit 2 }

$file = Await ([Windows.Storage.StorageFile]::GetFileFromPathAsync($Path)) ([Windows.Storage.StorageFile])
$stream = Await ($file.OpenAsync([Windows.Storage.FileAccessMode]::Read)) ([Windows.Storage.Streams.IRandomAccessStream])
$decoder = Await ([Windows.Graphics.Imaging.BitmapDecoder]::CreateAsync($stream)) ([Windows.Graphics.Imaging.BitmapDecoder])
$bitmap = Await ($decoder.GetSoftwareBitmapAsync()) ([Windows.Graphics.Imaging.SoftwareBitmap])
$result = Await ($engine.RecognizeAsync($bitmap)) ([Windows.Media.Ocr.OcrResult])

$sb = New-Object System.Text.StringBuilder
foreach ($line in $result.Lines) {
    $x0 = 1e9; $y0 = 1e9; $x1 = 0.0; $y1 = 0.0
    foreach ($w in $line.Words) {
        $r = $w.BoundingRect
        if ($r.X -lt $x0) { $x0 = $r.X }
        if ($r.Y -lt $y0) { $y0 = $r.Y }
        if (($r.X + $r.Width) -gt $x1) { $x1 = $r.X + $r.Width }
        if (($r.Y + $r.Height) -gt $y1) { $y1 = $r.Y + $r.Height }
    }
    [void]$sb.AppendLine(("{0:F1}`t{1:F1}`t{2:F1}`t{3:F1}`t{4}" -f $x0, $y0, $x1, $y1, ($line.Text -replace "`t", ' ')))
}
[IO.File]::WriteAllText($Out, $sb.ToString(), (New-Object System.Text.UTF8Encoding($false)))
$stream.Dispose()
Write-Output ("lines=" + $result.Lines.Count)
"""

_PS1_CACHE = {}


def _powershell():
    """优先 Windows PowerShell 5.1（WinRT 投影最稳），退回 pwsh。"""
    for name in ("powershell.exe", "pwsh.exe", "pwsh"):
        p = shutil.which(name)
        if p:
            return p
    return None


def _ps1_path():
    if "path" not in _PS1_CACHE:
        d = tempfile.mkdtemp(prefix="doctext_ocr_")
        p = os.path.join(d, "ocr_win.ps1")
        with open(p, "w", encoding="utf-8", newline="\n") as f:
            f.write(OCR_PS1_SOURCE)
        _PS1_CACHE["path"] = p
        _PS1_CACHE["dir"] = d
    return _PS1_CACHE["path"]


def available_engines():
    """返回可用引擎列表，按优先级。"""
    out = []
    if sys.platform == "win32" and _powershell():
        out.append("windows")
    if shutil.which("tesseract"):
        out.append("tesseract")
    return out


def guidance():
    """两条路都不可用时的手动指引。"""
    lines = ["没有可用的 OCR 引擎。两条路任选一条："]
    if sys.platform == "win32":
        lines.append("  Windows：设置 → 时间和语言 → 语言 → 添加语言，装好语言包后")
        lines.append("  Windows.Media.Ocr 即自动可用；或安装 tesseract：")
        lines.append("    winget install UB-Mannheim.TesseractOCR")
    else:
        lines.append("  Linux:  apt install tesseract-ocr tesseract-ocr-chi-sim")
        lines.append("  macOS:  brew install tesseract tesseract-lang")
    lines.append("  装好后 `tesseract --version` 能输出版本号即可，本工具自动检测。")
    return "\n".join(lines)


def image_size(path):
    """不装 Pillow 也能拿到 PNG/JPEG 尺寸；失败返回 (0, 0)。"""
    try:
        with open(path, "rb") as f:
            head = f.read(32)
            if head[:8] == b"\x89PNG\r\n\x1a\n":
                import struct
                w, h = struct.unpack(">II", head[16:24])
                return w, h
            if head[:2] == b"\xff\xd8":
                f.seek(2)
                while True:
                    marker = f.read(2)
                    if len(marker) < 2 or marker[0] != 0xFF:
                        return 0, 0
                    if marker[1] in (0xC0, 0xC1, 0xC2):
                        f.read(3)
                        h, w = __import__("struct").unpack(">HH", f.read(4))
                        return w, h
                    seg = f.read(2)
                    if len(seg) < 2:
                        return 0, 0
                    f.seek(int.from_bytes(seg, "big") - 2, 1)
    except OSError:
        pass
    return 0, 0


def _run_windows(path, lang, timeout=120):
    ps = _powershell()
    if not ps:
        raise RuntimeError("找不到 PowerShell")
    out = path + ".doctext.tsv"
    cmd = [ps, "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass",
           "-File", _ps1_path(), path, out]
    if lang:
        cmd.append(lang)
    proc = subprocess.run(cmd, capture_output=True, timeout=timeout,
                          creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    if not os.path.exists(out):
        err = (proc.stderr or b"").decode("utf-8", "replace").strip()[:300]
        raise RuntimeError("Windows OCR 失败：%s" % (err or "未生成结果文件"))
    rows = []
    with open(out, encoding="utf-8") as f:
        for line in f:
            parts = line.rstrip("\n").split("\t")
            if len(parts) >= 5 and parts[4].strip():
                try:
                    y, x = float(parts[1]), float(parts[0])
                except ValueError:
                    y, x = 0.0, 0.0
                rows.append((round(y, 1), round(x, 1), parts[4].strip()))
    try:
        os.remove(out)
    except OSError:
        pass
    rows.sort()
    return [r[2] for r in rows]


def _run_tesseract(path, lang, timeout=180):
    exe = shutil.which("tesseract")
    if not exe:
        raise RuntimeError("找不到 tesseract 命令")
    langs = lang or "eng"
    if "+" not in langs:
        # 常用中文环境自动带上简体
        candidates = [langs, "eng"]
        try:
            listed = subprocess.run([exe, "--list-langs"], capture_output=True,
                                    timeout=20, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
            have = (listed.stdout or b"").decode("utf-8", "replace").split()
        except Exception:
            have = []
        if "chi_sim" in have and "chi_sim" not in langs:
            candidates.insert(0, langs + "+chi_sim" if langs != "eng" else "chi_sim+eng")
        for cand in candidates:
            parts = cand.split("+")
            if all(p in have for p in parts) or not have:
                langs = cand
                break
    proc = subprocess.run([exe, path, "stdout", "-l", langs, "--psm", "3"],
                          capture_output=True, timeout=timeout,
                          creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    text = (proc.stdout or b"").decode("utf-8", "replace")
    if not text.strip() and proc.returncode != 0:
        err = (proc.stderr or b"").decode("utf-8", "replace")[:300]
        raise RuntimeError("tesseract 失败：%s" % (err or "退出码 %d" % proc.returncode))
    return [ln.strip() for ln in text.splitlines() if ln.strip()]


def ocr_file(path, lang=None, engine="auto"):
    """对单张图片做 OCR，返回 (行列表, 引擎名)。"""
    if not os.path.exists(path):
        raise RuntimeError("文件不存在：%s" % path)
    path = os.path.abspath(path)
    ext = os.path.splitext(path)[1].lower()
    if ext not in IMAGE_EXTS:
        raise RuntimeError("不支持的图片格式：%s" % ext)
    order = available_engines()
    if engine != "auto":
        order = [engine] if engine in order else []
    if not order:
        raise RuntimeError(guidance())
    errors = []
    for name in order:
        try:
            if name == "windows":
                return _run_windows(path, lang), "windows-ocr"
            if name == "tesseract":
                return _run_tesseract(path, lang), "tesseract"
        except Exception as e:      # 逐个引擎回退
            errors.append("%s: %s" % (name, e))
    raise RuntimeError("；".join(errors) or guidance())


def ocr_bytes(blob, suffix=".png", lang=None, engine="auto"):
    """对内存里的图片字节做 OCR。"""
    d = tempfile.mkdtemp(prefix="doctext_img_")
    p = os.path.join(d, "input" + suffix)
    try:
        with open(p, "wb") as f:
            f.write(blob)
        return ocr_file(p, lang=lang, engine=engine)
    finally:
        try:
            os.remove(p)
            os.rmdir(d)
        except OSError:
            pass
