# 央视视频接口参考（2026-11-30 实测）

## 1. 单集页面 -> GUID

页面：`https://tv.cctv.com/YYYY/MM/DD/VIDE....shtml`

HTML 内嵌 JS 变量：

```js
var guid = "6f853353bc414262b6a77fc673477462";
```

正则：`var\s+guid\s*=\s*["']([0-9a-fA-F]{32})["']`

**关键坑**：URL 中的 `VIDE...` 字符串不是接口 pid。直接用它请求接口会返回
`{"ack":"no","status":"004","tip_msg":"该视频不存在，请观看其他视频"}`。
必须从页面提取 32 位十六进制 GUID。

## 2. 视频信息接口

```
https://vdn.apps.cntv.cn/api/getHttpVideoInfo.do?pid=<32位GUID>
```

关键返回字段：

| 字段 | 含义 | 用途 |
|---|---|---|
| `ack` | `yes` / `no` | 成功判定 |
| `title` | 央视原标题 | 核对清单标题 |
| `is_protected` | `0` 明文 / `1` 加密 | 决定是否可直接下载 |
| `hls_url` | 明文 m3u8 地址 | 直接交给 ffmpeg |
| `video.totalLength` | 总时长（秒） | 校验下载完整性 |
| `manifest.hls_h5e_url` | H5E 加密流 | `is_protected=1` 时才需要，需专用解密器 |

实测 2025–2026 年《道德观察》《法律讲堂》《心理访谈》共 89 条，`is_protected` 全部为 `0`，
`hls_url` 均可用。不能假设所有央视节目都如此；遇到 `is_protected=1` 应先报告，不要盲下。

## 3. ffmpeg 封装

```bash
ffmpeg -y -i "<hls_url>" -c copy -bsf:a aac_adtstoasc -movflags +faststart out.mp4
```

- `-c copy` 不重编码，速度快。
- `aac_adtstoasc` 把 ADTS AAC 转成 MP4 容器需要的 ASC 头；缺失会导致部分播放器无声。
- `-movflags +faststart` 便于在线预览。
- ffmpeg 可能输出 `mime type is not rfc8216 compliant` 警告，可忽略，不影响结果。

## 4. 批量下载经验

- 4 并发稳定；89 条（36.4 小时素材、6.91 GB）耗时约 11 分钟。
- 单条先写 `.part.mp4`，完成后原子改名，避免中断留下半截文件被误判为成功。
- `state.json` 记录每条状态；已有大于 1 MB 的目标文件直接跳过，支持断点续跑。
- 单条超时设 1800 秒、失败重试 3 次，足以覆盖临时 CDN 抖动。
- 校验用 ffprobe 读实际时长，与接口 `totalLength` 相差超过 5 秒即标记 `duration_mismatch`。

## 5. 标题差异

用户清单标题常带子标题后缀，例如：

- 清单：`不忘，你的名字-李清学`
- 接口：`《道德观察(日播版)》 20250404 不忘，你的名字`

日期与主标题一致即视为同一节目，不是错配。输出文件名使用清单标题，便于与课件编号对应。

## 6. 不推荐的路线

`CCTVVideoDownloader` 开源项目自带 `cctv-dl` CLI，但实测：

- GitHub release 直链在本机返回 502；
- `ghproxy.net` 镜像可达但仅约 40 KB/s，29 MB 包需 10 分钟以上；
- 89 条均无加密，CLI 的 H5E 解密能力用不上。

优先使用本 skill 的直取 HLS 方案。仅当遇到 `is_protected=1` 时才考虑解密工具。

## 7. 合规边界

仅用于教学研究素材整理。不得分发、传播或商用央视节目内容。
