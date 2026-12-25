# -*- coding: utf-8 -*-
"""央视网（tv.cctv.com）单集视频下载工具。

流程：页面提取 32 位 GUID -> 视频信息接口取明文 HLS -> ffmpeg 封装 MP4。

子命令：
  probe     URL 或清单 -> probe.json（解析 GUID 与流地址）
  download  probe.json -> MP4（并发、断点续跑、失败重试）
  verify    校验 MP4 时长/大小并生成报告
  run       probe + download + verify 一键完成

依赖：Python 3 标准库 + ffmpeg/ffprobe（默认 D:/Tools/ 或 PATH）。
"""
import argparse
import csv
import json
import os
import re
import subprocess
import sys
import threading
import time
import urllib.request
from concurrent.futures import ThreadPoolExecutor, as_completed
from urllib.parse import urljoin

GUID_RE = re.compile(r'var\s+guid\s*=\s*["\']([0-9a-fA-F]{32})["\']')
GUID_ANY_RE = re.compile(r'guid\s*[=:]\s*["\']([0-9a-fA-F]{32})["\']')
API = "https://vdn.apps.cntv.cn/api/getHttpVideoInfo.do?pid="
UA = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/126 Safari/537.36"}
BAD_CHARS = re.compile(r'[\\/:*?"<>|\r\n\t]')


def log(msg):
    print(msg, flush=True)


def find_bin(name):
    for p in (r"D:/Tools/%s.exe" % name, r"C:/Tools/%s.exe" % name):
        if os.path.exists(p):
            return p
    return name


def fetch(url, timeout=25, retries=3):
    last = None
    for i in range(retries):
        try:
            req = urllib.request.Request(url, headers=UA)
            with urllib.request.urlopen(req, timeout=timeout) as r:
                return r.read()
        except Exception as e:
            last = e
            time.sleep(0.6 * (i + 1))
    raise last


def safe_name(s, limit=90):
    s = BAD_CHARS.sub("_", str(s or "")).strip().strip(".")
    return s[:limit]


def parse_input(path):
    """支持单个 URL、.txt（每行 URL 或 TSV）、.tsv/.csv（含 URL 列）。"""
    if path.lower().startswith("http"):
        m = re.search(r'(VIDE[A-Za-z0-9]+)', path)
        code = m.group(1) if m else "video"
        return [{"编号": code, "标题": code, "分类": "", "讲师": "", "栏目": "未分类", "URL": path}]

    ext = os.path.splitext(path)[1].lower()
    if ext in (".tsv", ".csv"):
        delim = "\t" if ext == ".tsv" else ","
        with open(path, encoding="utf-8-sig", newline="") as f:
            rows = list(csv.DictReader(f, delimiter=delim))
        out = []
        for r in rows:
            r = {(k or "").strip(): (v or "").strip() for k, v in r.items()}
            url = next((v for k, v in r.items() if k.lower() == "url"), "")
            if not url.startswith("http"):
                continue
            out.append({
                "编号": r.get("编号") or re.search(r'(VIDE[A-Za-z0-9]+)', url).group(1),
                "标题": r.get("标题") or "",
                "分类": r.get("分类") or "",
                "讲师": r.get("讲师") or "",
                "栏目": r.get("栏目") or "未分类",
                "URL": url,
            })
        return out

    # .txt：每行一个 URL；或 "编号<TAB>标题<TAB>URL"
    out = []
    with open(path, encoding="utf-8-sig") as f:
        for line in f:
            line = line.strip()
            if not line or line.startswith("#") or not line.startswith("http"):
                if "\t" in line and "http" in line:
                    parts = [p.strip() for p in line.split("\t")]
                    url = next((p for p in parts if p.startswith("http")), "")
                    if not url:
                        continue
                    others = [p for p in parts if p != url]
                    code = others[0] if others else url
                    title = others[1] if len(others) > 1 else code
                    out.append({"编号": code, "标题": title, "分类": "", "讲师": "", "栏目": "未分类", "URL": url})
                continue
            m = re.search(r'(VIDE[A-Za-z0-9]+)', line)
            out.append({"编号": m.group(1) if m else "video", "标题": "", "分类": "",
                        "讲师": "", "栏目": "未分类", "URL": line})
    return out


QUALITY_ALIASES = {"270p": "450", "360p": "850", "720p": "2000"}


def pick_hls(d, quality="auto"):
    """从接口返回的 HLS 主清单中选择指定码率档位。

    关键坑：d['hls_url'] 指向网宿 CDN 的 main.m3u8，实测只列 450 档
    （480x270 / 460800 bps）；真正完整的多码率清单在
    manifest.hls_enc_url / manifest.hls_h5e_url（450/850/1200/2000，
    最高 1280x720）。is_protected=0 时 enc 流为明文，可直接 -c copy 封装。
    """
    target = QUALITY_ALIASES.get(str(quality).lower(), str(quality).lower())
    manifest = d.get("manifest") or {}
    master = manifest.get("hls_enc_url") or manifest.get("hls_h5e_url") or ""
    if master:
        try:
            txt = fetch(master, timeout=15).decode("utf-8", "ignore")
            items = re.findall(r"#EXT-X-STREAM-INF:([^\n]+)\n([^\n]+)", txt)
            variants = []
            for header, rel in items:
                rel = rel.strip()
                if not rel:
                    continue
                bw_m = re.search(r"BANDWIDTH=(\d+)", header)
                res_m = re.search(r"RESOLUTION=(\d+x\d+)", header)
                variants.append({
                    "bw": int(bw_m.group(1)) if bw_m else 0,
                    "res": res_m.group(1) if res_m else "",
                    "url": urljoin(master, rel),
                    "header": header.strip(),
                })
            if variants:
                if target in ("auto", "", "best", "max"):
                    chosen = max(variants, key=lambda x: x["bw"])
                else:
                    # 支持 450/850/1200/2000 等码率关键字（kbps*1000）
                    want = int(target) * 1000 if target.isdigit() else 0
                    exact = [v for v in variants if want and abs(v["bw"] - want) < 50000]
                    chosen = min(exact or variants, key=lambda v: abs(v["bw"] - want))
                return chosen["url"], chosen["header"], "manifest"
        except Exception:
            pass
    return d.get("hls_url", ""), "fallback:hls_url", "hls_url"


def probe_one(row, quality="auto"):
    rec = dict(row)
    rec.update({"guid": "", "api_title": "", "duration": 0.0,
                "is_protected": "", "hls_url": "", "hls_url_orig": "",
                "hls_quality": "", "hls_source": "", "manifest": {},
                "ok": False, "error": ""})
    try:
        html = fetch(row["URL"]).decode("utf-8", "ignore")
        m = GUID_RE.search(html) or GUID_ANY_RE.search(html)
        if not m:
            rec["error"] = "GUID_NOT_FOUND"
            return rec
        guid = m.group(1).lower()
        rec["guid"] = guid
        d = json.loads(fetch(API + guid).decode("utf-8", "ignore"))
        if d.get("ack") != "yes":
            rec["error"] = "API_" + str(d.get("status", "unknown"))
            return rec
        v = d.get("video", {})
        rec["api_title"] = d.get("title", "")
        rec["duration"] = float(v.get("totalLength") or 0)
        rec["is_protected"] = str(d.get("is_protected", "0"))
        rec["hls_url_orig"] = d.get("hls_url", "")
        rec["manifest"] = d.get("manifest", {})
        best, quality_info, source = pick_hls(d, quality)
        rec["hls_url"] = best
        rec["hls_quality"] = quality_info
        rec["hls_source"] = source
        rec["ok"] = bool(rec["hls_url"])
        if not rec["ok"]:
            rec["error"] = "NO_HLS_URL"
    except Exception as e:
        rec["error"] = type(e).__name__ + ": " + str(e)[:120]
    return rec


def cmd_probe(args):
    rows = parse_input(args.input)
    log("targets: %d" % len(rows))
    results = []
    with ThreadPoolExecutor(max_workers=args.workers) as ex:
        futs = [ex.submit(probe_one, r, args.quality) for r in rows]
        for i, f in enumerate(as_completed(futs), 1):
            rec = f.result()
            results.append(rec)
            q = re.search(r"RESOLUTION=(\d+x\d+)", rec.get("hls_quality", ""))
            log("[%d/%d] %s ok=%s protected=%s dur=%.0fs %s %s" %
                (i, len(rows), rec["编号"], rec["ok"], rec.get("is_protected", "?"),
                 rec.get("duration", 0), q.group(1) if q else "", rec["error"]))
    order = {r["编号"]: i for i, r in enumerate(rows)}
    results.sort(key=lambda r: order.get(r["编号"], 999))
    os.makedirs(os.path.dirname(os.path.abspath(args.out)), exist_ok=True)
    with open(args.out, "w", encoding="utf-8") as f:
        json.dump(results, f, ensure_ascii=False, indent=2)
    ok = [r for r in results if r["ok"]]
    log("DONE total=%d ok=%d protected=%d failed=%d -> %s" %
        (len(results), len(ok), sum(1 for r in ok if r.get("is_protected") == "1"),
         len(results) - len(ok), args.out))


def out_path(rec, outroot):
    col = safe_name(rec.get("栏目") or "未分类", 30)
    base = rec.get("编号") or rec.get("guid") or "video"
    title = rec.get("标题") or safe_name(rec.get("api_title", ""), 60)
    return os.path.join(outroot, col, safe_name(base + "_" + title, 100) + ".mp4")


def cmd_download(args):
    recs = json.load(open(args.probe, encoding="utf-8"))
    only = set(args.only.split(",")) if args.only else None
    if only:
        recs = [r for r in recs if r["编号"] in only]
    ffmpeg = args.ffmpeg or find_bin("ffmpeg")
    os.makedirs(args.out, exist_ok=True)
    logdir = os.path.join(args.out, "_logs")
    os.makedirs(logdir, exist_ok=True)
    state_path = os.path.join(args.out, "_state.json")
    lock = threading.Lock()
    state = {}
    if os.path.exists(state_path):
        try:
            state = json.load(open(state_path, encoding="utf-8"))
        except Exception:
            state = {}

    def save_state():
        with lock:
            tmp = state_path + ".tmp"
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(state, f, ensure_ascii=False, indent=2)
            os.replace(tmp, state_path)

    def one(rec):
        code = rec["编号"]
        path = out_path(rec, args.out)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        if os.path.exists(path) and os.path.getsize(path) > 1048576:
            return code, "skip", os.path.getsize(path), ""
        if not rec.get("ok") or not rec.get("hls_url"):
            return code, "failed", 0, "NO_HLS_URL:" + rec.get("error", "")
        if rec.get("is_protected") == "1":
            return code, "failed", 0, "PROTECTED_HLS: need decryptor"
        tmp = path[:-4] + ".part.mp4"
        logpath = os.path.join(logdir, code + ".log")
        cmd = [ffmpeg, "-y", "-loglevel", "warning", "-stats", "-i", rec["hls_url"],
               "-c", "copy", "-bsf:a", "aac_adtstoasc", "-movflags", "+faststart", tmp]
        last = ""
        for attempt in range(1, args.retries + 1):
            try:
                if os.path.exists(tmp):
                    os.remove(tmp)
                with open(logpath, "w", encoding="utf-8", errors="ignore") as lf:
                    p = subprocess.run(cmd, stdout=lf, stderr=subprocess.STDOUT, timeout=args.timeout)
                if p.returncode or not os.path.exists(tmp) or os.path.getsize(tmp) < 1048576:
                    raise RuntimeError("ffmpeg rc=%s" % p.returncode)
                os.replace(tmp, path)
                return code, "ok", os.path.getsize(path), ""
            except Exception as e:
                last = "%s (attempt %d): %s" % (type(e).__name__, attempt, str(e)[:120])
                time.sleep(2 * attempt)
        return code, "failed", 0, last

    log("targets=%d workers=%d ffmpeg=%s" % (len(recs), args.workers, ffmpeg))
    done = ok = skip = fail = 0
    with ThreadPoolExecutor(max_workers=args.workers) as ex:
        futs = [ex.submit(one, r) for r in recs]
        for f in as_completed(futs):
            code, status, size, err = f.result()
            state[code] = {"status": status, "size": size, "error": err,
                           "time": time.strftime("%Y-%m-%d %H:%M:%S")}
            done += 1
            ok += status == "ok"
            skip += status == "skip"
            fail += status == "failed"
            log("[%d/%d] %s %s %.1fMB %s" % (done, len(recs), code, status, size / 1048576, err[:90]))
            if done % 5 == 0:
                save_state()
    save_state()
    log("DONE total=%d ok=%d skip=%d failed=%d" % (done, ok, skip, fail))


def cmd_verify(args):
    recs = json.load(open(args.probe, encoding="utf-8"))
    ffprobe = args.ffprobe or find_bin("ffprobe")
    report = []
    for rec in recs:
        path = out_path(rec, args.out)
        duration, size = 0.0, 0
        if os.path.exists(path):
            try:
                p = subprocess.run([ffprobe, "-v", "error", "-show_entries",
                                    "format=duration,size", "-of", "default=nw=1:nk=1", path],
                                   capture_output=True, text=True, timeout=30)
                lines = [x.strip() for x in p.stdout.splitlines() if x.strip()]
                if len(lines) >= 2:
                    duration, size = float(lines[0]), int(lines[1])
            except Exception:
                pass
        expect = rec.get("duration", 0)
        status = "ok" if duration > 0 else "failed"
        if status == "ok" and expect and abs(duration - expect) > 5:
            status = "duration_mismatch"
        report.append({"编号": rec["编号"], "标题": rec.get("标题", ""),
                       "栏目": rec.get("栏目", ""), "URL": rec["URL"], "状态": status,
                       "画质": re.search(r"RESOLUTION=(\d+x\d+)", rec.get("hls_quality", "")).group(1)
                                if re.search(r"RESOLUTION=(\d+x\d+)", rec.get("hls_quality", "")) else "",
                       "时长秒": round(duration, 1), "期望秒": round(expect, 1),
                       "大小MB": round(size / 1048576, 1),
                       "输出路径": path if duration else ""})
    md = os.path.join(args.out, "report.md")
    csv_path = os.path.join(args.out, "report.csv")
    with open(csv_path, "w", encoding="utf-8-sig", newline="") as f:
        w = csv.DictWriter(f, fieldnames=list(report[0].keys()))
        w.writeheader()
        w.writerows(report)
    oks = [r for r in report if r["状态"] == "ok"]
    fails = [r for r in report if r["状态"] != "ok"]
    lines = ["# 央视视频下载核验报告", "",
             "- 总计：%d 条" % len(report), "- 成功：%d 条" % len(oks),
             "- 失败/异常：%d 条" % len(fails),
             "- 总时长：%.2f 小时" % (sum(r["时长秒"] for r in oks) / 3600),
             "- 总大小：%.2f GB" % (sum(r["大小MB"] for r in oks) / 1024),
             "- 输出目录：`%s`" % args.out, ""]
    if fails:
        lines += ["## 失败/异常清单", "", "| 编号 | 标题 | 状态 |", "|---|---|---|"]
        lines += ["| %s | %s | %s |" % (r["编号"], r["标题"], r["状态"]) for r in fails]
    with open(md, "w", encoding="utf-8") as f:
        f.write("\n".join(lines) + "\n")
    log("\n".join(lines))
    log("CSV: " + csv_path)


def cmd_run(args):
    probe_path = os.path.join(args.out, "probe.json")
    ns = argparse.Namespace(input=args.input, out=probe_path, workers=args.workers,
                            quality=args.quality)
    cmd_probe(ns)
    ns = argparse.Namespace(probe=probe_path, out=args.out, workers=args.workers,
                            ffmpeg=args.ffmpeg, retries=args.retries,
                            timeout=args.timeout, only=args.only)
    cmd_download(ns)
    ns = argparse.Namespace(probe=probe_path, out=args.out, ffprobe=args.ffprobe)
    cmd_verify(ns)


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)

    p = sub.add_parser("probe", help="URL/清单 -> probe.json")
    p.add_argument("input")
    p.add_argument("--out", default="probe.json")
    p.add_argument("--workers", type=int, default=8)
    p.add_argument("--quality", default="auto",
                   help="auto(默认最高 720p) / 450 / 850 / 1200 / 2000 / 270p / 360p / 720p")
    p.set_defaults(func=cmd_probe)

    p = sub.add_parser("download", help="probe.json -> MP4")
    p.add_argument("probe")
    p.add_argument("--out", required=True)
    p.add_argument("--workers", type=int, default=4)
    p.add_argument("--retries", type=int, default=3)
    p.add_argument("--timeout", type=int, default=1800)
    p.add_argument("--ffmpeg", default=None)
    p.add_argument("--only", default=None, help="逗号分隔的编号，小批量验证")
    p.set_defaults(func=cmd_download)

    p = sub.add_parser("verify", help="校验并生成报告")
    p.add_argument("probe")
    p.add_argument("--out", required=True)
    p.add_argument("--ffprobe", default=None)
    p.set_defaults(func=cmd_verify)

    p = sub.add_parser("run", help="probe + download + verify")
    p.add_argument("input")
    p.add_argument("--out", required=True)
    p.add_argument("--workers", type=int, default=4)
    p.add_argument("--retries", type=int, default=3)
    p.add_argument("--timeout", type=int, default=1800)
    p.add_argument("--ffmpeg", default=None)
    p.add_argument("--ffprobe", default=None)
    p.add_argument("--only", default=None)
    p.add_argument("--quality", default="auto",
                   help="auto(默认最高 720p) / 450 / 850 / 1200 / 2000 / 270p / 360p / 720p")
    p.set_defaults(func=cmd_run)

    args = ap.parse_args()
    args.func(args)


if __name__ == "__main__":
    main()
