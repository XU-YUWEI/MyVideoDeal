# -*- coding: utf-8 -*-
"""国内更多热榜源测试：知乎/头条/抖音/快手"""
import urllib.request, json, re

def fetch(url, proxy=None, timeout=15, headers=None):
    h = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0 Safari/537.36", "Referer": "https://www.zhihu.com/"}
    if headers:
        h.update(headers)
    handler = urllib.request.ProxyHandler({"http": proxy, "https": proxy}) if proxy else urllib.request.ProxyHandler({})
    opener = urllib.request.build_opener(handler)
    req = urllib.request.Request(url, headers=h)
    with opener.open(req, timeout=timeout) as r:
        return r.read(), r.status, dict(r.headers)

# 1. 知乎热榜
for name, url in [
    ("知乎 hot-lists", "https://www.zhihu.com/api/v3/feed/topstory/hot-lists/total?limit=50&desktop=true"),
    ("知乎 billboard", "https://www.zhihu.com/billboard"),
]:
    try:
        raw, st, hd = fetch(url)
        print(f"== {name} status:{st} len:{len(raw)}")
        if st == 200:
            try:
                d = json.loads(raw.decode("utf-8"))
                items = d.get("data", [])
                print("  条数:", len(items))
                for it in items[:5]:
                    t = it.get("target", {})
                    print("   -", t.get("title"), "| 热度:", it.get("detail_text"))
            except Exception:
                text = raw.decode("utf-8", errors="ignore")
                m = re.findall(r'"title":"(.*?)"', text)
                print("  非JSON，标题数:", len(m), m[:5])
    except Exception as e:
        print(f"== {name} 失败: {e}")

# 2. 头条热榜
try:
    raw, st, hd = fetch("https://www.toutiao.com/hot-event/hot-board/?origin=toutiao_pc")
    print(f"== 头条 hot-board status:{st} len:{len(raw)}")
    if st == 200:
        d = json.loads(raw.decode("utf-8"))
        for it in d.get("data", [])[:5]:
            print("   -", it.get("Title"), "| 热度:", it.get("HotValue"), "| url:", (it.get("Url") or "")[:60])
except Exception as e:
    print(f"== 头条 失败: {e}")

# 3. 抖音热榜
try:
    raw, st, hd = fetch("https://www.douyin.com/aweme/v1/web/hot/search/list/")
    print(f"== 抖音 hot search status:{st} len:{len(raw)}")
except Exception as e:
    print(f"== 抖音 失败: {e}")

# 4. 快手热榜
try:
    raw, st, hd = fetch("https://www.kuaishou.com/graphql", headers={"Content-Type": "application/json"})
    print(f"== 快手 graphql status:{st} len:{len(raw)}")
except Exception as e:
    print(f"== 快手 失败: {e}")
