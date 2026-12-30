# Easy DNG Photo Crop（无损 DNG 图片裁剪工具）

[English](README.md) | [简体中文](README-zh.md)

一款简单易用、真正无损的 `.dng` RAW 照片裁剪工具，完整保留 **HDR 亮度信息与元数据**，同时提供 **Python 桌面 GUI（`tkinter`）**、**浏览器 WebUI（`Flask` + HTML5 Canvas）**、**命令行（CLI）** 及 **YAML 配置系统**。

---

## 核心特性

- **直观拖拽与精细微调**：鼠标拖拽划定裁剪区域，支持 8 个边角控制点微调、框内整体拖动、底部 `(X, Y, W, H)` 像素级输入、比例锁定（`Free`、`Original`、`1:1`、`3:2`、`4:3`、`16:9` + 方向互换）、撤销（`Ctrl+Z`）及一键清除（`Esc` / `C` / `Delete`）。
- **无损画质与 HDR 亮度信息保留**：
  - **物理像素无损裁剪（默认）**：直接切片原始 Bayer CFA / Linear / 16-bit & 32-bit 浮点 HDR 像素矩阵（不解马赛克、不降位深），严格保持 Bayer CFA 相位并通过 `DefaultCropOrigin` 实现 1 像素级精确裁剪；自动清理失效的旧摘要（`NewRawImageDigest` / `RawImageDigest`）以兼容 Adobe Camera Raw / Photoshop；精确重映射 `ProfileGainTableMap`（Tag `52525`）、`OpcodeList1/2/3`（含 4 通道 Bayer 相位对齐的 `GainMap` 与 `FixVignetteRadial`）、辅助 GainMap SubIFD 及内嵌 JPEG MPF GainMap。
  - **DNG 元数据无损裁剪**：原始 RAW 字节流与 MakerNotes 100% 原封不动，仅更新 `DefaultCropOrigin` / `DefaultCropSize` 并同步裁剪内嵌预览图。
- **DNG 保存选项（支持 YAML 持久化）**：
  - **无损压缩**（默认开启：系统若安装 Adobe DNG Converter 则自动调用官方无损压缩，否则无缝回退内置分块 Lossless JPEG / Deflate 无损编码）
  - **嵌入快速载入数据**（默认开启）
  - **JPEG 预览**（默认 `full` 完整大小，可选 `medium` 中等大小 / `none` 无）
  - **HDR 输出**（默认开启且为 `full` 完全模式，写入 Adobe Camera Raw 标准 `crs:HDREditMode="1"` 与 `crs:HDRMaxValue="+8.00"`，可选 `preserve` 仅保留 / `off` 关闭）
- **双界面 + 命令行**：
  - 零额外 GUI 依赖的 `tkinter` 桌面端（`python main.py`）
  - 零构建步骤的 `Flask` + HTML5 Canvas WebUI（`python main.py web --open`），内置可视化本地目录浏览弹窗
  - 无界面命令行批量调用（`python main.py crop ...`）
- **高效异步工作流**：
  - 后台 FIFO 异步保存队列，点击 `Save Crop` 或 `Save & Next` 立即入队无需等待；保存期间手动切图不会误触发自动跳转
  - 队列未完成时关闭桌面窗口或浏览器标签页会自动弹出拦截提示
  - 自动记住每张图片的裁剪区域，切图后再切回自动恢复
  - 默认加载当前目录并保存到 `crop` 文件夹，支持随时更改工作目录与保存目录；输出自动按 `-01`、`-02`… 递增防冲突命名

---

## 环境要求与安装

- Python `3.11` – `3.14`
- 可选：**Adobe DNG Converter**（Windows / macOS 下自动检测，用于输出与 Adobe Camera Raw 完全一致的无损压缩与快速载入数据；未安装时自动使用内置纯 Python 无损编码器）

```bash
pip install -r requirements.txt
```

核心依赖：`tifffile`、`pillow`、`numpy`、`opencv-python`、`flask`、`pyyaml`。  
可选编解码依赖（已包含在 `requirements.txt` 中）：`imagecodecs`、`rawpy`。

---

## 快速启动

```bash
# 1. 启动 Python 桌面 GUI（默认加载当前目录，结果保存到 ./crop）
python main.py
python main.py gui --dir "D:\Photos\RAW" --output "D:\Photos\RAW\crop"

# 2. 启动浏览器 WebUI
python main.py web --open
python main.py web --dir "D:\Photos\RAW" --port 5000 --open

# 3. 命令行单张裁剪
python main.py crop input.dng --box 100 100 1200 800 --mode physical
```

所有子命令均支持通过 `--config path/to/config.yaml` 指定自定义 YAML 配置文件。

---

## YAML 配置文件（`config.yaml` / `config.example.yaml`）

[`config.example.yaml`](config.example.yaml) 是仓库自带的配置模板。启动时如果尚未存在 `config.yaml`，程序会自动从 `config.example.yaml` 复制生成 `config.yaml`（已加入 `.gitignore`，方便保存个人配置而不污染 Git）。加载顺序：`--config` → 当前目录 `config.yaml` → 项目根目录 `config.yaml` → `~/.dng-crop/config.yaml`。你可以直接编辑 `config.yaml`，或在 GUI / WebUI 中调整后点击 **Save YAML Config** 保存。

```yaml
paths:
  work_dir: null          # null 表示启动时加载当前目录
  output_dir: crop        # 相对路径会解析到 work_dir 下，也可填绝对路径

crop:
  mode: physical          # physical（物理像素无损）| metadata（元数据无损）
  aspect_ratio: free      # free | original | 1:1 | 3:2 | 4:3 | 16:9

dng_save:
  lossless_compression: true
  embed_fast_load_data: true
  jpeg_preview: full      # full（完整大小）| medium（中等大小）| none（无）
  hdr:
    enabled: true
    mode: full            # full（完全）| preserve（仅保留）| off（关闭）
    max_value: "+8.00"
  backend: auto           # auto | adobe_dng_converter | builtin
  adobe_dng_converter_path: null

ui:
  preview_max_dim: 2048
  web_host: 127.0.0.1
  web_port: 5000
```

---

## 键盘与鼠标快捷键

| 快捷键 | 功能 |
| --- | --- |
| `Enter` / `Ctrl+S` | 加入异步队列无损保存裁剪结果（`-01`、`-02`…） |
| `Ctrl+Alt+S` | 立即入队保存并切换到下一张（无需等待） |
| `Esc` / `C` / `Delete` | 清除当前裁剪区域 |
| `A` | 选中整张画面 |
| `↑` `↓` `←` `→` | 存在选区时微调位置 `1 px`（按住 `Shift` 为 `10 px`）；无选区时左右切换图片 |
| `Ctrl + ↑ ↓ ← →` | 微调选区边界尺寸 `1 px`（`Ctrl+Shift` 为 `10 px`） |
| `[` / `]` / `PgUp` / `PgDn` | 切换上一张 / 下一张 `.dng` 图片 |
| `Ctrl + Alt + 鼠标滚轮` | 切换上一张 / 下一张 `.dng` 图片 |
| `鼠标滚轮` / `+` / `-` | 画面缩放 |
| `Shift + 鼠标滚轮` | 画面左右平移 |
| `Alt + 鼠标滚轮` | 画面上下平移 |
| `Space + 拖动` / 中键或右键拖动 | 自由拖动画布 |
| `0` / `F` | 自适应窗口大小 |
| `1` | 100% 原始像素比例显示 |
| `M` | 切换「物理像素无损」/「DNG 元数据无损」模式 |
| `Ctrl+Z` | 撤销上一次裁剪框操作 |
| `R` / `F5` | 刷新工作目录文件列表 |
| `Ctrl+O` / `Ctrl+Shift+O` | 更改工作目录 / 更改保存目录 |
| `?` / `F1` | 打开/关闭快捷键帮助面板 |

---

## 运行自动化测试

```bash
python -m unittest discover -s tests -v
```

---

## 目录结构

```text
dng-crop/
├── config.example.yaml          # YAML 配置文件模板（首次启动自动复制为 config.yaml）
├── main.py                      # 根目录快捷启动入口
├── pyproject.toml               # 项目配置与依赖声明
├── requirements.txt             # Python 依赖列表
├── src/dng_crop/
│   ├── __main__.py              # CLI 分发器（gui / web / crop）
│   ├── core/                    # 核心无损 DNG、HDR、YAML 配置与异步队列引擎
│   │   ├── config.py
│   │   ├── cropper.py
│   │   ├── geometry.py
│   │   ├── hdr_meta.py
│   │   ├── models.py
│   │   ├── naming.py
│   │   ├── preview.py
│   │   ├── save_queue.py
│   │   └── tiff_dng.py
│   ├── gui/                     # Python tkinter 桌面 GUI
│   │   ├── app.py
│   │   └── canvas.py
│   └── web/                     # Flask REST API + HTML5 Canvas WebUI
│       ├── server.py
│       ├── templates/index.html
│       └── static/{app.js,style.css}
└── tests/                       # 单元与集成自动化测试套件
```
