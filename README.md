# PDF Crop Tool V2 for Windows

一个面向 Windows 的可视化 PDF 手动裁边工具。V2 使用高 DPI 感知和 2 倍超采样预览，在 Windows 缩放环境下显示更清晰，并重新设计了界面和四边裁切控制。

提供 Windows 10/11 64 位免安装便携版；直接使用 EXE 时不需要安装 Python。

![PDF Crop Tool](docs/screenshots/main-window.png)

## 功能

- 拖入 PDF 或通过文件选择器打开 PDF。
- 支持多页 PDF，每页可使用不同的裁剪框。
- 可把当前页的裁剪比例应用到全部页面。
- 输入毫米数值时，预览中的边框实时更新。
- 四边数值提供大号“− / ＋”按钮，每次精确调整 `0.5 mm`。
- 框选后可继续拖动四条边、四个角，或移动整个保留区域。
- 裁剪框提供四边和四角共 8 个清晰调节点。
- 支持 Windows 高 DPI，PDF 页面采用 2 倍超采样高清预览。
- 支持旋转 0°、90°、180°、270° 的页面。
- 原 PDF 不会被覆盖，结果另存为新文件。
- 保存时同步更新 MediaBox、CropBox、BleedBox、TrimBox 和 ArtBox。

## 直接使用便携版

1. 下载并解压 `release/PDFCropTool-Portable.zip`。
2. 保持 `PDFCropTool.exe` 和 `_internal` 文件夹位于同一目录。
3. 双击 `PDFCropTool.exe`。
4. 将 PDF 拖入窗口，或点击“打开 PDF…”。
5. 在预览中调整保留区域，然后点击“保存裁剪后的 PDF”。

请移动整个 `PDFCropTool-Portable` 文件夹，不要只复制 EXE。

如需核对下载文件完整性，可使用 `release/SHA256SUMS.txt` 中的 SHA-256 值。

## 临时文件与 C 盘说明

本项目发布的是 PyInstaller **onedir** 便携版，不是 onefile 单文件版。因此启动时不会把依赖解压到 `%TEMP%\_MEIxxxxxx`，程序所需文件都保存在 EXE 旁边的 `_internal` 中。

保存裁剪结果时，程序会在**输出 PDF 所在目录**创建一个短暂的临时 PDF，校验成功后再原子替换为目标文件；失败或完成后会清理该临时文件。把程序和输出位置放在 E 盘时，应用自身不会为了运行或保存而向 C 盘解压支持文件。

Windows 本身仍可能产生系统级记录，例如 Prefetch、Defender 扫描记录或“最近使用的文件”。这些由操作系统管理，不属于本程序生成的数据，也无法由普通便携程序完全禁止。

## 快捷键

- `Ctrl+O`：选择 PDF
- `Ctrl+S`：保存裁剪结果
- `←` / `→`：上一页 / 下一页
- `Delete`：重置当前页裁剪框

## 从源代码运行

需要 Python 3.10 或更高版本。

```powershell
python -m pip install -r requirements.txt
python .\src\pdf_crop_gui.py
```

## 重新构建便携版

先安装构建依赖：

```powershell
python -m pip install -r requirements-dev.txt
```

然后在项目根目录运行：

```powershell
powershell -ExecutionPolicy Bypass -File .\scripts\build-portable.ps1
```

脚本会生成：

- `release/PDFCropTool-Portable/`
- `release/PDFCropTool-Portable.zip`

构建过程中使用的 PyInstaller 缓存、工作目录和 `TEMP/TMP` 都位于仓库内的 `.build` 目录；构建成功后该目录会自动删除。

## 项目结构

```text
pdf-crop-tool-windows/
├─ README.md
├─ requirements.txt
├─ requirements-dev.txt
├─ src/
│  └─ pdf_crop_gui.py
├─ scripts/
│  └─ build-portable.ps1
├─ docs/
│  └─ screenshots/
│     └─ README.md
└─ release/
   ├─ PDFCropTool-Portable/
   │  ├─ PDFCropTool.exe
   │  ├─ PORTABLE_README.txt
   │  └─ _internal/
   ├─ PDFCropTool-Portable.zip
   └─ SHA256SUMS.txt
```

## 注意事项

- PDF 裁切只改变页面可见边界。框外原始内容可能仍保留在文件数据中，因此不要把本工具当作敏感信息删除工具。
- 阅读器显示在白色纸张外部的灰色投影通常是阅读器界面效果，不属于 PDF 页面内容。
- 加密 PDF 会提示输入密码。
