# -*- coding: utf-8 -*-
"""批次任务模块：读取 VideoLingo tasks_setting.xlsx 状态 + 启动批次 bat

职责：
1. read_tasks()  读取 tasks_setting.xlsx，返回每行任务及字幕/配音状态、文件存在性
2. get_state()   批次进程是否运行中 + 任务进度统计
3. start_batch() 以「可见控制台窗口」方式启动字幕/配音批处理 bat
4. unregistered_files() 检测 input 目录中未登记到 Excel 的视频（仅提示不处理）
"""
import hashlib
import os
import ssl
import subprocess
import threading
import time
import urllib.request

import config

# ---- 路径常量 ----
VIDEOLINGO_DIR = os.path.dirname(config.BATCH_DIR)          # VideoLingo 根目录
EXCEL_PATH = os.path.join(config.BATCH_DIR, "tasks_setting.xlsx")
INPUT_DIR = config.DOWNLOAD_SAVE_DIR                        # VideoLingo/batch/input
OUTPUT_ARCHIVE_DIR = os.path.join(config.BATCH_DIR, "output")  # 批次成品归档（output_sub/output_dub）
HISTORY_DIR = os.path.join(VIDEOLINGO_DIR, "history")       # 单视频模式成品历史
BAT_SUBTITLE = os.path.join(VIDEOLINGO_DIR, "启动VideoLingo批次字幕.bat")
BAT_DUBBING = os.path.join(VIDEOLINGO_DIR, "启动VideoLingo批次配音.bat")

BAT_KIND = {"subtitle": ("字幕", BAT_SUBTITLE),
            "dubbing": ("配音", BAT_DUBBING)}

# 音色（Speaker）来源目录，与 VideoLingo config.yaml qwen3_tts.persona_dir 一致
PERSONA_DIR = r"D:\videosoftware\20260323\qwen3tts\Qwen3TTS_Pro\personas"

# ---- 配音服务（Qwen3TTS WebUI）----
# 对应 VideoLingo config.yaml 中 qwen3_tts.url，与 core/tts_backend/qwen3_tts.py 的 DEFAULT_URL 一致
TTS_BAT_PATH = r"D:\videosoftware\20260323\qwen3tts\Qwen3TTS_Pro\一键启动WebUI.bat"
TTS_URL = "https://127.0.0.1:7869/"

# ---- 批次进程状态 ----
_PROC = None            # 当前启动的 bat 子进程
_PROC_KIND = ""         # 当前批次类型 subtitle/dubbing
_PROC_START = 0.0       # 启动时间戳
_PROC_LOCK = threading.Lock()


def _get_proc():
    """返回 (proc, kind)；已结束的进程自动清理"""
    global _PROC, _PROC_KIND, _PROC_START
    with _PROC_LOCK:
        if _PROC is not None and _PROC.poll() is not None:
            _PROC, _PROC_KIND = None, ""
        return _PROC, _PROC_KIND


def get_state():
    """批次运行状态：运行中？类型？启动时间？"""
    proc, kind = _get_proc()
    running = proc is not None
    return {
        "running": running,
        "kind": kind,
        "started_at": _PROC_START if running else 0,
    }


def start_batch(kind):
    """以可见控制台窗口启动批次 bat；已运行则返回错误文本，成功返回 None"""
    global _PROC, _PROC_KIND, _PROC_START
    if kind not in BAT_KIND:
        return "未知的批次类型: %s" % kind
    name, bat_path = BAT_KIND[kind]
    if not os.path.isfile(bat_path):
        return "找不到批处理文件: %s" % bat_path
    proc, cur_kind = _get_proc()
    if proc is not None:
        return "已有批次在运行（%s），请先关闭其控制台窗口再启动" % BAT_KIND[cur_kind][0]

    try:
        # CREATE_NEW_CONSOLE：在新控制台窗口运行（等同双击 bat，能看到 rich 日志）
        # cwd 设为 bat 所在目录，避免脚本内的相对路径（如证书/配置文件）解析错误
        p = subprocess.Popen(
            ["cmd", "/c", bat_path],
            cwd=os.path.dirname(bat_path),
            creationflags=getattr(subprocess, "CREATE_NEW_CONSOLE", 0))
    except Exception as exc:
        return "启动失败: %s" % exc
    with _PROC_LOCK:
        _PROC, _PROC_KIND, _PROC_START = p, kind, time.time()
    print("[batch] 已启动%s批次: %s" % (name, bat_path))
    return None


# ---- 配音服务（Qwen3TTS WebUI）管理 ----
_TTS_LAST_START = 0.0   # 最近一次启动配音服务的时间戳（用于显示"启动中"状态）
_TTS_LOCK = threading.Lock()


def tts_service_status():
    """探测 Qwen3TTS 配音服务（Gradio WebUI）是否可访问"""
    ctx = ssl._create_unverified_context()
    try:
        req = urllib.request.Request(
            TTS_URL, headers={"User-Agent": "yt-search-tool/1.0"})
        with urllib.request.urlopen(req, timeout=4, context=ctx) as r:
            code = r.getcode()
        return {"up": bool(code) and int(code) < 500,
                "url": TTS_URL, "code": int(code or 0), "error": ""}
    except Exception as exc:
        return {"up": False, "url": TTS_URL, "code": 0, "error": str(exc)}


def get_tts_state():
    """配音服务状态：服务是否可访问 + 是否在启动中（模型加载需几分钟）"""
    health = tts_service_status()
    with _TTS_LOCK:
        starting = (not health["up"]) and (time.time() - _TTS_LAST_START) < 900
        started_at = _TTS_LAST_START if starting else 0
    return {"running": starting, "started_at": started_at, "health": health}


def start_tts_service():
    """启动配音服务 bat（等同资源管理器双击）；已运行则返回错误文本，成功返回 None"""
    global _TTS_LAST_START
    # 端口已被占用（如之前手动双击启动）时不再重复拉起，避免端口冲突
    health = tts_service_status()
    if health["up"]:
        return "配音服务已在运行（%s 可访问），无需重复启动" % TTS_URL
    if not os.path.isfile(TTS_BAT_PATH):
        return "找不到配音服务启动脚本: %s" % TTS_BAT_PATH
    try:
        # os.startfile = ShellExecute，与资源管理器双击 bat 完全相同的启动方式：
        # 新开独立控制台窗口，且工作目录自动为该 bat 所在目录（cert.pem 等相对路径因此正常）
        os.startfile(TTS_BAT_PATH)
    except Exception as exc:
        return "启动配音服务失败: %s" % exc
    with _TTS_LOCK:
        _TTS_LAST_START = time.time()
    print("[batch] 已启动配音服务: %s" % TTS_BAT_PATH)
    return None


def _read_excel():
    """读取 Excel，带重试（bat 写入时文件可能被占用）。返回 DataFrame 或 None"""
    import pandas as pd
    last_err = None
    for i in range(5):
        try:
            return pd.read_excel(EXCEL_PATH)
        except PermissionError as exc:
            last_err = exc          # 文件被占用，稍后重试
            time.sleep(1)
        except Exception as exc:
            last_err = exc
            break
    print("[batch] 读取 Excel 失败: %s" % last_err)
    return None


def _norm(val):
    """把单元格值转成字符串，NaN/空 → ''"""
    import pandas as pd
    if val is None or pd.isna(val):
        return ""
    return str(val).strip()


def _status_text(status, done_text, pending_text, err_text):
    """按 VideoLingo 约定翻译状态：Done=完成；Error*=失败；空=未处理"""
    if status == "Done":
        return {"key": "done", "text": done_text}
    if status.startswith("Error"):
        return {"key": "error", "text": err_text}
    return {"key": "pending", "text": pending_text}


# ---- 成品文件（output_sub.mp4 / output_dub.mp4）查找 ----
def _video_history_name(video_name):
    """与 VideoLingo core/utils/onekeycleanup.get_video_history_name 保持一致：
    超长标题截断到 40 字符并追加 8 位哈希，避免 Windows 路径过长。"""
    name = video_name
    for ch in '<>:"/\\|?*':
        name = name.replace(ch, '_')
    if len(name) <= 48:
        return name
    suffix = hashlib.md5(video_name.encode("utf-8")).hexdigest()[:8]
    return name[:40] + "_" + suffix


_MEDIA_NAMES = {"sub": "output_sub.mp4", "dub": "output_dub.mp4"}


def _find_media(video_file, kind):
    """在 batch/output 与 history 归档目录查找 output_sub.mp4 / output_dub.mp4，返回绝对路径或 ''"""
    fname = _MEDIA_NAMES.get(kind)
    if not fname or not video_file:
        return ""
    base = _video_history_name(os.path.splitext(video_file)[0])
    for d in (OUTPUT_ARCHIVE_DIR, HISTORY_DIR):
        p = os.path.join(d, base, fname)
        if os.path.isfile(p):
            return p
    return ""


def resolve_media(video_file, kind):
    """返回可播放文件绝对路径：
    kind='sub' → 归档 output_sub.mp4；'dub' → 归档 output_dub.mp4；'' → input 原视频"""
    if kind in _MEDIA_NAMES:
        return _find_media(video_file, kind)
    p = os.path.join(INPUT_DIR, os.path.basename(video_file or ""))
    return p if os.path.isfile(p) else ""


def list_personas():
    """读取 Qwen3TTS 音色目录，返回音色名列表（Speaker 下拉选项，去重）"""
    if not os.path.isdir(PERSONA_DIR):
        return []
    names = []
    for f in sorted(os.listdir(PERSONA_DIR)):
        if f.lower().endswith((".txt", ".wav")):
            n = os.path.splitext(f)[0]
            if n not in names:
                names.append(n)
    return names


# ---- Excel 写入（带重试，防止文件被 Excel 打开）----
def _save_excel(df):
    """把 DataFrame 写回 Excel，带重试；成功返回 None，失败返回错误文本"""
    last = None
    for _ in range(5):
        try:
            df.to_excel(EXCEL_PATH, index=False)
            return None
        except PermissionError as exc:
            last = exc
            time.sleep(2)
        except Exception as exc:
            return "写入 Excel 失败: %s" % exc
    print("[batch] 写入 Excel 失败（可能被占用）: %s" % last)
    return "无法写入 tasks_setting.xlsx（可能正被 Excel 打开），请关闭 Excel 后重试"


def _find_row_index(df, video_file):
    if "Video File" not in df.columns:
        return None
    vf = (video_file or "").strip()
    m = df["Video File"].astype(str).str.strip() == vf
    idx = m[m].index
    return idx[0] if len(idx) else None


def update_settings(rows):
    """保存 Speaker1-3 / Instruct1-3 到 Excel。
    rows: [{'video_file': str, 'speaker': [s1,s2,s3], 'instruct': [i1,i2,i3]}, ...]
    成功返回 None，失败返回错误文本。"""
    import pandas as pd
    if not os.path.isfile(EXCEL_PATH):
        return "未找到任务表: %s" % EXCEL_PATH
    df = _read_excel()
    if df is None:
        return "读取任务表失败（可能正被 VideoLingo 或 Excel 占用），请稍后重试"
    for col in ("Speaker1", "Speaker2", "Speaker3", "Instruct1", "Instruct2", "Instruct3"):
        if col not in df.columns:
            df[col] = None
        else:
            df[col] = df[col].astype(object)   # 统一为 object，避免写字符串到 float 列告警
    changed = 0
    for r in rows:
        idx = _find_row_index(df, r.get("video_file"))
        if idx is None:
            continue
        sp = r.get("speaker") or []
        ins = r.get("instruct") or []
        for j in range(3):
            s = (sp[j] if j < len(sp) else "").strip()
            t = (ins[j] if j < len(ins) else "").strip()
            df.at[idx, "Speaker%d" % (j + 1)] = s or None
            df.at[idx, "Instruct%d" % (j + 1)] = t or None
        changed += 1
    if not changed:
        return "没有匹配到要保存的任务（视频文件名可能不完整）"
    return _save_excel(df)


def reset_dub(video_file):
    """把指定任务的 DubbingStatus 清空（重置为待配音），成功返回 None"""
    if not os.path.isfile(EXCEL_PATH):
        return "未找到任务表: %s" % EXCEL_PATH
    df = _read_excel()
    if df is None:
        return "读取任务表失败（可能正被 VideoLingo 或 Excel 占用），请稍后重试"
    idx = _find_row_index(df, video_file)
    if idx is None:
        return "未找到任务: %s" % (video_file or "")
    if "DubbingStatus" not in df.columns:
        df["DubbingStatus"] = None
    df.at[idx, "DubbingStatus"] = None
    return _save_excel(df)


def read_tasks():
    """读取任务表，返回 (tasks, warn)：
    tasks: [{video_file, source_lang, target_lang, dubbing,
             sub_status, sub_zh, dub_status, dub_zh,
             file_exists, file_size, is_url}]
    warn: 提示信息列表
    """
    import pandas as pd

    warn = []
    if not os.path.isfile(EXCEL_PATH):
        return [], ["未找到任务表: %s" % EXCEL_PATH]

    df = _read_excel()
    if df is None:
        return [], ["读取任务表失败（可能正被 VideoLingo 或 Excel 写入占用），请稍后刷新"]

    required = {"Video File", "Source Language", "Target Language", "Dubbing"}
    if not required.issubset(set(df.columns)):
        warn.append("任务表缺少必需列: %s" % ", ".join(sorted(required - set(df.columns))))
        df = df.loc[:, [c for c in df.columns if c in required]]

    tasks = []
    for _, row in df.iterrows():
        video_file = _norm(row.get("Video File"))
        if not video_file:
            continue
        dubbing_raw = _norm(row.get("Dubbing"))
        dubbing = 1 if dubbing_raw == "1" else 0

        sub = _status_text(_norm(row.get("Status")), "已完成", "未处理", "失败")
        dub_raw = _norm(row.get("DubbingStatus"))
        if dubbing:
            dub = _status_text(dub_raw, "已完成", "待配音", "失败")
        else:
            dub = {"key": "no", "text": "不需要"}

        is_url = video_file.lower().startswith("http")
        file_exists, file_size = False, 0
        if not is_url:
            p = os.path.join(INPUT_DIR, video_file)
            if os.path.isfile(p):
                file_exists = True
                try:
                    file_size = os.path.getsize(p)
                except OSError:
                    file_size = 0

        tasks.append({
            "video_file": video_file,
            "source_lang": _norm(row.get("Source Language")),
            "target_lang": _norm(row.get("Target Language")),
            "dubbing": dubbing,
            "sub_status": sub,
            "dub_status": dub,
            "speaker": [_norm(row.get("Speaker%d" % i)) for i in (1, 2, 3)],
            "instruct": [_norm(row.get("Instruct%d" % i)) for i in (1, 2, 3)],
            "dub_status_raw": _norm(row.get("DubbingStatus")),
            "sub_file": _find_media(video_file, "sub"),
            "dub_file": _find_media(video_file, "dub"),
            "is_url": is_url,
            "file_exists": file_exists,
            "file_size": file_size,
        })

    return tasks, warn


def unregistered_files():
    """input 目录中存在但未登记到 Excel 的视频文件名列表（仅提示，不处理）"""
    if not os.path.isdir(INPUT_DIR):
        return []
    try:
        df = _read_excel()
        if df is None or "Video File" not in df.columns:
            registered = set()
        else:
            registered = {str(f) for f in df["Video File"].tolist()}
    except Exception:
        registered = set()

    found = []
    for name in os.listdir(INPUT_DIR):
        if name.lower().endswith((".mp4", ".mkv", ".webm")) and name not in registered:
            found.append(name)
    return sorted(found)


def tasks_summary(tasks):
    """按类型统计进度：{'subtitle': {done, pending, error, total}, 'dubbing': {...}}"""
    summary = {"subtitle": {"done": 0, "pending": 0, "error": 0, "total": 0},
               "dubbing": {"done": 0, "pending": 0, "error": 0, "total": 0}}
    for t in tasks:
        s, d = t["sub_status"], t["dub_status"]
        summary["subtitle"]["total"] += 1
        summary["subtitle"][s["key"]] += 1
        if t["dubbing"]:
            summary["dubbing"]["total"] += 1
            summary["dubbing"][d["key"]] += 1
        elif d["key"] == "error":
            summary["dubbing"]["error"] += 1
    return summary
