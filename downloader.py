# -*- coding: utf-8 -*-
"""下载模块：后台线程批量下载视频（yt-dlp）+ 自动增量写入 tasks_setting.xlsx

流程：
1. 读取 JSON 视频列表（url / title / id / channel）
2. 逐条 yt-dlp 下载到「保存目录\频道名\标题_id.mp4」，已存在跳过，每条间隔等待
3. 全部结束后自动扫描保存目录，增量写入 VideoLingo 的 tasks_setting.xlsx

页面通过 /api/download/start|status|stop 控制；本模块维护全局 STATE 供轮询。
"""
import json
import os
import re
import subprocess
import threading
import time

import config

STATE = {
    "running": False,        # 任务是否进行中
    "finished": False,       # 是否已结束（成功/停止/出错）
    "stop": False,           # 请求停止标志
    "total": 0,              # 视频总数
    "index": 0,              # 当前处理到第几个
    "done": 0,               # 成功数
    "failed": 0,             # 失败数
    "skipped": 0,            # 已存在跳过数
    "current": "",           # 当前视频标题
    "message": "空闲",       # 状态描述
    "error": "",             # 整体错误
    "traffic_bytes": 0,      # 本次累计已下载文件字节
    "dl_pct": 0,             # 当前视频下载百分比(0-100)
    "dl_bytes": 0,           # 当前视频已下载字节
    "dl_total_bytes": 0,     # 当前视频总大小字节(未知为0)
    "dl_speed": 0,           # 当前下载速度(字节/秒, 未知为0)
    "results": [],           # 每条结果 {"title","url","status","info","size"}
    "excel": None,           # 写 Excel 结果 {"added","total","path"} 或 {"error"}
}
_LOCK = threading.Lock()


def _set(**kw):
    with _LOCK:
        STATE.update(kw)


def _get():
    with _LOCK:
        return dict(STATE)


def get_status():
    return _get()


def _find_existing(save_dir, vid):
    """已存在判断：按视频 id 匹配（yt-dlp 用真实标题命名，文件名形如 标题_id.mp4）"""
    if not vid or not os.path.isdir(save_dir):
        return None
    for name in os.listdir(save_dir):
        if name.lower().endswith((".mp4", ".mkv", ".webm")) and f"_{vid}." in name:
            return name
    return None


def load_json_list(path):
    """读取 JSON 视频列表；非列表格式返回空"""
    try:
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
    except Exception as exc:
        raise ValueError(f"读取 JSON 失败: {exc}")
    if isinstance(data, dict):          # 兼容 {"entries": [...]} 包装
        data = data.get("entries") or []
    return data if isinstance(data, list) else []


def _cookie_tmp():
    """复制 cookie 到 output 临时文件（yt-dlp 退出时会写回 cookiefile，
    直接指向原文件可能因权限/占用报 Permission denied，与 search.py 同理）"""
    src = config.COOKIES_FILE
    if not src or not os.path.exists(src):
        return None
    try:
        os.makedirs(config.OUTPUT_DIR, exist_ok=True)
        dst = os.path.join(config.OUTPUT_DIR, "_cookies_tmp_dl.txt")
        with open(src, "r", encoding="utf-8") as f_in, \
                open(dst, "w", encoding="utf-8") as f_out:
            f_out.write(f_in.read())
        return dst
    except Exception:
        return None


def _build_cmd(cfg, url, out_tpl):
    """构造 yt-dlp 命令（python -m yt_dlp）"""
    cmd = [config.PYTHON_EXE, "-m", "yt_dlp",
           "--no-playlist", "--no-check-certificate", "--retry", "3",
           "--js-runtimes", "node",
           "--proxy", cfg["proxy"] or "",
           "-f", cfg["quality"],
           "--merge-output-format", "mp4",
           "--write-thumbnail", "--convert-thumbnails", "jpg",
           "--newline", "--progress",          # 非终端下也输出实时进度，每行一条
           "-o", out_tpl]
    mode = cfg.get("cookie_mode", "file")
    if mode == "file":
        tmp = _cookie_tmp()
        if tmp:
            cmd += ["--cookies", tmp]
    elif mode == "firefox":
        cmd += ["--cookies-from-browser", "firefox"]
    cmd.append(url)
    return cmd


def _parse_size(val, unit):
    """把 yt-dlp 的 '15.00MiB' 换算为字节；单位不识别返回 0"""
    sizes = {"B": 1, "KIB": 1024, "MIB": 1024 ** 2,
             "GIB": 1024 ** 3, "TIB": 1024 ** 4}
    return int(float(val) * sizes.get((unit or "B").upper(), 1))


def _run_process(cmd, prog_cb=None):
    """运行 yt-dlp 子进程；stop 时终止。返回 (状态, 尾部错误文本)
    状态: "ok" / "fail" / "stopped"
    prog_cb(pct, dl_bytes, total_bytes, speed): 实时下载进度回调
    注意：yt-dlp 的进度/日志输出走 stdout，错误走 stderr，两者都需读取。
    """
    proc = subprocess.Popen(
        cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    err_lines = []

    def read_stderr():
        # 收集错误文本（尾部用于失败提示）
        for line in iter(proc.stderr.readline, b""):
            err_lines.append(line)

    def read_stdout():
        # 逐行读 stdout：解析 [download] 实时进度
        for line in iter(proc.stdout.readline, b""):
            if not prog_cb:
                continue
            text = line.decode("utf-8", "ignore")
            m = re.search(r"(\d+(?:\.\d+)?)%\s+of\s+([\d.]+)([KMGT]?iB)",
                          text)
            if not m:
                continue
            pct = float(m.group(1))
            total_b = _parse_size(m.group(2), m.group(3))
            dl_b = int(total_b * pct / 100.0) if total_b else 0
            spd = 0
            ms = re.search(r"at\s+([\d.]+)([KMGT]?iB)/s", text)
            if ms:
                spd = _parse_size(ms.group(1), ms.group(2))
            prog_cb(pct, dl_b, total_b, spd)

    t_err = threading.Thread(target=read_stderr, daemon=True)
    t_out = threading.Thread(target=read_stdout, daemon=True)
    t_err.start()
    t_out.start()
    while proc.poll() is None:
        if _get()["stop"]:
            proc.terminate()
            try:
                proc.wait(timeout=10)
            except subprocess.TimeoutExpired:
                proc.kill()
            return "stopped", ""
        time.sleep(0.2)
    t_err.join(timeout=1)
    t_out.join(timeout=1)
    tail = (b"\n".join(err_lines) or b"").decode("utf-8", "ignore").strip()[-800:]
    return ("ok" if proc.returncode == 0 else "fail"), tail


def _worker(cfg):
    """后台下载线程主体"""
    try:
        videos = load_json_list(cfg["json_path"])
    except Exception as exc:
        _set(running=False, finished=True, error=str(exc), message="读取 JSON 失败")
        return
    if not videos:
        _set(running=False, finished=True, error="JSON 中没有视频条目", message="JSON 为空")
        return

    total = len(videos)
    _set(total=total, running=True, finished=False, stop=False,
         done=0, failed=0, skipped=0, index=0, results=[], error="",
         traffic_bytes=0,
         message=f"开始下载，共 {total} 个视频")

    try:
        os.makedirs(cfg["save_dir"], exist_ok=True)
    except Exception as exc:
        _set(running=False, finished=True, error=f"创建保存目录失败: {exc}")
        return

    for i, v in enumerate(videos, 1):
        if _get()["stop"]:
            break
        url = v.get("url") or ""
        title = v.get("title") or "未知标题"
        vid = v.get("id") or str(i)
        _set(index=i, current=title, message=f"[{i}/{total}] {title}")

        if not url:
            _add_result(title, url, "跳过", "无URL")
            continue

        # 已存在判断：按 id 匹配（VideoLingo 只认 input 根目录，故直接存根目录）
        if _find_existing(cfg["save_dir"], vid):
            _add_result(title, url, "跳过", "已存在")
            continue

        out_tpl = os.path.join(cfg["save_dir"], "%(title)s_%(id)s.%(ext)s")
        _set(dl_pct=0, dl_bytes=0, dl_total_bytes=0, dl_speed=0)

        def _prog(pct, dl_b, total_b, spd):
            _set(dl_pct=pct, dl_bytes=dl_b,
                 dl_total_bytes=total_b, dl_speed=spd)

        status, tail = _run_process(_build_cmd(cfg, url, out_tpl),
                                    prog_cb=_prog)
        _set(dl_pct=0, dl_bytes=0, dl_total_bytes=0, dl_speed=0)
        if status == "stopped":
            _set(message=f"[{i}/{total}] 用户停止下载")
            break
        if status == "ok":
            saved = _find_existing(cfg["save_dir"], vid)
            size = 0
            if saved:                        # 统计已下载文件字节（含 mp4 与缩略图）
                try:
                    size = os.path.getsize(os.path.join(cfg["save_dir"], saved))
                except OSError:
                    size = 0
                with _LOCK:
                    STATE["traffic_bytes"] += size
            _add_result(title, url, "成功",
                        f"已保存: {saved}" if saved else "", size=size)
        else:
            _add_result(title, url, "失败", tail)

        if i < total and not _get()["stop"]:
            wait = max(0, int(cfg.get("wait_seconds") or 0))
            if wait:
                _set(message=f"[{i}/{total}] 完成，等待 {wait} 秒防封...")
                for _ in range(wait * 2):
                    if _get()["stop"]:
                        break
                    time.sleep(0.5)

    stopped = _get()["stop"]
    _set(running=False, finished=True,
         message="已停止" if stopped else "全部处理完毕")

    # 自动写 Excel（写入任务表，供 VideoLingo 批量执行）
    if not stopped:
        try:
            added, total_now = write_tasks_excel(
                cfg["save_dir"], config.DOWNLOAD_EXCEL,
                cfg.get("src_lang") or "en",
                cfg.get("tgt_lang") or "zh",
                int(cfg.get("dubbing") or 1))
            _set(excel={"added": added, "total": total_now,
                        "path": config.DOWNLOAD_EXCEL})
        except Exception as exc:
            _set(excel={"error": str(exc)})


def _add_result(title, url, status, info, size=0):
    with _LOCK:
        STATE["results"].append({"title": title, "url": url,
                                 "status": status, "info": info,
                                 "size": int(size or 0)})
        if status == "成功":
            STATE["done"] += 1
        elif status == "失败":
            STATE["failed"] += 1
        else:
            STATE["skipped"] += 1


def start_download(cfg):
    """启动下载任务；正在运行返回错误文本，成功返回 None"""
    if _get()["running"]:
        return "已有下载任务在运行"
    if not cfg.get("json_path"):
        return "请选择 JSON 文件"
    if not cfg.get("save_dir"):
        return "请填写保存目录"
    # 校验 JSON 可读
    try:
        load_json_list(cfg["json_path"])
    except Exception as exc:
        return str(exc)
    # 预检保存目录可写（后台进程可能被系统限制写特定目录，提前给出明确报错）
    save_dir = cfg["save_dir"]
    try:
        os.makedirs(save_dir, exist_ok=True)
        probe = os.path.join(save_dir, ".perm_probe.tmp")
        with open(probe, "w", encoding="utf-8") as f:
            f.write("ok")
        os.remove(probe)
    except Exception as exc:
        return (f"保存目录不可写: {exc}。"
                f"请确认目录存在且有写入权限（若是通过后台方式启动的服务，"
                f"建议直接双击 run.bat 启动再试）")
    _set(error="", message="任务启动中...")
    t = threading.Thread(target=_worker, args=(dict(cfg),), daemon=True)
    t.start()
    return None


def stop_download():
    _set(stop=True)


def list_json_files():
    """列出 output/ 目录下的 JSON 文件（供页面下拉选择）"""
    out_dir = os.path.join(config.BASE_DIR, "output")
    files = []
    if os.path.isdir(out_dir):
        for name in os.listdir(out_dir):
            if name.lower().endswith(".json"):
                p = os.path.join(out_dir, name)
                try:
                    st = os.stat(p)
                    files.append({"name": name, "path": p,
                                  "size": st.st_size,
                                  "mtime": st.st_mtime})
                except OSError:
                    pass
    files.sort(key=lambda f: f["mtime"], reverse=True)
    return files


# ===================== 写入 tasks_setting.xlsx =====================

def write_tasks_excel(video_dir, excel_path, src_lang="en",
                      tgt_lang="zh", dubbing=1):
    """扫描 video_dir 下所有 .mp4，增量写入 excel（参考 writerExcel.py 逻辑）

    返回 (新增行数, 当前Excel总行数)
    """
    import pandas as pd

    mp4_files = []
    if os.path.isdir(video_dir):
        for name in os.listdir(video_dir):
            p = os.path.join(video_dir, name)
            if os.path.isfile(p) and name.lower().endswith(".mp4"):
                mp4_files.append(name)
    mp4_files.sort()

    if not mp4_files:
        return 0, 0

    try:
        df_old = pd.read_excel(excel_path)
        df_old = df_old.drop_duplicates(subset=["Video File"], keep="first")
    except Exception:
        df_old = pd.DataFrame(columns=["Video File", "Source Language",
                                       "Target Language", "Dubbing"])

    existing = set(str(f) for f in df_old["Video File"].tolist())
    new_files = [f for f in mp4_files if f not in existing]
    if not new_files:
        return 0, len(df_old)

    df_new = pd.DataFrame({
        "Video File": new_files,
        "Source Language": [src_lang] * len(new_files),
        "Target Language": [tgt_lang] * len(new_files),
        "Dubbing": [int(dubbing)] * len(new_files),
    })
    for col in df_old.columns:                    # 对齐旧表可能有的其它列
        if col not in df_new.columns:
            df_new[col] = ""
    df_all = pd.concat([df_old, df_new], ignore_index=True)
    os.makedirs(os.path.dirname(excel_path), exist_ok=True)
    df_all.to_excel(excel_path, index=False)
    return len(new_files), len(df_all)
