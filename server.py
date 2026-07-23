# -*- coding: utf-8 -*-
"""
2026届高三6班 · 青春升学地图 —— 后端服务（零依赖，仅用 Python 标准库）

功能：
  GET  /              返回地图页面（index.html）
  POST /upload        接收某所学校上传的校园照，集中存储（覆盖更新）
  GET  /api/images    返回 { "学校名": "/uploads/文件名" }，供前端轮询同步
  GET  /uploads/xxx   返回已上传的图片文件

运行：
  python server.py            # 默认 8000 端口
  PORT=9000 python server.py  # 自定义端口

局域网共享：运行后，同一 WiFi 下其他人用 http://你的内网IP:8000 打开即可。
公网部署：把本目录连同 uploads/ 一起部署到任意支持 Python 的云平台即可。
"""
import os
import re
import json
import base64
import socket
from http.server import BaseHTTPRequestHandler, HTTPServer, ThreadingHTTPServer
from urllib.parse import urlparse, quote, unquote


def get_local_ip():
    """返回本机在内网中的 IP，方便同一 WiFi 下的同学直接访问。"""
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.connect(('8.8.8.8', 80))
        ip = s.getsockname()[0]
    except Exception:
        ip = '127.0.0.1'
    finally:
        s.close()
    return ip

ROOT = os.path.dirname(os.path.abspath(__file__))
UPLOAD_DIR = os.path.join(ROOT, "uploads")
os.makedirs(UPLOAD_DIR, exist_ok=True)

HTML_FILE = "index.html"
MAX_SIZE = 8 * 1024 * 1024  # 8MB（手机拍的校园照常见偏大，放宽限制）

# ===== 简易访问口令（默认关闭：留空即无口令直接访问）=====
# 想重新加口令：启动时设置环境变量 ACCESS_CODE=你的口令 再运行 python server.py
ACCESS_CODE = os.environ.get("ACCESS_CODE", "")


def get_token_from_path(path):
    """从 URL query 取访问口令（支持 ?t= 或 ?token=）。"""
    from urllib.parse import parse_qs
    q = parse_qs(urlparse(path).query)
    vals = q.get('t') or q.get('token') or []
    return vals[0] if vals else ''


def token_ok(path):
    # 口令为空 = 关闭口令，任何人都可直接访问
    if not ACCESS_CODE:
        return True
    return get_token_from_path(path) == ACCESS_CODE


PASS_PAGE = """<!doctype html><html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>青春升学地图 · 访问口令</title>
<style>body{font-family:system-ui,"PingFang SC","Microsoft YaHei",sans-serif;background:#f5f7fa;display:flex;min-height:100vh;align-items:center;justify-content:center;margin:0}
.box{background:#fff;padding:28px 32px;border-radius:14px;box-shadow:0 8px 30px rgba(0,0,0,.08);text-align:center;width:88%;max-width:340px}
h1{font-size:18px;margin:0 0 6px} p{color:#888;font-size:13px;margin:0 0 18px}
input{width:100%;box-sizing:border-box;padding:12px;border:2px solid #e3e6ea;border-radius:10px;font-size:16px;text-align:center;margin-bottom:12px}
button{width:100%;padding:12px;border:0;border-radius:10px;background:#f5a623;color:#fff;font-size:16px;font-weight:600;cursor:pointer}
button:active{transform:scale(.98)} .err{color:#e74c3c;font-size:13px;min-height:18px;margin-bottom:8px}</style></head>
<body><div class="box"><h1>🔒 青春升学地图</h1><p>请输入访问口令</p>
<div class="err" id="err"></div>
<input id="pw" type="password" placeholder="访问口令" autocomplete="off" autofocus>
<button onclick="go()">进入</button></div>
<script>
function go(){var v=document.getElementById('pw').value.trim();if(!v){document.getElementById('err').textContent='请输入口令';return;}
sessionStorage.setItem('tk',v);location.href='/?t='+encodeURIComponent(v);}
document.getElementById('pw').addEventListener('keydown',function(e){if(e.key==='Enter')go();});
</script></body></html>"""


def parse_multipart(body, content_type):
    """手动解析 multipart/form-data，返回 {name: (filename, bytes)}。零外部依赖。"""
    m = re.search(r'boundary=([^;]+)', content_type or '')
    if not m:
        return {}
    boundary = m.group(1).strip().strip('"').encode()
    result = {}
    for part in body.split(b'--' + boundary):
        part = part.strip(b'\r\n')
        if not part or part == b'--':
            continue
        if b'\r\n\r\n' not in part:
            continue
        head, content = part.split(b'\r\n\r\n', 1)
        # 去掉 content 末尾可能残留的 \r\n
        if content.endswith(b'\r\n'):
            content = content[:-2]
        headers = {}
        for line in head.split(b'\r\n'):
            if b':' in line:
                k, v = line.split(b':', 1)
                headers[k.strip().lower()] = v.strip()
        cd = headers.get(b'content-disposition', b'')
        name_m = re.search(r'name="([^"]*)"', cd.decode('utf-8', 'ignore'))
        file_m = re.search(r'filename="([^"]*)"', cd.decode('utf-8', 'ignore'))
        if name_m:
            nm = name_m.group(1)
            fname = file_m.group(1) if file_m else None
            result[nm] = (fname, content)
    return result


def is_image(data):
    if data[:3] == b'\xff\xd8\xff':      # JPEG
        return '.jpg'
    if data[:8] == b'\x89PNG\r\n\x1a\n':  # PNG
        return '.png'
    if data[:4] == b'GIF8':              # GIF
        return '.gif'
    if data[:4] == b'RIFF' and data[8:12] == b'WEBP':  # WEBP
        return '.webp'
    return None


class Handler(BaseHTTPRequestHandler):
    server_version = "CampusMapServer/1.0"

    def _send(self, code, body, ctype="application/json; charset=utf-8"):
        if isinstance(body, str):
            body = body.encode('utf-8')
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def _send_file(self, fp, ctype):
        try:
            with open(fp, 'rb') as f:
                data = f.read()
        except Exception:
            self._send(404, json.dumps({"error": "not found"}))
            return
        self.send_response(200)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        p = urlparse(self.path)
        path = p.path
        if path in ('/', '/index.html'):
            if not token_ok(self.path):
                self._send(200, PASS_PAGE, "text/html; charset=utf-8")
                return
            fp = os.path.join(ROOT, HTML_FILE)
            if os.path.exists(fp):
                self._send_file(fp, "text/html; charset=utf-8")
            else:
                self._send(404, json.dumps({"error": "页面文件未找到：" + HTML_FILE}))
        elif path == '/api/images':
            if not token_ok(self.path):
                self._send(401, json.dumps({"error": "需要访问口令"}))
                return
            imgs = {}
            for fn in os.listdir(UPLOAD_DIR):
                if os.path.isfile(os.path.join(UPLOAD_DIR, fn)) and '.' in fn:
                    ext = fn.rsplit('.', 1)[1].lower()
                    if ext in ('jpg', 'jpeg', 'png', 'gif', 'webp'):
                        school = fn.rsplit('.', 1)[0]
                        imgs[school] = '/uploads/' + quote(fn)
            self._send(200, json.dumps(imgs, ensure_ascii=False))
        elif path.startswith('/uploads/'):
            if not token_ok(self.path):
                self._send(401, json.dumps({"error": "需要访问口令"}))
                return
            fn = unquote(path[len('/uploads/'):])
            fn = os.path.basename(fn)  # 防目录穿越
            fp = os.path.join(UPLOAD_DIR, fn)
            if os.path.isfile(fp):
                ext = fn.rsplit('.', 1)[1].lower() if '.' in fn else 'jpg'
                ctype = {'jpg': 'image/jpeg', 'jpeg': 'image/jpeg', 'png': 'image/png',
                         'gif': 'image/gif', 'webp': 'image/webp'}.get(ext, 'application/octet-stream')
                self._send_file(fp, ctype)
            else:
                self._send(404, json.dumps({"error": "图片不存在"}))
        else:
            self._send(404, json.dumps({"error": "not found"}))

    def do_POST(self):
        if not token_ok(self.path):
            self._send(401, json.dumps({"error": "需要访问口令"}))
            return
        p = urlparse(self.path)
        if p.path != '/upload':
            self._send(404, json.dumps({"error": "not found"}))
            return
        ctype = self.headers.get("Content-Type", "")
        try:
            length = int(self.headers.get("Content-Length", 0))
        except ValueError:
            length = 0
        if length <= 0 or "multipart/form-data" not in ctype:
            self._send(400, json.dumps({"error": "请求格式错误，需为 multipart/form-data"}))
            return
        body = self.rfile.read(length)
        if len(body) > MAX_SIZE + 1024:  # 留点头部余量
            self._send(413, json.dumps({"error": "图片过大（上限 8MB）"}))
            return
        parts = parse_multipart(body, ctype)
        school = (parts.get('school') or ('', b''))[1].decode('utf-8', 'ignore').strip()
        img_part = parts.get('image')
        if not school or not img_part or not img_part[1]:
            self._send(400, json.dumps({"error": "缺少 school 或 image 字段"}))
            return
        fname, data = img_part
        ext = is_image(data)
        if not ext:
            self._send(400, json.dumps({"error": "只支持 JPEG/PNG/GIF/WEBP 图片"}))
            return
        if len(data) > MAX_SIZE:
            self._send(413, json.dumps({"error": "图片过大（上限 8MB）"}))
            return
        # 以学校名为键存储（同校覆盖更新），文件名直接用原始校名（Windows 支持中文名）
        fp = os.path.join(UPLOAD_DIR, school + ext)
        with open(fp, 'wb') as f:
            f.write(data)
        self._send(200, json.dumps({"ok": True, "url": "/uploads/" + quote(school + ext)},
                                   ensure_ascii=False))

    def log_message(self, *args):
        pass  # 静默日志


if __name__ == "__main__":
    port = int(os.environ.get("PORT", 8000))
    srv = ThreadingHTTPServer(("0.0.0.0", port), Handler)
    lip = get_local_ip()
    print("✅ 青春升学地图服务已启动")
    print("   本机访问：  http://localhost:%d" % port)
    print("   局域网共享：同一 WiFi 下同学访问 http://%s:%d" % (lip, port))
    print("   内网穿透：  cpolar http %d  →  把生成的公网地址发到班级群" % port)
    print("   上传目录：  %s" % UPLOAD_DIR)
    print("   按 Ctrl+C 停止")
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        print("\n已停止")
