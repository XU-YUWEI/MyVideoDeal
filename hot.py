# -*- coding: utf-8 -*-
"""热搜数据源：国内（百度/B站/头条，直连）+ 国外（Google Trends RSS，走计数代理）

所有源统一返回列表，元素格式：
  {"rank": 1, "title": "...", "heat": "...", "url": "..."}
heat 为展示用字符串（数字热度或 "100K+" 之类）。
"""
import json
import re
import urllib.request
from concurrent.futures import ThreadPoolExecutor

import config

UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/120.0 Safari/537.36")


def _fetch(url, proxy=None, timeout=15, headers=None):
    """GET 请求；proxy 非空则经该代理转发（如计数代理）"""
    h = {"User-Agent": UA}
    if headers:
        h.update(headers)
    handler = urllib.request.ProxyHandler({"http": proxy, "https": proxy}) if proxy \
        else urllib.request.ProxyHandler({})
    opener = urllib.request.build_opener(handler)
    req = urllib.request.Request(url, headers=h)
    with opener.open(req, timeout=timeout) as r:
        return r.read()


# ===================== 国内：直连 =====================

def get_baidu_hot():
    """百度实时热榜（52 条，首尾可能有重复词，去重）"""
    html = _fetch("https://top.baidu.com/board?tab=realtime").decode("utf-8", "ignore")
    words = re.findall(r'"word":"(.*?)"', html)
    hots = re.findall(r'"hotScore":"?(\d+)"?', html)
    urls = re.findall(r'"url":"(.*?)"', html)
    items, seen = [], set()
    for i, w in enumerate(words):
        if w in seen:
            continue
        seen.add(w)
        items.append({
            "rank": len(items) + 1,
            "title": w,
            "heat": hots[i] if i < len(hots) else "",
            "url": urls[i] if i < len(urls) else "",
        })
    return items


def get_bilibili_hot():
    """B站全站热榜（播放量作热度）；带随机匿名 buvid3 cookie 绕过接口风控"""
    import random
    buvid3 = "".join(random.choice("0123456789ABCDEF") for _ in range(32))
    raw = _fetch("https://api.bilibili.com/x/web-interface/ranking/v2?rid=0&type=all",
                 headers={"Cookie": f"buvid3={buvid3}",
                          "Referer": "https://www.bilibili.com/"})
    d = json.loads(raw.decode("utf-8"))
    items = []
    for i, it in enumerate(d["data"]["list"][:50]):
        s = it.get("stat", {})
        items.append({
            "rank": i + 1,
            "title": it.get("title", ""),
            "heat": str(s.get("view") or 0),
            "url": "https://www.bilibili.com/video/" + it.get("bvid", ""),
        })
    return items


def get_toutiao_hot():
    """今日头条热榜"""
    raw = _fetch("https://www.toutiao.com/hot-event/hot-board/?origin=toutiao_pc")
    d = json.loads(raw.decode("utf-8"))
    items = []
    for i, it in enumerate(d.get("data", [])[:50]):
        items.append({
            "rank": i + 1,
            "title": it.get("Title", ""),
            "heat": str(it.get("HotValue") or ""),
            "url": it.get("Url") or "",
        })
    return items


CN_SOURCES = {
    "baidu": ("百度热榜", get_baidu_hot),
    "bilibili": ("B站热榜", get_bilibili_hot),
    "toutiao": ("头条热榜", get_toutiao_hot),
}


def get_cn_hot(platform):
    """国内热搜；platform ∈ CN_SOURCES；直连不计流量"""
    if platform not in CN_SOURCES:
        raise ValueError(f"未知平台: {platform}")
    return CN_SOURCES[platform][1]()


# ===================== 国外：Google Trends RSS =====================

def _clean_html(s):
    """去掉 HTML 标签并还原常用实体"""
    s = re.sub(r"<[^>]+>", "", s)
    return (s.replace("&amp;", "&").replace("&quot;", '"')
             .replace("&#39;", "'").replace("&lt;", "<").replace("&gt;", ">"))


def get_trends_hot(geo, proxy):
    """Google Trends 实时热词（geo 为国家代码；"GLOBAL" 为全球热词）
    proxy 为计数代理地址，计入流量。
    每条含 desc（新闻标题，说明该热搜是什么）和 source（新闻来源，如频道）。
    """
    raw = _fetch(f"https://trends.google.com/trending/rss?geo={geo}", proxy=proxy)
    xml = raw.decode("utf-8", "ignore")
    items = []
    # 每个 <item> 一块，提取 标题/链接/热度/新闻描述/来源
    for m in re.finditer(r"<item>(.*?)</item>", xml, re.S):
        block = m.group(1)
        title = re.search(r"<title>(.*?)</title>", block)
        traffic = re.search(r"<ht:approx_traffic>(.*?)</ht:approx_traffic>", block)
        source = re.search(r"<ht:picture_source>(.*?)</ht:picture_source>", block)
        news = re.search(r"<ht:news_item_title>(.*?)</ht:news_item_title>", block)
        news_url = re.search(r"<ht:news_item_url>(.*?)</ht:news_item_url>", block)
        items.append({
            "rank": len(items) + 1,
            "title": _clean_html(title.group(1)).strip() if title else "",
            "heat": (traffic.group(1) if traffic else "").strip(),
            "desc": _clean_html(news.group(1)).strip() if news else "",
            "source": (source.group(1) if source else "").strip(),
            "url": (news_url.group(1) if news_url else "").strip(),
        })
    return items


def get_trends_hot_all(proxy):
    """合并全部国家/地区热词（并发请求，每条标注 region 地区名）

    每地区前 10 条按地区顺序合并，去除重复标题。
    """
    results, seen = [], set()
    def one(item):
        code, name = item
        try:
            items = get_trends_hot(code, proxy)
            for it in items:
                it["region"] = name
            return items
        except Exception:
            return []
    with ThreadPoolExecutor(max_workers=6) as ex:
        for items in ex.map(one, config.TREND_REGIONS):
            for it in items:
                if it["title"] and it["title"] not in seen:
                    seen.add(it["title"])
                    it["rank"] = len(results) + 1
                    results.append(it)
    return results
