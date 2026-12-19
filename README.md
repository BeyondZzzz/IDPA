# IDPA · PDF 转 EPUB

IDPA（Intelligent Document Processing Agent）是一个探索文档处理 Agent 开发的学习项目。当前已实现本地 PDF → EPUB 转换与质量检查，适合将带有文字层的长篇 PDF 转成可以调整正文排版、点击目录阅读的电子书。

目前通过 Python 规则处理文档，**尚未接入大模型 API，也不需要 API Key**。支持正文段落重排、标题层级及对齐推断、重复页眉页脚过滤、代码块、目录跳转、符号与说明双列排列，以及部分表格、图表和公式的布局保留。

## 环境要求

以下启动步骤使用 **Windows PowerShell**，已使用 Python 3.12、Java 21 验证。

- Python 3.12，能够运行 `py -3.12`。
- Git，用于获取与更新代码。
- Java 21，`java` 命令需要在 PATH 中。
- EPUBCheck 5.4.0，按下方说明单独安装。完整转换会强制执行格式检查。

```powershell
py -3.12 --version
git --version
java -version
```

## 1. 获取代码并安装 Python 依赖

已经有本项目文件夹时，直接进入现有目录：

```powershell
cd "D:\TRAE coding\IDPA"
```

首次获取代码时，在你准备存放项目的目录执行以下命令。仓库需要访问权限时，先完成 GitHub 登录。

```powershell
git clone https://github.com/BeyondZzzz/IDPA.git
cd IDPA
```

以下命令均在项目根目录执行。创建虚拟环境后，直接使用其中的 Python，无需激活环境或修改 PowerShell 执行策略。

```powershell
py -3.12 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.lock.txt
.\.venv\Scripts\python.exe -m pip check
```

已经配置好 `.venv` 的环境，更新代码后重新执行安装依赖和 `pip check` 两条命令即可。

## 2. 安装 EPUBCheck

从 [EPUBCheck 5.4.0 官方发布页](https://github.com/w3c/epubcheck/releases/tag/v5.4.0) 下载发布用 ZIP 压缩包。解压后，将包含 `epubcheck.jar` 和 `lib` 的完整工具目录放到项目的 `tools/epubcheck` 下：

```text
IDPA/
  tools/
    epubcheck/
      epubcheck.jar
      lib/
      licenses/
      ...
```

保留压缩包中的依赖和许可证文件。只复制 JAR 会缺少运行依赖。

验证文件位置与 Java：

```powershell
Test-Path ".\tools\epubcheck\epubcheck.jar"
Test-Path ".\tools\epubcheck\lib"
java -version
```

前两条命令应返回 `True`。本机已经有以上目录时，无需重新下载。

## 3. 先验证环境

生成一个很小的环境测试 EPUB，再检查文件格式：

```powershell
.\.venv\Scripts\python.exe smoke_epub.py
java -jar ".\tools\epubcheck\epubcheck.jar" --json "runs/smoke.check.json" "runs/smoke.epub"
.\.venv\Scripts\python.exe -m pytest -q
```

`runs/smoke.epub` 生成成功、EPUBCheck 没有错误，并且回归测试通过后，就可以开始转换。

## 4. 转换自己的 PDF

**当前入口是命令行程序。** 将下面的 PDF 路径替换为你的实际文件路径，包含空格的路径需要保留引号：

```powershell
.\.venv\Scripts\python.exe convert_pdf.py "D:\你的资料\输入文档.pdf" --output "runs\result.epub"
```

输出目录会自动创建。输入文件可以放在项目外；建议明确传入输入路径。省略输入参数时，程序会寻找本地的 `data/raw/sample.pdf`，这个文件不随仓库提供。

调试时可以只转换某一页，`--page` 使用 PDF 的实际页序，从 1 开始：

```powershell
.\.venv\Scripts\python.exe convert_pdf.py "D:\你的资料\输入文档.pdf" --output "runs\page-test.epub" --page 6
```

查看可用参数：

```powershell
.\.venv\Scripts\python.exe convert_pdf.py --help
```

转换会依次执行内容核对、三种屏幕与字号配置的重排检查、EPUBCheck 格式检查。全部通过时进程退出码为 `0`；检查失败时通常为 `2`。PowerShell 可以在命令结束后用 `$LASTEXITCODE` 查看结果。

**检查失败时也可能保留 EPUB 候选文件**，应结合诊断报告排查，不能仅凭文件存在判断转换成功。缺少 Java 或 EPUBCheck 时，格式检查显示 `not_run`，本次转换不会被判定为通过。

## 5. 查看结果与排版预览

用支持 EPUB 的阅读器打开 `runs/result.epub`。目录中的数字保留原书页码，点击跳转到转换后的对应位置；电子书的实际分页会随屏幕和字号变化。

生成逐页预览和总览图：

```powershell
.\.venv\Scripts\python.exe verify_epub.py "runs\result.epub" --previews
```

预览检查包含 600 × 850、390 × 700 两种页面尺寸，以及窄屏 18 号正文。长书可能生成大量图片，需要等待并预留磁盘空间。预览存放在 `runs/result.review/<EPUB文件哈希前12位>/`，方便核对图片属于哪次输出。

转换生成的报告与 EPUB 同目录、同文件名前缀：

| 文件 | 用途 |
| --- | --- |
| `result.epub` | 转换后的电子书 |
| `result.layout.json` | 提取的文字与坐标、标题特征、区域分类、字体兼容记录 |
| `result.quality.json` | 来源文字单元、位图、链接与标题的核对结果 |
| `result.render.json` | 重排页数、空白页／越界检查与视觉复核状态 |
| `result.format.json` | EPUBCheck 是否运行及结果 |
| `result.check.json` | EPUBCheck 原始报告，实际运行检查器后生成 |

自动检查通过后，仍需查看预览，重点核对目录、符号表、多列表格、代码块和复杂图形。视觉复核状态默认是 `pending`，不会自动宣称排版已经人工确认。中文 HTML 复核报告属于按次整理的产物，不是转换命令的默认输出。

## 项目文件

| 文件／目录 | 职责 |
| --- | --- |
| `convert_pdf.py` | 转换命令入口、EPUB 组织与样式、串联检查 |
| `pdf_layout.py` | 字体、文字位置、标题与边栏特征、符号排列 |
| `pdf_regions.py` | 识别代码、表格、提示框、图形与公式区域 |
| `pdf_conversion.py` | 将识别后的内容组织成可阅读的电子书内容 |
| `pdf_quality.py` | 独立核对生成文件中的内容与资源 |
| `verify_epub.py` | 重排检查、预览生成与 EPUBCheck 调用 |
| `smoke_epub.py` | 环境测试文件生成 |
| `inspect_pdf.py` | 早期文字提取实验，固定读取 `data/raw/sample.pdf` 的第 2 页 |
| `tests/` | 通用规则与渲染兼容性的回归测试 |
| `docs/conversion_quality.txt` | 质量检查流程与适用范围说明 |

## 当前限制与排错

- 当前主要处理有可用文字层的 PDF。扫描件尚未集成 OCR；没有可提取文字的内容页会被标记为需要 OCR 或复核。
- 内容完整性核对以 PDF 提取结果为依据，不能证明来源文字层本身没有错误。图表及部分局部公式保留视觉区域；普通正文和可恢复表格尽量使用真实文本。
- 正文支持重排；密集表格和符号表保留独立字号，避免正文放大时列间挤压。小屏阅读密集图表仍可能需要放大。
- 部分窄屏标题、提示框的跨页细节仍需优化。不同 EPUB 阅读器的样式与字体支持可能不同，自动检查不等于所有阅读器的视觉验收。
- 找不到 PDF：检查输入路径，给含空格的路径加引号。
- `java` 无法识别：安装 Java 并配置 PATH，重新打开 PowerShell 后重试。
- 找不到 EPUBCheck 或提示 Java 类缺失：核对 `tools/epubcheck/epubcheck.jar` 和完整的 `lib` 目录。
- 出现字体兼容记录：查看 `.layout.json` 中的 `warnings`，再核对相关区域的实际显示。这些记录与 EPUBCheck 的格式警告分开统计。

本地 PDF、转换结果、虚拟环境和 EPUBCheck 工具目录通过 `.gitignore` 排除；新克隆环境需要自行安装依赖、准备输入文件和 EPUBCheck。
