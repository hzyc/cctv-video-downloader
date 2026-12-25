# cctv-video-downloader

从央视网（`tv.cctv.com`）单集页面批量下载视频并封装为 MP4 的 [WorkBuddy](https://www.workbuddy.cn/) Skill。

## 原理

单集页面提取 32 位 GUID → 调用央视视频信息接口取明文 HLS 地址 → ffmpeg 无损封装为 MP4。不重编码、不依赖第三方下载器。

```
页面 var guid = "6f853353bc414262b6a77fc673477462"
  → https://vdn.apps.cntv.cn/api/getHttpVideoInfo.do?pid=<guid>
  → manifest.hls_enc_url 主清单中选最高码率档（2000 = 1280x720，is_protected=0）
  → ffmpeg -i <hls_url> -c copy -bsf:a aac_adtstoasc -movflags +faststart out.mp4
```

**画质**：接口 `hls_url` 只返回 480×270（450 档），完整档位（450/850/1200/2000，最高 1280×720）在 `manifest.hls_enc_url`。脚本默认自动选最高档，可用 `--quality` 指定。实测 89 条 450 档（36.4 小时、6.91 GB）4 并发约 11 分钟，零失败。

## 安装

把本目录整体放到 WorkBuddy 用户级 skill 目录：

```
~/.workbuddy/skills/cctv-video-downloader/
```

需 Python 3（仅标准库）与 ffmpeg / ffprobe（默认查找 `D:/Tools/`，或从 PATH 查找）。

## 用法

一键（默认最高码率 1280×720）：

```bash
python "<SKILL>/scripts/cctv_dl.py" run "<清单.tsv>" --out "<输出目录>"
```

指定画质：`--quality auto|450|850|1200|2000|270p|360p|720p`（450 档约 450 kbps / 480×270；2000 档约 2 Mbps / 1280×720）。

分步：

```bash
python "<SKILL>/scripts/cctv_dl.py" probe "<清单.tsv>" --out probe.json
python "<SKILL>/scripts/cctv_dl.py" download probe.json --out "<输出目录>" --workers 4
python "<SKILL>/scripts/cctv_dl.py" verify probe.json --out "<输出目录>"
```

输入支持：单个 URL、`.txt`（每行 URL 或 `编号<TAB>标题<TAB>URL`）、`.tsv` / `.csv`（含 `URL` 列，可选 `编号` / `标题` / `栏目` / `分类` 列）。

输出按 `<输出目录>/<栏目>/<编号>_<标题>.mp4` 组织，附 `report.md` / `report.csv`。支持断点续跑（`_state.json`）与失败重试。

详见 `SKILL.md` 与 `references/api_reference.md`。

## 合规声明

本工具仅供技术研究与教学素材整理。央视网视频内容版权归中央广播电视总台及相关权利人所有，未经授权不得下载、传播或商用。使用者需自行遵守《中华人民共和国著作权法》及所在地法律法规，因使用本工具产生的法律责任由使用者自行承担。

## License

MIT — 详见 [LICENSE](LICENSE)。
