# -*- coding: utf-8 -*-
"""内置计数代理：yt-dlp 经本代理转发，精确统计本次搜索消耗的真实流量（字节）

- 本代理监听 127.0.0.1 随机端口，yt-dlp 把代理指到它；
- 它把请求转发给真实上游代理（config.PROXY），双向中继并累计字节数；
- 只统计搜索期间经本代理中转的字节，与浏览器等其他程序无关。
"""
import re
import socket
import socketserver
import threading
from urllib.parse import urlparse

_COUNT = 0
_COUNT_LOCK = threading.Lock()
REAL_PROXY = ""          # 上游代理（如 http://127.0.0.1:7897），为空则直连目标
_PROXY_ADDR = None       # 本代理监听地址 (host, port)


def set_real_proxy(proxy):
    global REAL_PROXY
    REAL_PROXY = proxy or ""


def reset_count():
    global _COUNT
    with _COUNT_LOCK:
        _COUNT = 0


def get_count():
    with _COUNT_LOCK:
        return _COUNT


def get_proxy_url():
    return f"http://{_PROXY_ADDR[0]}:{_PROXY_ADDR[1]}"


def _add_count(n):
    global _COUNT
    if n <= 0:
        return
    with _COUNT_LOCK:
        _COUNT += n


def _parse_proxy(proxy):
    u = urlparse(proxy)
    return u.hostname, u.port or 80


def _host_port(target, default_port):
    """解析 'host:port' 或 'http://host:port/...' 形式"""
    target = target.decode("latin-1") if isinstance(target, bytes) else target
    if "://" in target:
        u = urlparse(target)
        return u.hostname, u.port or default_port
    if ":" in target:
        host, port = target.rsplit(":", 1)
        return host, int(port)
    return target, default_port


def _connect(host, port, timeout=60):
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    s.settimeout(timeout)
    s.connect((host, port))
    return s


def _read_head(sock, marker=b"\r\n\r\n", limit=2 * 1024 * 1024):
    """读取 HTTP 头部直到空行，返回 (头部, 多余数据)。

    多余数据（与头部在同一批 recv 中到达，例如 CONNECT 之后管道化的 TLS 数据）
    会被保留并原样转发，避免丢包导致隧道卡死。
    """
    data = b""
    while True:
        idx = data.find(marker)
        if idx >= 0:
            return data[:idx + len(marker)], data[idx + len(marker):]
        chunk = sock.recv(4096)
        if not chunk:
            return data, b""
        data += chunk
        if len(data) > limit:
            return data, b""


def _pump(src, dst, leftover):
    """把 src 的字节转发到 dst（先发 leftover），并实时累加到全局流量计数。

    任一端关闭或出错即结束；结束时 shutdown 对端，让另一方向的线程也退出。
    实时累加而不是结束后汇总，避免连接保持打开时统计缺失。
    """
    try:
        if leftover:
            dst.sendall(leftover)
            _add_count(len(leftover))
        while True:
            data = src.recv(65536)
            if not data:
                break
            dst.sendall(data)
            _add_count(len(data))
    except OSError:
        pass
    finally:
        try:
            dst.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass
        try:
            dst.close()
        except OSError:
            pass


def _relay_count(a, b, leftover_a=b"", leftover_b=b""):
    """双向中继；两个方向各用一个线程，任一端关闭即结束"""
    t1 = threading.Thread(target=_pump, args=(a, b, leftover_a), daemon=True)
    t2 = threading.Thread(target=_pump, args=(b, a, leftover_b), daemon=True)
    t1.start()
    t2.start()
    t1.join()
    t2.join()


def _force_close(head):
    """确保转发的请求带 Connection: close，便于统计完整响应后断开"""
    if b"connection:" in head.lower():
        head = re.sub(rb"(?i)connection:[^\r\n]*", b"Connection: close", head, count=1)
    else:
        head = head.rstrip(b"\r\n") + b"\r\nConnection: close\r\n\r\n"
    return head


class _Handler(socketserver.BaseRequestHandler):
    def handle(self):
        client = self.request
        client.settimeout(60)
        try:
            head, extra = _read_head(client)
            if not head:
                return
            parts = head.split(b"\r\n", 1)[0].split()
            if len(parts) < 2:
                return
            method = parts[0].decode("latin-1").upper()   # bytes→str，否则与 "CONNECT" 比较恒为 False
            target = parts[1]

            if method == "CONNECT":          # HTTPS 隧道
                host, port = _host_port(target, 443)
                if REAL_PROXY:
                    ph, pp = _parse_proxy(REAL_PROXY)
                    upstream = _connect(ph, pp)
                    upstream.sendall(head)                      # 转发 CONNECT 给上游代理
                    resp, extra_up = _read_head(upstream)       # 读取代理回包(200或错误)
                    client.sendall(resp)
                else:
                    upstream = _connect(host, port)             # 直连目标
                    client.sendall(b"HTTP/1.1 200 Connection established\r\n\r\n")
                    resp, extra_up = b"", b""
                _add_count(len(head) + len(resp))               # CONNECT 头部交换
                # 隧道双向中继（把头部之外的多余数据一并转发，避免丢包卡死）
                _relay_count(client, upstream, extra, extra_up)
            else:                             # 普通 HTTP
                extra_up = b""
                if REAL_PROXY:
                    ph, pp = _parse_proxy(REAL_PROXY)
                    upstream = _connect(ph, pp)
                    forwarded = _force_close(head)              # 绝对路径形式，原样转发
                else:
                    u = urlparse(target.decode("latin-1"))
                    host, port = u.hostname, u.port or 80
                    upstream = _connect(host, port)
                    path = (u.path or "/") + (("?" + u.query) if u.query else "")
                    line = head.split(b"\r\n", 1)[0].decode("latin-1")
                    newline = re.sub(r"^[A-Z]+\s+\S+", f"{method} {path}", line, count=1)
                    forwarded = _force_close(newline.encode("latin-1") + b"\r\n"
                                             + head.split(b"\r\n", 1)[1])
                upstream.sendall(forwarded)
                _add_count(len(forwarded))                      # 请求头部
                # 转发响应并统计
                _relay_count(upstream, client, extra_up, extra)
        except Exception:
            pass
        finally:
            try:
                client.close()
            except OSError:
                pass


class _CountingProxy(socketserver.ThreadingMixIn, socketserver.TCPServer):
    allow_reuse_address = True
    daemon_threads = True


def start(real_proxy):
    """启动计数代理，返回 yt-dlp 应使用的代理地址"""
    global _PROXY_ADDR
    set_real_proxy(real_proxy)
    proxy = _CountingProxy(("127.0.0.1", 0), _Handler)
    _PROXY_ADDR = proxy.server_address
    threading.Thread(target=proxy.serve_forever, daemon=True).start()
    return get_proxy_url()
