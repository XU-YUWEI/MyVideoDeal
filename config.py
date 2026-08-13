# -*- coding: utf-8 -*-
"""基础配置（搜索参数改由网页页面传入，不在此配置）"""

import os

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
OUTPUT_DIR = os.path.join(BASE_DIR, "output")        # 下载JSON的保存目录

# 代理地址，不用代理则留空 ""
PROXY = "http://127.0.0.1:7897"

# YouTube 登录 cookie 文件路径（缓解 "Sign in to confirm you're not a bot"），没有则留空 ""
COOKIES_FILE = os.path.join(os.path.dirname(BASE_DIR), "cookies.txt")

# 热搜模块：Google Trends 支持的国家/地区列表 (代码, 显示名)
TREND_REGIONS = [
    ("US", "美国"), ("JP", "日本"), ("KR", "韩国"), ("GB", "英国"),
    ("DE", "德国"), ("FR", "法国"), ("CA", "加拿大"), ("AU", "澳大利亚"),
    ("IN", "印度"), ("SG", "新加坡"), ("HK", "中国香港"), ("TW", "中国台湾"),
]

# ---- 下载模块（VideoLingo 同树目录）----
WPY_DIR = os.path.join(os.path.dirname(BASE_DIR), "VideoLingo", "WPy64-31001", "python-3.10.0.amd64")
PYTHON_EXE = os.path.join(WPY_DIR, "python.exe")           # 内置 python（含 yt_dlp）
BATCH_DIR = os.path.join(os.path.dirname(BASE_DIR), "VideoLingo", "batch")
DOWNLOAD_SAVE_DIR = os.path.join(BATCH_DIR, "input")       # 视频保存目录（默认）
DOWNLOAD_EXCEL = os.path.join(BATCH_DIR, "tasks_setting.xlsx")  # VideoLingo 批量任务表
DOWNLOAD_QUALITY = "bestvideo+bestaudio[language=en-US]/best"  # 默认画质格式
DOWNLOAD_WAIT = 15        # 下载间隔秒数（防封）

# ---- 多平台上传（social-auto-upload 参考项目）----
SAU_DIR = r"D:\videosoftware\youtube\social-auto-upload"          # 参考项目根目录（含 sau_cli.py）
SAU_PYTHON = r"D:\Users\xuyuwei\miniconda3\envs\social-auto-upload\python.exe"  # 运行 sau_cli.py 的 python
SAU_UPLOAD_STATE = os.path.join(OUTPUT_DIR, "upload_status.json")  # 上传状态持久化文件
