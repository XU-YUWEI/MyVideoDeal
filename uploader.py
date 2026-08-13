# -*- coding: utf-8 -*-
"""多平台上传模块：调用 social-auto-upload 的 sau_cli.py 子进程上传视频成品

职责：
1. list_accounts()   扫描参考项目 cookies 目录，返回各平台可用账号
2. start_upload(job) 后台线程按平台顺序调用 sau_cli.py 上传，逐步更新状态
3. read_status()     返回已持久化的上传状态（output/upload_status.json）
4. get_progress()    当前上传任务各平台实时进度
"""
import json
import os
import re
import subprocess
import threading
import time

import config

# 平台定义：key → (显示名, 是否支持有头/无头, 是否需要分区ID)
PLATFORMS = {
    "douyin":      {"name": "抖音", "headless": True,  "tid": False},
    "kuaishou":    {"name": "快手", "headless": True,  "tid": False},
    "xiaohongshu": {"name": "小红书", "headless": True, "tid": False},
    "bilibili":    {"name": "B站", "headless": False, "tid": True},
    "tencent":     {"name": "视频号", "headless": True, "tid": False},
}
PLATFORM_KEYS = list(PLATFORMS.keys())

STATUS_PENDING = "pending"      # 排队中
STATUS_UPLOADING = "uploading"  # 上传中
STATUS_SUCCESS = "success"      # 成功
STATUS_FAILED = "failed"        # 失败

_COOKIES_DIR = os.path.join(config.SAU_DIR, "cookies")

_JOB = None          # 当前上传任务 dict（含各平台结果）
_JOB_LOCK = threading.Lock()


# ---- 状态持久化 ----
def _load_status():
    """读取上传状态 JSON（video_file -> kind -> platform -> 记录）"""
    try:
        with open(config.SAU_UPLOAD_STATE, "r", encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return {}


def _save_status(status):
    try:
        os.makedirs(config.OUTPUT_DIR, exist_ok=True)
        with open(config.SAU_UPLOAD_STATE, "w", encoding="utf-8") as f:
            json.dump(status, f, ensure_ascii=False, indent=2)
    except OSError as exc:
        print("[upload] 写入上传状态失败: %s" % exc)


def read_status():
    """返回持久化的上传状态（供页面显示徽标）"""
    return _load_status()


# ---- 账号扫描 ----
def list_accounts():
    """扫描 cookies 目录，返回 {platform: [账号名]}（cookies/{平台}_{账号}.json）"""
    accounts = {k: [] for k in PLATFORM_KEYS}
    if not os.path.isdir(_COOKIES_DIR):
        return accounts
    for fn in sorted(os.listdir(_COOKIES_DIR)):
        if not fn.endswith(".json"):
            continue
        m = re.match(r"^([a-z]+)_(.+)\.json$", fn)
        if not m or m.group(1) not in accounts:
            continue
        accounts[m.group(1)].append(m.group(2))
    return accounts


# ---- 上传执行 ----
def _build_cmd(job, res):
    """构造 sau_cli.py 上传命令（平台差异见 PLATFORMS 定义）"""
    plat = res["platform"]
    cmd = [config.SAU_PYTHON, "sau_cli.py", plat, "upload-video",
           "--account", res["account"],
           "--file", job["file"],
           "--title", job.get("title") or "",
           "--desc", job.get("desc") or ""]
    tags = [t for t in (job.get("tags") or []) if t.strip()]
    if tags:
        cmd += ["--tags", ",".join(tags)]
    schedule = (job.get("schedule") or "").strip()
    if schedule:
        cmd += ["--schedule", schedule]
    if PLATFORMS[plat]["tid"]:
        cmd += ["--tid", str(job.get("tid") or 214)]
    elif PLATFORMS[plat]["headless"]:
        cmd += ["--headless" if job.get("headless", True) else "--headed"]
    return cmd


def _upload_platform(job, res):
    """上传单个平台，返回 (是否成功, 输出日志摘要)"""
    cmd = _build_cmd(job, res)
    try:
        proc = subprocess.Popen(
            cmd, cwd=config.SAU_DIR,
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
            text=True, encoding="utf-8", errors="replace",
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    except Exception as exc:
        return False, "启动失败: %s" % exc
    log_lines = []
    while True:
        line = proc.stdout.readline()
        if not line:
            break
        line = line.rstrip("\r\n")
        if line:
            log_lines.append(line)
            if len(log_lines) > 120:      # 只保留最近 120 行，避免内存增长
                log_lines.pop(0)
    proc.wait()
    log = "\n".join(log_lines)
    if proc.returncode != 0:
        return False, log or "退出码 %d" % proc.returncode
    return True, log


def _record_status(job, res):
    """把一个平台的上传结果写入持久化状态文件"""
    status = _load_status()
    entry = status.setdefault(job["video_file"], {})
    entry.setdefault(job["kind"], {})[res["platform"]] = {
        "status": res["status"],
        "account": res["account"],
        "schedule": job.get("schedule") or "",
        "time": int(time.time()),
        "log": res["log"][-1500:],        # 只保留摘要，避免文件过大
    }
    _save_status(status)


def _run_job(job):
    """后台线程：按平台顺序执行上传，逐平台更新状态与持久化"""
    global _JOB
    try:
        for res in job["results"]:
            job["current"] = res["platform"]
            res["status"] = STATUS_UPLOADING
            res["log"] = ""
            ok, log = _upload_platform(job, res)
            res["log"] = log
            res["status"] = STATUS_SUCCESS if ok else STATUS_FAILED
            _record_status(job, res)
            print("[upload] %s/%s -> %s (%s)" % (
                job["video_file"], job["kind"], res["platform"],
                "成功" if ok else "失败"))
    finally:
        job["current"] = ""
        with _JOB_LOCK:
            _JOB = None


def start_upload(job):
    """启动上传任务（后台线程执行，同一时间只允许一个）。

    job: {video_file, kind, file, title, desc, tags, schedule, headless, tid,
          platforms: [{platform, account}, ...]}
    成功返回 None，失败返回错误文本。"""
    if not os.path.isfile(config.SAU_PYTHON):
        return "找不到 Python: %s" % config.SAU_PYTHON
    if not os.path.isdir(config.SAU_DIR):
        return "找不到参考项目目录: %s" % config.SAU_DIR
    if not job.get("file") or not os.path.isfile(job["file"]):
        return "视频文件不存在: %s" % (job.get("file") or "")
    platforms = [p for p in (job.get("platforms") or [])
                 if p.get("platform") in PLATFORMS and p.get("account")]
    if not platforms:
        return "未选择任何平台/账号"
    global _JOB
    with _JOB_LOCK:
        if _JOB is not None:
            return "已有上传任务在运行，请等待完成后再试"
    job["results"] = [{"platform": p["platform"], "account": p["account"],
                       "status": STATUS_PENDING, "log": ""} for p in platforms]
    job["current"] = ""
    job["created_at"] = time.time()
    with _JOB_LOCK:
        _JOB = job
    threading.Thread(target=_run_job, args=(job,), daemon=True).start()
    return None


def get_progress():
    """当前上传任务进度：{active, video_file, kind, title, current, platforms:[...]}"""
    with _JOB_LOCK:
        job = _JOB
    if not job:
        return {"active": False}
    return {
        "active": True,
        "video_file": job["video_file"],
        "kind": job["kind"],
        "title": job.get("title") or "",
        "schedule": job.get("schedule") or "",
        "headless": bool(job.get("headless", True)),
        "current": job.get("current") or "",
        "platforms": job["results"],
    }
