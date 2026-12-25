---
name: cctv-video-downloader
description: 从央视网（tv.cctv.com）单集页面批量下载视频并封装为 MP4。通过提取页面 32 位 GUID 调用视频信息接口获取明文 HLS 地址，再用 ffmpeg 无损封装。适用于用户提供央视节目链接清单、需要批量下载教学素材的场景。当用户要求下载央视视频、批量获取 CCTV 节目、或处理 tv.cctv.com 链接时使用。
agent_created: true
---

# 央视视频下载器

## 概述

把央视单集页面链接（或清单表格）批量转为本地 MP4。核心链路是「页面提取 32 位 GUID → 视频信息接口取明文 HLS → ffmpeg 流式封装」，不依赖第三方下载器，不需要重编码。

实测：89 条节目（36.4 小时、6.91 GB）4 并发约 11 分钟完成，零失败。

## 何时使用

- 用户给出一条或多条 `tv.cctv.com/.../VIDE....shtml` 链接，要求下载。
- 用户给出 TSV/CSV/文本清单（含标题、编号、栏目、URL），要求批量获取视频。
- 用户问如何下载央视节目，或想把下载流程脚本化。

不适用于央视影音 App 专有内容、直播回看、需要登录或 H5E 加密的流。

## 环境要求

- Python 3（仅标准库）。
- ffmpeg 与 ffprobe：默认查找 `D:/Tools/ffmpeg.exe`、`D:/Tools/ffprobe.exe`，否则从 PATH 查找；可用 `--ffmpeg` / `--ffprobe` 覆盖。
- 可访问 `tv.cctv.com` 与 `vdn.apps.cntv.cn`。

## 快速开始

脚本位于本 skill 的 `scripts/cctv_dl.py`。以下 `<SKILL>` 指该 skill 目录的绝对路径。

一键完成（探测 → 下载 → 校验，默认自动选最高码率 1280×720）：

```bash
python "<SKILL>/scripts/cctv_dl.py" run "<清单.tsv>" --out "<输出目录>"
```

指定画质档位（可选 `auto` / `450` / `850` / `1200` / `2000` / `270p` / `360p` / `720p`）：

```bash
python "<SKILL>/scripts/cctv_dl.py" run "<清单.tsv>" --out "<输出目录>" --quality 850
```

> 画质说明：接口 `hls_url` 只给 480×270（450 档），脚本默认改从 `manifest.hls_enc_url` 的多码率主清单选最高档 1280×720（2000 档）。若需小体积可显式 `--quality 450`。

小批量验证（先跑通再全量）：

```bash
python "<SKILL>/scripts/cctv_dl.py" run "<清单.tsv>" --out "<输出目录>" --only=cctv20250104c5
```

单条 URL 也可直接作为输入：

```bash
python "<SKILL>/scripts/cctv_dl.py" run "https://tv.cctv.com/2025/01/04/VIDEU4IY6Es0bU5KGCAudiUk250104.shtml" --out "<输出目录>"
```

## 分步流程

需要观察中间结果时拆开执行：

1. **探测**：`probe <输入> --out <工作目录>/probe.json --workers 8`
   - 输出每条的 GUID、接口标题、时长、`is_protected`、`hls_url`、错误原因。
   - 检查 `ok` 比例；`is_protected=1` 的条目不能直接下载，先报告用户。

2. **下载**：`download <工作目录>/probe.json --out <输出目录> --workers 4`
   - 支持 `--only=ID1,ID2` 小批量验证、`--retries 3`、`--timeout 1800`。
   - 每个视频先写 `.part.mp4`，成功后原子改名；`_state.json` 记录状态，可断点续跑。

3. **校验**：`verify <工作目录>/probe.json --out <输出目录>`
   - 用 ffprobe 核对实际时长与接口标称值，生成 `report.md` 和 `report.csv`。

## 输入格式

- `.tsv` / `.csv`：表头需含 `URL`（大小写不敏感）；可选 `编号`、`标题`、`栏目`、`分类`、`讲师` 列。缺编号时从 URL 的 `VIDE...` 提取。
- `.txt`：每行一个 URL，或 `编号<TAB>标题<TAB>URL`；`#` 开头为注释。
- 单个 URL 字符串。

输出结构：`<输出目录>/<栏目>/<编号>_<标题>.mp4`，文件名自动替换 Windows 非法字符。

## 处理原则

- 先探测再下载，不要跳过探测直接调 ffmpeg。URL 中的 `VIDE...` 不是接口 pid，必须用页面里的 32 位 GUID。
- 默认取最高码率档（720p）；`probe.json` 的 `hls_quality` 记录选中档位，`hls_url_orig` 保留原始 450 档地址便于回溯。
- 遇到 `is_protected=1` 或探测失败条目，保留记录并明确报告，不要静默丢弃。
- 清单标题与接口标题不一致时，以日期和主标题核对；清单带子标题后缀属正常情况，输出文件名保留清单标题。
- 素材仅限教学研究自用，不得分发或商用。

## 资源

- `scripts/cctv_dl.py`：探测、下载、校验、一键流程的完整 CLI 工具。
- `references/api_reference.md`：接口字段、关键坑、并发参数、ffmpeg 选项说明。排查解析失败或加密流时读取。
