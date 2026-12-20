"""
MD downloader service — yt-dlp wrapper.
Endpoints:
  GET /health
  POST /resolve  {url}            -> {title, duration, thumb, formats:[{id,label,ext,size}]}
  GET  /stream?url=&fid=&name=    -> streams the media with Range support
Runs anywhere Python runs (Hugging Face Space / Render / Koyeb / a PC).
"""
import os
import re
import json
import urllib.parse
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import yt_dlp

UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/121.0.0.0 Safari/537.36"
ALLOWED = re.compile(r"(facebook\.com|fb\.watch|fb\.me|instagram\.com|tiktok\.com|twitter\.com|x\.com|vimeo\.com|reddit\.com|redd\.it|pinterest\.com|youtube\.com|youtu\.be)$", re.I)


def opts(**extra):
    o = {
        "quiet": True,
        "no_warnings": True,
        "noplaylist": True,
        "skip_download": True,
        "http_headers": {"User-Agent": UA, "Accept-Language": "ar,en-US;q=0.9,en;q=0.8"},
        "extractor_args": {"facebook": {"tab": ["videos"]}},
    }
    o.update(extra)
    return o


def resolve(url):
    with yt_dlp.YoutubeDL(opts()) as ydl:
        info = ydl.extract_info(url, download=False)
    if info.get("_type") == "playlist":
        entries = [e for e in (info.get("entries") or []) if e]
        if not entries:
            raise RuntimeError("no video found")
        info = entries[0]
    formats = []
    for f in info.get("formats") or []:
        if not f.get("url") or " " in str(f.get("format_id") or ""):
            continue
        vcodec = f.get("vcodec") or "none"
        acodec = f.get("acodec") or "none"
        if vcodec == "none" and acodec == "none":
            # بعض المواقع مش بتقول نوع الكوديك - نعتبرها فيديو كامل
            vcodec = acodec = "unknown"
        if f.get("vcodec") == "none" and (f.get("acodec") in (None, "none")):
            pass
        height = f.get("height") or 0
        note = (f.get("format_note") or "").strip()
        video_only = (vcodec not in ("none", "unknown")) and (acodec == "none")
        if video_only:
            kind = "video"
            label = (f"{height}p فيديو بدون صوت" if height else "فيديو بدون صوت")
        elif vcodec != "none" and acodec != "none":
            if height:
                label = f"{height}p"
            elif note and note.lower() not in ("video", "sd", "hd"):
                label = note
            else:
                label = {"sd": "جودة عادية", "hd": "جودة عالية"}.get(str(f.get("format_id")).lower(), note or str(f.get("format_id") or "فيديو").upper())
            kind = "av"
        elif vcodec != "none":
            kind, label = "video", (f"{height}p فيديو" if height else "فيديو بدون صوت")
        else:
            kind, label = "audio", "صوت فقط"
        formats.append({
            "id": f.get("format_id"),
            "label": label,
            "kind": kind,
            "ext": f.get("ext") or "mp4",
            "height": height,
            "size": f.get("filesize") or f.get("filesize_approx"),
            "proto": f.get("protocol") or "https",
        })
    # الأفضل: اللي بالصوت الأول وبتدرج تنازلي
    rank = {"av": 0, "video": 1, "audio": 2}
    formats.sort(key=lambda x: (rank[x["kind"]], -(x["height"] or 0)))
    # شيل التكرار بنفس (النوع + الارتفاع)
    seen, uniq = set(), []
    for f in formats:
        k = (f["kind"], f["height"], f["ext"], f["id"]) if not f["height"] else (f["kind"], f["height"], f["ext"])
        if k in seen:
            continue
        seen.add(k)
        uniq.append(f)
    return {
        "title": info.get("title") or "فيديو",
        "uploader": info.get("uploader") or info.get("channel") or "",
        "duration": info.get("duration") or 0,
        "thumb": info.get("thumbnail") or "",
        "formats": uniq[:12],
    }


def direct_url(url, fid):
    with yt_dlp.YoutubeDL(opts()) as ydl:
        info = ydl.extract_info(url, download=False)
    if info.get("_type") == "playlist":
        info = [e for e in (info.get("entries") or []) if e][0]
    for f in info.get("formats") or []:
        if str(f.get("format_id")) == str(fid) and f.get("url"):
            return f["url"], f.get("http_headers") or {}
    if info.get("url"):
        return info["url"], info.get("http_headers") or {}
    raise RuntimeError("format not found")


class H(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *a):
        pass

    def _json(self, obj, code=200):
        body = json.dumps(obj, ensure_ascii=False).encode()
        self.send_response(code)
        self.send_header("content-type", "application/json; charset=utf-8")
        self.send_header("content-length", str(len(body)))
        self.send_header("access-control-allow-origin", "*")
        self.send_header("cache-control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def _err(self, msg, code=400):
        self._json({"error": msg}, code)

    def do_OPTIONS(self):
        self.send_response(204)
        self.send_header("access-control-allow-origin", "*")
        self.send_header("access-control-allow-headers", "content-type, x-md, range")
        self.send_header("access-control-allow-methods", "GET,POST,OPTIONS")
        self.send_header("access-control-max-age", "86400")
        self.send_header("content-length", "0")
        self.end_headers()

    def do_GET(self):
        u = urllib.parse.urlparse(self.path)
        q = urllib.parse.parse_qs(u.query)
        if u.path == "/health":
            return self._json({"ok": True})
        if u.path == "/stream":
            return self.stream(q)
        return self._err("not found", 404)

    def do_POST(self):
        u = urllib.parse.urlparse(self.path)
        if u.path != "/resolve":
            return self._err("not found", 404)
        try:
            n = int(self.headers.get("content-length") or 0)
            data = json.loads(self.rfile.read(n) or b"{}")
        except Exception:
            return self._err("bad json")
        url = (data.get("url") or "").strip()
        host = urllib.parse.urlparse(url).hostname or ""
        if not ALLOWED.search(host):
            return self._err("unsupported host", 422)
        try:
            return self._json(resolve(url))
        except Exception as e:
            return self._err(str(e)[:300], 502)

    def stream(self, q):
        url = (q.get("url") or [""])[0]
        fid = (q.get("fid") or [""])[0]
        name = (q.get("name") or ["video.mp4"])[0]
        host = urllib.parse.urlparse(url).hostname or ""
        if not ALLOWED.search(host):
            return self._err("unsupported host", 422)
        import tempfile, shutil
        tmp = tempfile.mkdtemp()
        path = None
        try:
            sel = fid or "best"
            if fid:
                # لو الفورمت فيديو بس، نضيف الصوت ونعمل دمج (محتاج ffmpeg)
                sel = f"{fid}+bestaudio/{fid}/best"
            o = opts(format=sel, outtmpl=os.path.join(tmp, "out.%(ext)s"),
                     skip_download=False, noprogress=True, merge_output_format="mp4")
            with yt_dlp.YoutubeDL(o) as ydl:
                info = ydl.extract_info(url, download=True)
                if info.get("_type") == "playlist":
                    info = [e for e in (info.get("entries") or []) if e][0]
                path = ydl.prepare_filename(info)
                if not os.path.exists(path):
                    cands = [os.path.join(tmp, x) for x in os.listdir(tmp)]
                    path = cands[0] if cands else None
        except Exception as e:
            shutil.rmtree(tmp, ignore_errors=True)
            return self._err("download failed: " + str(e)[:250], 502)
        if not path or not os.path.exists(path):
            shutil.rmtree(tmp, ignore_errors=True)
            return self._err("download produced no file", 502)
        size = os.path.getsize(path)
        ext = os.path.splitext(path)[1].lstrip(".") or "mp4"
        if not os.path.splitext(name)[1]:
            name = name + "." + ext
        ctype = "video/mp4" if ext in ("mp4", "m4v") else ("audio/mpeg" if ext == "mp3" else "application/octet-stream")
        start_b, end_b = 0, size - 1
        rng = self.headers.get("range")
        code = 200
        if rng and rng.startswith("bytes="):
            part = rng.split("=", 1)[1].split(",")[0]
            a, _, b = part.partition("-")
            if a.strip():
                start_b = int(a)
                if b.strip():
                    end_b = min(int(b), size - 1)
            code = 206
        length = end_b - start_b + 1
        self.send_response(code)
        self.send_header("content-type", ctype)
        self.send_header("content-length", str(length))
        self.send_header("accept-ranges", "bytes")
        if code == 206:
            self.send_header("content-range", f"bytes {start_b}-{end_b}/{size}")
        self.send_header("access-control-allow-origin", "*")
        self.send_header("access-control-expose-headers", "content-length,content-range,accept-ranges,content-disposition")
        self.send_header("content-disposition", "attachment; filename*=UTF-8''" + urllib.parse.quote(name))
        self.end_headers()
        try:
            with open(path, "rb") as fh:
                fh.seek(start_b)
                left = length
                while left > 0:
                    chunk = fh.read(min(262144, left))
                    if not chunk:
                        break
                    self.wfile.write(chunk)
                    left -= len(chunk)
        except Exception:
            pass
        finally:
            shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    port = int(os.environ.get("PORT", "7860"))
    ThreadingHTTPServer(("0.0.0.0", port), H).serve_forever()
