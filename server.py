# -*- coding: utf-8 -*-
"""本地网页服务：搜索（仅元数据）+ 真实流量统计 + 下载JSON

接口：
  GET  /                页面（打开时不自动搜索，无默认关键词）
  POST /api/search      执行搜索，返回结果 + 本次消耗流量（字节）
  POST /api/download_json  把最近一次搜索的原始结果保存为 JSON（同 playlistpindao6.json 格式）
"""
import json
import mimetypes
import os
import re
import shutil
import threading
import webbrowser
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

import batch_task
import config
import counting_proxy
import downloader
import hot
import tiktok
import translate
import uploader
from search import search_and_filter, save_raw_json

PORT = 8090
INDEX_FILE = os.path.join(config.BASE_DIR, "index.html")
BATCH_PAGE_FILE = os.path.join(config.BASE_DIR, "batch_tasks.html")

_last_raw = []          # 最近一次 YouTube 搜索的原始条目（供下载JSON）
_last_kw = ""           # 最近一次搜索的关键词（用于 JSON 文件名）
_last_tiktok = []       # 最近一次 TikTok 搜索结果（供导出JSON）
_last_tiktok_kw = ""    # 最近一次 TikTok 搜索关键词
_lock = threading.Lock()

# ===================== 长操作进度状态 =====================
# active: 是否有操作进行中; op: 操作名; percent: 百分比(0-100); text: 阶段文字
# indet: True 表示不确定进度（动画条），percent 忽略
PROGRESS = {"active": False, "op": "", "percent": 0, "text": "", "indet": False}
_PROG_LOCK = threading.Lock()


def set_progress(active=False, op="", percent=0, text="", indet=False):
    global PROGRESS
    with _PROG_LOCK:
        PROGRESS = {"active": bool(active), "op": op,
                    "percent": int(percent) if not indet else 0,
                    "text": text, "indet": bool(indet)}


def get_progress():
    with _PROG_LOCK:
        return dict(PROGRESS)


# ===================== HTTP 处理 =====================
class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass                      # 静默访问日志

    def _send(self, code, body, ctype="application/json; charset=utf-8"):
        data = body if isinstance(body, bytes) else \
            json.dumps(body, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    # ---------- GET ----------
    def do_GET(self):
        path = urlparse(self.path).path
        if path == "/":
            with open(INDEX_FILE, "rb") as f:
                self._send(200, f.read(), "text/html; charset=utf-8")
        elif path == "/batch_tasks":
            try:
                with open(BATCH_PAGE_FILE, "rb") as f:
                    self._send(200, f.read(), "text/html; charset=utf-8")
            except OSError:
                self._send(404, {"ok": False, "error": "批次任务页面不存在"})
        elif path == "/api/batch/tasks":
            self._do_batch_tasks()
        elif path == "/api/batch/play":
            self._do_batch_play()
        elif path == "/api/batch/personas":
            self._send(200, {"ok": True, "personas": batch_task.list_personas()})
        elif path == "/api/tts/status":
            self._send(200, {"ok": True, **batch_task.get_tts_state()})
        elif path == "/api/regions":
            self._send(200, {"ok": True, "regions": [
                {"code": c, "name": n} for c, n in config.TREND_REGIONS]})
        elif path == "/api/download/list_json":
            self._send(200, {"ok": True, "files": downloader.list_json_files()})
        elif path == "/api/download/status":
            self._send(200, {"ok": True, **downloader.get_status()})
        elif path == "/api/progress":
            self._send(200, {"ok": True, **get_progress()})
        elif path == "/api/upload/status":
            self._send(200, {
                "ok": True,
                "platforms": [{"key": k, **v} for k, v in uploader.PLATFORMS.items()],
                "accounts": uploader.list_accounts(),
                "statuses": uploader.read_status(),
                "progress": uploader.get_progress(),
            })
        elif path == "/api/upload/progress":
            self._send(200, {"ok": True, **uploader.get_progress()})
        else:
            self._send(404, {"ok": False, "error": "页面不存在"})

    # ---------- POST ----------
    def do_POST(self):
        path = urlparse(self.path).path
        length = int(self.headers.get("Content-Length", 0) or 0)
        body = {}
        if length:
            try:
                body = json.loads(self.rfile.read(length) or b"{}")
            except Exception:
                body = {}
        if path == "/api/search":
            self._do_search(body)
        elif path == "/api/batch/start":
            err = batch_task.start_batch((body.get("kind") or "subtitle").strip())
            if err:
                self._send(400, {"ok": False, "error": err})
                return
            self._send(200, {"ok": True, **batch_task.get_state()})
        elif path == "/api/batch/update_settings":
            err = batch_task.update_settings(body.get("rows") or [])
            if err:
                self._send(400, {"ok": False, "error": err})
                return
            self._send(200, {"ok": True})
        elif path == "/api/batch/reset_dub":
            err = batch_task.reset_dub((body.get("video_file") or "").strip())
            if err:
                self._send(400, {"ok": False, "error": err})
                return
            self._send(200, {"ok": True})
        elif path == "/api/tts/start":
            err = batch_task.start_tts_service()
            if err:
                self._send(400, {"ok": False, "error": err})
                return
            self._send(200, {"ok": True, **batch_task.get_tts_state()})
        elif path == "/api/download_json":
            self._do_download_json()
        elif path == "/api/hot/cn":
            self._do_hot_cn(body)
        elif path == "/api/hot/global":
            self._do_hot_global(body)
        elif path == "/api/download/start":
            self._do_download_start(body)
        elif path == "/api/download/stop":
            downloader.stop_download()
            self._send(200, {"ok": True})
        elif path == "/api/tiktok/search":
            self._do_tiktok_search(body)
        elif path == "/api/tiktok/hot":
            self._do_tiktok_hot(body)
        elif path == "/api/tiktok/export_json":
            self._do_tiktok_export()
        elif path == "/api/upload/start":
            self._do_upload_start(body)
        else:
            self._send(404, {"ok": False, "error": "接口不存在"})

    # ---------- 搜索 ----------
    def _do_search(self, p):
        keyword = (p.get("keyword") or "").strip()
        channel = (p.get("channel") or "").strip()
        if not keyword and not channel:
            self._send(400, {"ok": False, "error": "请输入搜索关键词或频道"})
            return
        params = {
            "keyword": keyword,
            "channel": (p.get("channel") or "").strip(),
            "sort_by": p.get("sort_by") or "view_count",
            "time_range": p.get("time_range") or "",
            "min_views": int(p.get("min_views") or 0),
            "max_views": int(p.get("max_views") or 0),
            "min_likes": int(p.get("min_likes") or 0),
            "min_duration": int(p.get("min_duration") or 0),
            "max_duration": int(p.get("max_duration") or 0),
            "limit_count": int(p.get("limit_count") or 10),
            "fetch_max": int(p.get("fetch_max") or 50),
            "sort_hot": bool(p.get("sort_hot", True)),
            "try_detail": bool(p.get("try_detail", False)),
            "date_start": p.get("date_start") or "",
            "date_end": p.get("date_end") or "",
            "proxy": counting_proxy.get_proxy_url(),
        }
        counting_proxy.reset_count()
        set_progress(True, "search", 0, "正在开始搜索...")
        try:
            def _prog(pct, text):
                set_progress(True, "search", pct, text)
            results, raw = search_and_filter(params, progress_cb=_prog)
        except Exception as exc:
            print(f"搜索出错: {exc}")
            set_progress(False)
            self._send(500, {"ok": False, "error": f"搜索出错: {exc}"})
            return
        set_progress(True, "search", 100, "正在翻译标题...")
        # 翻译视频标题（计入流量）
        if results:
            titles = [v.get("title") or "" for v in results]
            tr = translate.translate_many(titles, counting_proxy.get_proxy_url())
            for v in results:
                v["title_zh"] = tr.get(v.get("title") or "", "") or ""
        traffic = counting_proxy.get_count()
        set_progress(False)

        global _last_raw, _last_kw
        with _lock:
            _last_raw = raw
            _last_kw = keyword or channel or "all"

        print(f"搜索完成: 共 {len(results)} 条，本次流量 "
              f"{traffic / 1024:.1f} KB")
        self._send(200, {
            "ok": True,
            "count": len(results),
            "traffic_bytes": traffic,
            "results": results,
        })

    # ---------- 下载JSON ----------
    def _do_download_json(self):
        with _lock:
            raw = list(_last_raw)
            kw = _last_kw
        if not raw:
            self._send(400, {"ok": False, "error": "还没有搜索结果，请先点击搜索"})
            return
        # 文件名带上搜索词（清理 Windows 非法字符）
        safe_kw = re.sub(r'[\\/:*?"<>|\r\n]+', "_", kw or "all").strip() or "all"
        if len(safe_kw) > 50:
            safe_kw = safe_kw[:50]
        fname = f"search_{safe_kw}_{datetime.now().strftime('%Y%m%d_%H%M%S')}.json"
        path = os.path.join(config.OUTPUT_DIR, fname)
        try:
            save_raw_json(raw, path)
        except Exception as exc:
            self._send(500, {"ok": False, "error": f"保存失败: {exc}"})
            return
        print(f"已下载JSON: {path} ({len(raw)} 条)")
        self._send(200, {"ok": True, "filename": fname, "path": path,
                         "count": len(raw)})

    # ---------- 批次任务（字幕/配音） ----------
    def _do_batch_tasks(self):
        tasks, warn = batch_task.read_tasks()
        self._send(200, {
            "ok": True,
            "tasks": tasks,
            "summary": batch_task.tasks_summary(tasks),
            "state": batch_task.get_state(),
            "tts": batch_task.get_tts_state(),
            "unregistered": batch_task.unregistered_files(),
            "warn": warn,
            "bat_files": {
                "subtitle": batch_task.BAT_SUBTITLE,
                "dubbing": batch_task.BAT_DUBBING,
            },
        })

    # ---------- 本地视频播放（支持 HTTP Range，可拖动进度条） ----------
    def _do_batch_play(self):
        qs = parse_qs(urlparse(self.path).query)
        name = (qs.get("name") or [""])[0].strip()
        kind = (qs.get("kind") or [""])[0].strip()
        if not name:
            self._send(400, {"ok": False, "error": "缺少视频文件名"})
            return
        # 只允许取 basename，防止路径穿越
        name = os.path.basename(name)
        if kind in ("sub", "dub"):
            # 字幕/配音成品：从归档目录（batch/output、history）查找
            path = batch_task.resolve_media(name, kind)
            if not path:
                self._send(404, {"ok": False, "error": "字幕/配音视频不存在"})
                return
        else:
            path = os.path.join(batch_task.INPUT_DIR, name)
            if not os.path.isfile(path):
                self._send(404, {"ok": False, "error": "视频文件不存在"})
                return
        self._serve_video(path)

    def _serve_video(self, path):
        size = os.path.getsize(path)
        ctype = mimetypes.guess_type(path)[0] or "application/octet-stream"
        range_hdr = self.headers.get("Range")

        if range_hdr:
            m = re.match(r"bytes=(\d*)-(\d*)$", range_hdr.strip())
            if not m:
                self.send_response(416)
                self.send_header("Content-Range", "bytes */%d" % size)
                self.end_headers()
                return
            if m.group(1):
                start = int(m.group(1))
                end = int(m.group(2)) if m.group(2) else size - 1
            else:                      # 后缀范围 bytes=-N
                suffix = int(m.group(2))
                start = max(0, size - suffix)
                end = size - 1
            if start >= size or start > end:
                self.send_response(416)
                self.send_header("Content-Range", "bytes */%d" % size)
                self.end_headers()
                return
            end = min(end, size - 1)
            length = end - start + 1
            self.send_response(206)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(length))
            self.send_header("Content-Range", "bytes %d-%d/%d" % (start, end, size))
            self.send_header("Accept-Ranges", "bytes")
            self.end_headers()
            with open(path, "rb") as f:
                f.seek(start)
                remaining = length
                while remaining > 0:
                    chunk = f.read(min(65536, remaining))
                    if not chunk:
                        break
                    self.wfile.write(chunk)
                    remaining -= len(chunk)
        else:
            self.send_response(200)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(size))
            self.send_header("Accept-Ranges", "bytes")
            self.end_headers()
            with open(path, "rb") as f:
                shutil.copyfileobj(f, self.wfile)

    # ---------- 热搜：国内 ----------
    def _do_hot_cn(self, p):
        platform = (p.get("platform") or "").strip()
        if platform not in hot.CN_SOURCES:
            self._send(400, {"ok": False, "error": "未知平台，可选: " +
                             ", ".join(hot.CN_SOURCES.keys())})
            return
        set_progress(True, "hot_cn", 0, "正在获取国内热搜...", indet=True)
        try:
            items = hot.get_cn_hot(platform)
        except Exception as exc:
            print(f"国内热搜出错: {exc}")
            set_progress(False)
            self._send(500, {"ok": False, "error": f"获取失败: {exc}"})
            return
        set_progress(False)
        self._send(200, {"ok": True, "platform": platform,
                         "name": hot.CN_SOURCES[platform][0],
                         "count": len(items), "traffic_bytes": 0,
                         "items": items})

    # ---------- 热搜：国外（Google Trends，走计数代理计入流量） ----------
    def _do_hot_global(self, p):
        geo = (p.get("geo") or "US").strip().upper()
        counting_proxy.reset_count()
        set_progress(True, "hot_global", 0, "正在获取 Google Trends 热搜...", indet=True)
        try:
            if geo in ("GLOBAL", "ALL"):
                items = hot.get_trends_hot_all(counting_proxy.get_proxy_url())
            else:
                items = hot.get_trends_hot(geo, counting_proxy.get_proxy_url())
        except Exception as exc:
            print(f"国外热搜出错: {exc}")
            set_progress(False)
            self._send(500, {"ok": False, "error": f"获取失败: {exc}"})
            return
        set_progress(True, "hot_global", 100, "正在翻译热搜...")
        # 翻译标题 + 描述（计入流量）
        texts = []
        for it in items:
            texts.append(it.get("title") or "")
            texts.append(it.get("desc") or "")
        tr = translate.translate_many(texts, counting_proxy.get_proxy_url())
        for it in items:
            it["title_zh"] = tr.get(it.get("title") or "", "") or ""
            it["desc_zh"] = tr.get(it.get("desc") or "", "") or ""
        traffic = counting_proxy.get_count()
        set_progress(False)
        print(f"国外热搜({geo})完成: {len(items)} 条，流量 {traffic / 1024:.1f} KB")
        self._send(200, {"ok": True, "geo": geo, "count": len(items),
                         "traffic_bytes": traffic, "items": items})

    # ---------- TikTok 搜索（关键词 / 按用户） ----------
    def _do_tiktok_search(self, p):
        keyword = (p.get("keyword") or "").strip()
        user = (p.get("user") or "").strip()
        if not keyword and not user:
            self._send(400, {"ok": False, "error": "请输入搜索关键词或用户"})
            return
        counting_proxy.reset_count()
        try:
            if user:
                set_progress(True, "tiktok_user", 0,
                             f"正在抓取用户 @{tiktok.resolve_username(user)} 的视频...",
                             indet=True)
                items = tiktok.user_posts(user, int(p.get("count") or 20),
                                          counting_proxy.get_proxy_url())
            else:
                set_progress(True, "tiktok_search", 0,
                             "正在搜索 TikTok...", indet=True)
                items = tiktok.search(
                    keyword,
                    int(p.get("count") or 10),
                    counting_proxy.get_proxy_url(),
                    sort_type=(p.get("sort") or "0"),
                    publish_time=(p.get("publish_time") or "0"),
                    region=(p.get("region") or "US").upper())
        except Exception as exc:
            print(f"TikTok搜索出错: {exc}")
            set_progress(False)
            self._send(500, {"ok": False, "error": f"搜索失败: {exc}"})
            return
        set_progress(True, "tiktok_search", 100, "正在翻译标题...")
        # 用户 + 关键词 → 本地过滤标题/描述
        if user and keyword:
            kws = [k.lower() for k in re.split(r"[，,]+", keyword) if k.strip()]
            before = len(items)
            items = [it for it in items
                     if any(k in it["title"].lower() for k in kws)]
            print(f"  用户视频内按关键词过滤: {before} → {len(items)} 条")
        min_views = int(p.get("min_views") or 0)
        if min_views > 0:
            items = [it for it in items if it["play_count"] >= min_views]
        # 翻译标题（计入流量）
        texts = [it["title"] for it in items]
        tr = translate.translate_many(texts, counting_proxy.get_proxy_url())
        for it in items:
            it["title_zh"] = tr.get(it["title"], "") or ""
        traffic = counting_proxy.get_count()
        set_progress(False)

        global _last_tiktok, _last_tiktok_kw
        with _lock:
            _last_tiktok = items
            _last_tiktok_kw = user or keyword
        print(f"TikTok搜索完成: {len(items)} 条，流量 {traffic / 1024:.1f} KB")
        self._send(200, {"ok": True, "count": len(items),
                         "traffic_bytes": traffic, "results": items})

    # ---------- TikTok 热搜 ----------
    def _do_tiktok_hot(self, p):
        region = (p.get("region") or "US").strip().upper()
        counting_proxy.reset_count()
        set_progress(True, "tiktok_hot", 0, "正在获取 TikTok 热搜...", indet=True)
        try:
            items = tiktok.hot(region, int(p.get("count") or 30),
                               counting_proxy.get_proxy_url())
        except Exception as exc:
            print(f"TikTok热搜出错: {exc}")
            set_progress(False)
            self._send(500, {"ok": False, "error": f"获取失败: {exc}"})
            return
        set_progress(True, "tiktok_hot", 100, "正在翻译热搜标题...")
        # 翻译标题（计入流量）
        texts = [it["title"] for it in items]
        tr = translate.translate_many(texts, counting_proxy.get_proxy_url())
        for it in items:
            it["title_zh"] = tr.get(it["title"], "") or ""
        traffic = counting_proxy.get_count()
        set_progress(False)

        global _last_tiktok, _last_tiktok_kw
        with _lock:
            _last_tiktok = items
            _last_tiktok_kw = f"hot_{region}"
        print(f"TikTok热搜({region})完成: {len(items)} 条，流量 {traffic / 1024:.1f} KB")
        self._send(200, {"ok": True, "region": region, "count": len(items),
                         "traffic_bytes": traffic, "items": items})

    # ---------- TikTok 导出 JSON（供下载） ----------
    def _do_tiktok_export(self):
        with _lock:
            items = list(_last_tiktok)
            kw = _last_tiktok_kw
        if not items:
            self._send(400, {"ok": False, "error": "还没有 TikTok 数据，请先搜索或查看热搜"})
            return
        # 标准化为下载器通用字段（url/title/id/channel）
        jobs = []
        for it in items:
            jobs.append({
                "url": it["url"],
                "title": it["title"] or f"tiktok_{it['id']}",
                "id": it["id"],
                "channel": it["author"],
                "view_count": it["play_count"],
                "like_count": it["like_count"],
                "duration": it["duration"],
                "thumbnail": it["cover"],
            })
        safe_kw = re.sub(r'[\\/:*?"<>|\r\n]+', "_", kw or "all").strip() or "all"
        if len(safe_kw) > 50:
            safe_kw = safe_kw[:50]
        fname = f"tiktok_{safe_kw}_{datetime.now().strftime('%Y%m%d_%H%M%S')}.json"
        path = os.path.join(config.OUTPUT_DIR, fname)
        try:
            with open(path, "w", encoding="utf-8") as f:
                json.dump(jobs, f, ensure_ascii=False, indent=2)
        except Exception as exc:
            self._send(500, {"ok": False, "error": f"保存失败: {exc}"})
            return
        print(f"已导出TikTok JSON: {path} ({len(jobs)} 条)")
        self._send(200, {"ok": True, "filename": fname, "path": path,
                         "count": len(jobs)})

    # ---------- 下载 ----------
    def _do_download_start(self, p):
        json_path = (p.get("json_path") or "").strip()
        cfg = {
            "json_path": json_path,
            "save_dir": (p.get("save_dir") or config.DOWNLOAD_SAVE_DIR).strip(),
            "proxy": (p.get("proxy") or config.PROXY).strip(),
            "quality": (p.get("quality") or config.DOWNLOAD_QUALITY).strip(),
            "wait_seconds": int(p.get("wait_seconds") or config.DOWNLOAD_WAIT),
            "cookie_mode": p.get("cookie_mode") or "file",
            "src_lang": (p.get("src_lang") or "en").strip(),
            "tgt_lang": (p.get("tgt_lang") or "zh").strip(),
            "dubbing": int(p.get("dubbing") or 1),
        }
        if cfg["wait_seconds"] < 0:
            cfg["wait_seconds"] = 0
        err = downloader.start_download(cfg)
        if err:
            self._send(400, {"ok": False, "error": err})
            return
        print(f"下载任务已启动: {json_path} -> {cfg['save_dir']}")
        self._send(200, {"ok": True, **downloader.get_status()})

    # ---------- 多平台上传 ----------
    def _do_upload_start(self, p):
        video_file = (p.get("video_file") or "").strip()
        kind = (p.get("kind") or "").strip()
        if kind not in ("sub", "dub"):
            self._send(400, {"ok": False, "error": "未知的上传类型: %s" % kind})
            return
        file_path = batch_task.resolve_media(video_file, kind)
        if not file_path:
            self._send(400, {"ok": False, "error": "找不到成品视频（%s）" % (
                "output_sub.mp4" if kind == "sub" else "output_dub.mp4")})
            return
        title = (p.get("title") or "").strip()
        if not title:
            self._send(400, {"ok": False, "error": "请填写标题"})
            return
        job = {
            "video_file": video_file,
            "kind": kind,
            "file": file_path,
            "title": title,
            "desc": (p.get("desc") or "").strip(),
            "tags": [t.strip() for t in (p.get("tags") or "").split(",") if t.strip()],
            "schedule": (p.get("schedule") or "").strip(),
            "headless": bool(p.get("headless", True)),
            "tid": str(p.get("tid") or "214"),
            "platforms": p.get("platforms") or [],
        }
        err = uploader.start_upload(job)
        if err:
            self._send(400, {"ok": False, "error": err})
            return
        names = ", ".join(x.get("platform") or "?" for x in job["platforms"])
        print(f"上传任务已启动: {video_file} ({kind}) -> {names}")
        self._send(200, {"ok": True, **uploader.get_progress()})


def main():
    os.makedirs(config.OUTPUT_DIR, exist_ok=True)
    proxy_url = counting_proxy.start(config.PROXY)
    server = ThreadingHTTPServer(("127.0.0.1", PORT), Handler)
    url = f"http://127.0.0.1:{PORT}"
    print("=" * 56)
    print("  yt_search_tool v2 - YouTube 视频搜索（网页版）")
    print(f"  页面地址:  {url}")
    print(f"  计数代理:  {proxy_url}  ->  {config.PROXY or '(直连)'}")
    print("  打开页面后输入关键词，点击「搜索」才会执行")
    print("  关闭本窗口或按 Ctrl+C 退出")
    print("=" * 56)
    try:
        webbrowser.open(url)
    except Exception:
        pass
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\n已停止服务")


if __name__ == "__main__":
    main()
