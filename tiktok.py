# -*- coding: utf-8 -*-
"""TikTok 数据抓取：TikWM 免费接口（关键词搜索 + 地区热门）

- 搜索:  https://www.tikwm.com/api/feed/search?keywords=..&count=..&region=..
- 热门:  https://www.tikwm.com/api/feed/list?region=US&count=..
- 无需注册/密钥；带 UA 头，走计数代理统计流量（TikWM 本身免费）
"""
import requests

API = "https://www.tikwm.com/api"
HEADERS = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                         "AppleWebKit/537.36 (KHTML, like Gecko) "
                         "Chrome/125.0.0.0 Safari/537.36"}

# TikWM 支持的主要地区（代码, 显示名）
REGIONS = [
    ("US", "美国"), ("JP", "日本"), ("KR", "韩国"), ("GB", "英国"),
    ("DE", "德国"), ("FR", "法国"), ("CA", "加拿大"), ("AU", "澳大利亚"),
    ("IN", "印度"), ("MX", "墨西哥"), ("BR", "巴西"), ("ID", "印尼"),
]

# 搜索排序 / 发布时间选项（value, 显示名）
SORT_TYPES = [("0", "综合"), ("1", "最多点赞"), ("2", "最新")]
PUBLISH_TIMES = [("0", "不限"), ("1", "24小时内"), ("7", "一周内")]


def _get(url, proxy, params):
    proxies = {"http": proxy, "https": proxy} if proxy else None
    resp = requests.get(url, params=params, headers=HEADERS,
                        proxies=proxies, timeout=30)
    data = resp.json()
    if data.get("code") != 0:
        raise RuntimeError(data.get("msg") or f"TikWM 接口错误 code={data.get('code')}")
    return data


def _norm(v, rank):
    """把 TikWM 返回的单条视频标准化为统一字段"""
    author = v.get("author") or {}
    vid = str(v.get("video_id") or "")
    uid = author.get("unique_id") or ""
    return {
        "rank": rank,
        "id": vid,
        "title": v.get("title") or "",
        "url": f"https://www.tiktok.com/@{uid}/video/{vid}" if uid and vid else "",
        "author": author.get("nickname") or uid,
        "author_id": uid,
        "cover": v.get("cover") or v.get("origin_cover") or "",
        "avatar": author.get("avatar") or author.get("avatarThumb") or "",
        "duration": int(v.get("duration") or 0),
        "play_count": int(v.get("play_count") or 0),
        "like_count": int(v.get("digg_count") or 0),
        "comment_count": int(v.get("comment_count") or 0),
        "share_count": int(v.get("share_count") or 0),
        "region": v.get("region") or "",
        "music": (v.get("music_info") or {}).get("title") or "",
        "create_time": int(v.get("create_time") or 0),
    }


def search(keywords, count, proxy, sort_type="0", publish_time="0", region="US"):
    """关键词搜索视频，返回标准化条目列表"""
    params = {
        "keywords": keywords,
        "count": max(1, min(int(count) or 10, 50)),
        "sort_type": str(sort_type) or "0",
        "publish_time": str(publish_time) or "0",
    }
    if region:
        params["region"] = region
    data = _get(f"{API}/feed/search", proxy, params)
    videos = (data.get("data") or {}).get("videos") or []
    return [_norm(v, i) for i, v in enumerate(videos, 1)]


def hot(region, count, proxy):
    """地区热门视频，返回标准化条目列表"""
    params = {"region": region or "US",
              "count": max(1, min(int(count) or 30, 50))}
    data = _get(f"{API}/feed/list", proxy, params)
    raw = data.get("data")
    videos = raw if isinstance(raw, list) else (raw or {}).get("videos") or []
    return [_norm(v, i) for i, v in enumerate(videos, 1)]


def resolve_username(user):
    """把用户输入解析为 unique_id：支持 用户名 / @用户名 / 主页URL"""
    u = (user or "").strip().lstrip("@")
    if "tiktok.com" in u:                  # https://www.tiktok.com/@xxx 或 /@xxx/...
        u = u.split("tiktok.com", 1)[1].lstrip("/")
        u = u.split("/")[0].lstrip("@")
    return u.strip()


def user_posts(user, count, proxy):
    """按用户抓取视频（yt-dlp tiktok:user 提取器，flat 模式）

    TikWM 的 /user/posts 接口不稳定（常被 Cloudflare 拦），改用 yt-dlp。
    flat 模式不返回封面，卡片封面将显示占位图。
    """
    unique_id = resolve_username(user)
    if not unique_id:
        raise ValueError("无效的用户名/主页")
    from search import fetch_flat_entries       # 复用 yt-dlp flat 抓取（支持任意列表 URL）
    url = f"https://www.tiktok.com/@{unique_id}"
    entries = fetch_flat_entries([], "", "", int(count) or 20, 0, 0, proxy,
                                 channel_url=url)
    items = []
    for i, e in enumerate(entries, 1):
        vid = str(e.get("id") or "")
        items.append({
            "rank": i,
            "id": vid,
            "title": e.get("title") or "",
            "url": f"https://www.tiktok.com/@{unique_id}/video/{vid}" if vid else "",
            "author": e.get("uploader") or unique_id,
            "author_id": unique_id,
            "cover": "",
            "avatar": "",
            "duration": int(e.get("duration") or 0),
            "play_count": int(e.get("view_count") or 0),
            "like_count": int(e.get("like_count") or 0),
            "comment_count": int(e.get("comment_count") or 0),
            "share_count": 0,
            "region": "",
            "music": "",
            "create_time": 0,
        })
    return items
