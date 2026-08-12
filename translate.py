# -*- coding: utf-8 -*-
"""在线翻译：Google Translate 免费接口（走计数代理，自动识别语言）

- 只翻译含非中文的文本（含 2 个连续汉字视为中文，跳过）
- 结果带缓存，重复文本不再请求
- 批量并发翻译，失败条目返回原文，不影响主流程
"""
import json
import re
import threading
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor

UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/120.0 Safari/537.36")

_CJK = re.compile(r"[\u4e00-\u9fff]")
_CACHE = {}
_CACHE_LOCK = threading.Lock()


def _gtx(text, proxy):
    """调用 Google 翻译接口，返回中文译文"""
    url = ("https://translate.googleapis.com/translate_a/single?client=gtx"
           "&sl=auto&tl=zh-CN&dt=t&q=" + urllib.parse.quote(text))
    handler = urllib.request.ProxyHandler({"http": proxy, "https": proxy})
    opener = urllib.request.build_opener(handler)
    req = urllib.request.Request(url, headers={"User-Agent": UA})
    with opener.open(req, timeout=15) as r:
        data = json.loads(r.read().decode("utf-8"))
    if data and data[0]:
        return "".join(seg[0] for seg in data[0]).strip()
    return ""


def _need_translate(text):
    """判断是否需要翻译：
    - 空文本不翻
    - 含日文假名/韩文谚文 → 必须翻（各国语言）
    - 连续 5 个以上汉字 → 视为中文跳过
    - 其余（英文、西文、短汉字文本如日文标题）→ 翻译
    """
    t = (text or "").strip()
    if not t:
        return False
    if re.search(r"[\u3040-\u30ff\uac00-\ud7af]", t):   # 假名 / 谚文
        return True
    m = re.search(r"[\u4e00-\u9fff]+", t)                # 最长连续汉字
    if m and len(m.group(0)) >= 5:                       # 5+ 连续汉字视为中文
        return False
    return True


def translate_many(texts, proxy, max_workers=8):
    """批量翻译（自动识别语言，仅翻非中文；缓存命中直接返回；失败返回原文）

    返回 {原文: 译文}，未翻译的中文/失败条目返回原文。
    """
    unique = {}
    for t in texts:
        if _need_translate(t) and t not in _CACHE:
            unique[t] = None
    if unique:
        def work(t):
            try:
                return t, _gtx(t, proxy)
            except Exception:
                return t, None
        with ThreadPoolExecutor(max_workers=max_workers) as ex:
            for src, dst in ex.map(work, list(unique)):
                if dst:
                    with _CACHE_LOCK:
                        _CACHE[src] = dst
    with _CACHE_LOCK:
        return {t: _CACHE.get(t) or t for t in texts}
