# -*- coding: utf-8 -*-
"""搜索 + 筛选 + 导出 JSON：核心逻辑（v2：参数由页面传入）

设计说明（参考 test1_pingdao.py 的 --flat-playlist 方案）：
1. 默认用"快速模式"（flat-playlist）抓取搜索结果页自带的数据：
   标题 / ID / 播放量 / 时长 / 频道 —— 稳定可靠，不会被 YouTube 拦截，且绝不下载视频文件。
2. 当页面勾选"精确日期"或"最低点赞"时，启用"详情补抓"：
   逐个尽力获取 upload_date / like_count（可能被 YouTube 拦截，失败则跳过并提示）。
3. search_and_filter() 返回 (展示用精简列表, 原始 flat 条目列表)，
   原始条目用于"下载JSON"（与 playlistpindao6.json 同款格式）。
"""
import os
import sys
import json
import re
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
from urllib.parse import quote

# ---- 让脚本在任意 Python 环境下都能找到 WinPython 内置的 yt_dlp ----
_WP_SITE = os.path.join(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
    "VideoLingo", "WPy64-31001", "python-3.10.0.amd64", "Lib", "site-packages")
try:
    import yt_dlp
except ImportError:
    sys.path.insert(0, _WP_SITE)
    import yt_dlp

import config

# 搜索结果页 sp 排序参数
SORT_PARAMS = {
    "relevance": "",          # 默认（相关度）
    "upload_date": "CAI%3D",  # 上传日期
    "view_count": "CAM%3D",   # 查看次数
    "rating": "CAE%3D",       # 评分
}
# 搜索结果页 sp 时间预设参数（YouTube 原生筛选，快速模式下即可用）
TIME_SP_PARAMS = {
    "": "",
    "hour": "EgQIBBAB",    # 最近1小时
    "today": "EgQIBhAB",   # 最近24小时
    "week": "EgQIAxAB",    # 最近一周
    "month": "EgQIBxAB",   # 最近一个月
    "year": "EgQICRAB",    # 最近一年
}


def resolve_date(value, default_days=365):
    """把日期字符串解析为 YYYYMMDD；空返回 None；'auto' 返回 N 天前"""
    if not value:
        return None
    if str(value).strip().lower() == "auto":
        return (datetime.now() - timedelta(days=default_days)).strftime("%Y%m%d")
    return str(value).strip()


def build_search_url(keyword, sort_by, time_range):
    """构造 YouTube 搜索 URL（sp 参数：排序和时间预设互斥，时间预设优先）"""
    base = "https://www.youtube.com/results?search_query=" + quote(keyword)
    sp = TIME_SP_PARAMS.get(time_range, "") or SORT_PARAMS.get(sort_by, "")
    return base + (("&sp=" + sp) if sp else "")


def resolve_channel_url(ch):
    """把用户输入的频道解析为「视频列表 URL」：
    - 完整链接: https://www.youtube.com/@xxx 或 /channel/UCxxx → 补 /videos
    - @频道名 / 频道名: 拼 https://www.youtube.com/@频道名/videos（handle 需为合法格式）
    无法识别时抛 ValueError 提示用户粘贴完整链接。
    """
    ch = (ch or "").strip()
    if not ch:
        return ""
    if "youtube.com" in ch or "youtu.be" in ch:
        url = ch.split("?")[0].rstrip("/")
        if not url.endswith(("/videos", "/featured", "/shorts", "/streams")):
            url += "/videos"
        return url
    handle = ch[1:] if ch.startswith("@") else ch
    if re.fullmatch(r"[\w.\-]{3,30}", handle):
        return f"https://www.youtube.com/@{handle}/videos"
    raise ValueError("无法识别频道，请粘贴完整的频道链接"
                     "（如 https://www.youtube.com/@频道名）")


def _make_match_filter(min_duration, max_duration):
    """构造抓取阶段的快速过滤（仅限时长，节省流量）"""
    def _match(info, **kwargs):
        duration = info.get("duration") or 0
        if max_duration and duration and duration > max_duration:
            return "视频过长"
        if min_duration and duration and duration < min_duration:
            return "视频过短"
        return None
    return _match


def _cookie_file():
    """复制 cookie 到输出目录的临时文件后返回其路径。

    yt-dlp 退出时会写回 cookiefile，直接指向用户原始文件可能因
    权限/占用报 Permission denied，且会污染原文件。改用副本最稳妥。
    """
    src = config.COOKIES_FILE
    if not src or not os.path.exists(src):
        return None
    try:
        os.makedirs(config.OUTPUT_DIR, exist_ok=True)
        dst = os.path.join(config.OUTPUT_DIR, "_cookies_tmp.txt")
        with open(src, "r", encoding="utf-8") as f_in, \
                open(dst, "w", encoding="utf-8") as f_out:
            f_out.write(f_in.read())
        return dst
    except Exception:
        return None


def base_opts(flat=True, fetch_max=50, min_duration=0, max_duration=0, proxy="",
              channel_mode=False):
    opts = {
        "quiet": True,
        "no_warnings": True,
        "proxy": proxy or config.PROXY or None,
        "ignoreerrors": True,
    }
    if channel_mode:
        # 频道模式：YouTube 频道页需要浏览器 cookie 跳过登录墙/验证（已验证有效）
        opts["cookiesfrombrowser"] = ("firefox",)
        opts["extractor_args"] = {"youtubetab": ["skip=authcheck"]}
    else:
        opts["cookiefile"] = _cookie_file()
    if flat:
        opts["extract_flat"] = "in_playlist"
        opts["playlist_items"] = f"1:{fetch_max}"
        opts["match_filter"] = _make_match_filter(min_duration, max_duration)
        opts["noplaylist"] = True
    return opts


def fetch_flat_entries(keywords, sort_by, time_range, fetch_max,
                       min_duration, max_duration, proxy="", progress_cb=None,
                       channel_url=""):
    """快速模式：抓取搜索结果页（或频道视频列表页）自带数据"""
    results, seen = [], set()
    if channel_url:                    # 频道模式：只抓一个列表 URL
        items = [(None, channel_url)]
    else:
        items = [(k, build_search_url(k, sort_by, time_range))
                 for k in keywords]
    total = len(items) * fetch_max
    # 频道模式仅对 YouTube 频道页启用浏览器 cookie（TikTok 用户页保持 cookiefile）
    channel_mode = bool(channel_url) and "youtube.com" in channel_url
    for keyword, url in items:
        label = keyword or "频道全部视频"
        print(f"正在搜索: {label}  (排序: {sort_by}"
              f"{', 时间: ' + time_range if time_range else ''})")
        if progress_cb:
            progress_cb(0, f"正在抓取: {label}")
        with yt_dlp.YoutubeDL(base_opts(flat=True, fetch_max=fetch_max,
                                        min_duration=min_duration,
                                        max_duration=max_duration,
                                        proxy=proxy,
                                        channel_mode=channel_mode)) as ydl:
            info = None
            for attempt in range(1, 4):          # 网络异常自动重试
                try:
                    info = ydl.extract_info(url, download=False)
                    break
                except Exception as exc:
                    if attempt == 3:
                        print(f"  搜索失败: {exc}")
                    else:
                        print(f"  网络异常({exc})，{attempt}/3 重试中...")
                        time.sleep(2)
        if not isinstance(info, dict):
            continue
        entries = info.get("entries") or []
        for e in entries:
            if not isinstance(e, dict) or not e.get("id"):
                continue
            if e.get("_type") == "playlist":
                continue
            if e["id"] in seen:          # 多个关键词搜索结果去重
                continue
            seen.add(e["id"])
            e["_keyword"] = keyword or "channel"
            results.append(e)
        print(f"  已抓取 {len(results)} 条（累计）")
        if progress_cb:
            pct = min(100, int(len(results) / total * 100)) if total else 0
            progress_cb(pct, f"已抓取 {len(results)} 条")
    return results


def fetch_details(entries, try_detail, date_start, date_end,
                  min_likes, limit_count, proxy=""):
    """详情补抓：尽力获取 upload_date / like_count（失败则保持原数据）"""
    need = try_detail and (date_start or date_end or min_likes)
    if not need or not entries:
        return
    targets = entries[: max(limit_count * 3, 10)]
    print(f"正在尽力获取 {len(targets)} 个视频的上传日期/点赞数"
          f"（可能被 YouTube 拦截，失败将跳过）...")

    def work(e):
        try:
            with yt_dlp.YoutubeDL(base_opts(flat=False, proxy=proxy)) as ydl:
                d = ydl.extract_info(e.get("url") or e.get("webpage_url"),
                                     download=False)
            if isinstance(d, dict):
                if d.get("upload_date"):
                    e["upload_date"] = d["upload_date"]
                e["like_count"] = d.get("like_count") or 0
        except Exception:
            pass
        return e

    with ThreadPoolExecutor(max_workers=4) as pool:
        list(pool.map(work, targets))


def apply_filters(entries, min_views, max_views, min_likes, min_duration,
                  max_duration, date_start, date_end, sort_hot, limit_count):
    """播放量 / 点赞（热度）/ 时长 / 日期 筛选"""
    filtered = []
    for e in entries:
        vc = e.get("view_count") or 0
        lk = e.get("like_count") or 0
        dur = e.get("duration") or 0
        if min_views and vc < min_views:
            continue
        if max_views and vc > max_views:
            continue
        if min_likes and lk < min_likes:
            continue
        if min_duration and dur < min_duration:
            continue
        if max_duration and dur > max_duration:
            continue
        filtered.append(e)

    # 精确日期范围筛选（依赖详情补抓的数据）
    if date_start or date_end:
        kept, no_date = [], 0
        for e in filtered:
            d = e.get("upload_date") or ""
            if not d:
                no_date += 1
                continue
            if date_start and d < date_start:
                continue
            if date_end and d > date_end:
                continue
            kept.append(e)
        if no_date:
            print(f"  提示: {no_date} 条视频无法获取上传日期"
                  f"（可能被 YouTube 拦截），已按日期筛选跳过")
        filtered = kept

    # 热度排序：按播放量从高到低
    if sort_hot:
        filtered.sort(key=lambda x: (x.get("view_count") or 0), reverse=True)

    # 截取数量
    if limit_count:
        filtered = filtered[: limit_count]
    return filtered


def clean_entry(e):
    """提取关键字段，用于页面展示"""
    vid = e.get("id") or ""
    return {
        "id": vid,
        "title": e.get("title") or "(无标题)",
        "url": e.get("webpage_url") or f"https://www.youtube.com/watch?v={vid}",
        "thumbnail": e.get("thumbnail")
                     or f"https://i.ytimg.com/vi/{vid}/hqdefault.jpg",
        "channel": e.get("channel") or e.get("uploader") or "",
        "upload_date": e.get("upload_date") or "",
        "duration": e.get("duration") or 0,
        "view_count": e.get("view_count") or 0,
        "like_count": e.get("like_count") or 0,
        "description": (e.get("description") or "")[:200],
    }


def search_and_filter(params, progress_cb=None):
    """执行搜索，应用全部筛选条件。

    返回 (展示用列表, 原始条目列表)；原始条目用于下载 JSON（同 playlistpindao6.json 格式）。
    """
    keyword = (params.get("keyword") or "").strip()
    channel = (params.get("channel") or "").strip()
    keywords = [k.strip() for k in re.split(r"[，,]+", keyword) if k.strip()]
    if not keywords and not channel:
        raise ValueError("请填写搜索关键词或频道")

    sort_by = params.get("sort_by", "relevance")
    time_range = params.get("time_range", "")
    fetch_max = int(params.get("fetch_max") or 50)
    limit_count = int(params.get("limit_count") or 10)
    min_views = int(params.get("min_views") or 0)
    max_views = int(params.get("max_views") or 0)
    min_likes = int(params.get("min_likes") or 0)
    min_duration = int(params.get("min_duration") or 0)
    max_duration = int(params.get("max_duration") or 0)
    sort_hot = bool(params.get("sort_hot", True))
    try_detail = bool(params.get("try_detail", False))
    proxy = params.get("proxy") or ""
    date_start = resolve_date(params.get("date_start", ""))
    date_end = resolve_date(params.get("date_end", ""))

    channel_url = resolve_channel_url(channel) if channel else ""
    entries = fetch_flat_entries(keywords, sort_by, time_range, fetch_max,
                                 min_duration, max_duration, proxy,
                                 progress_cb=progress_cb,
                                 channel_url=channel_url)
    if not entries:
        print("没有抓到任何搜索结果")
        return [], []

    # 频道模式下 flat 条目通常不带频道名，从频道 URL 提取补上（用于卡片展示）
    if channel_url:
        m = re.search(r"@([\w.\-]+)", channel_url)
        if m:
            for e in entries:
                if not (e.get("channel") or e.get("uploader")):
                    e["channel"] = m.group(1)

    # 频道 + 关键词 → 本地过滤（标题/描述包含任一关键词）
    if channel and keywords:
        kws = [k.lower() for k in keywords]
        before = len(entries)
        entries = [e for e in entries
                   if any(k in (e.get("title") or "").lower()
                          or k in (e.get("description") or "").lower()
                          for k in kws)]
        print(f"  频道内按关键词过滤: {before} → {len(entries)} 条")

    if progress_cb:
        progress_cb(90, "正在筛选与排序...")
    fetch_details(entries, try_detail, date_start, date_end,
                  min_likes, limit_count, proxy)
    filtered = apply_filters(entries, min_views, max_views, min_likes,
                             min_duration, max_duration, date_start, date_end,
                             sort_hot, limit_count)

    if (date_start or date_end) and not try_detail:
        print("  注意: 精确日期筛选需要勾选'尽力获取日期/点赞'")
    if min_likes and not try_detail:
        print("  注意: 点赞（热度）筛选需要勾选'尽力获取日期/点赞'")

    return [clean_entry(e) for e in filtered], filtered


def save_json(videos, path):
    """保存为格式化 JSON（中文正常显示）"""
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        json.dump(videos, f, ensure_ascii=False, indent=2)


def save_raw_json(raw_entries, path):
    """按 yt-dlp 原始 flat 格式保存（与 playlistpindao6.json 同款）"""
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        json.dump(raw_entries, f, ensure_ascii=False, indent=2, default=str)
