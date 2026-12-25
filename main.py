"""
حمّل (Hammel) - خادم خلفي لتحميل الفيديوهات العامة من مواقع التواصل الاجتماعي
مبني باستخدام FastAPI و yt-dlp و FFmpeg.
"""

from __future__ import annotations

import ipaddress
import os
import re
import shutil
import socket
import tempfile
import threading
import time
import uuid
from collections import defaultdict, deque
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

import yt_dlp
from fastapi import BackgroundTasks, FastAPI, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse, Response
import json as _json
import urllib.request as _urlreq
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

BASE_DIR = Path(__file__).resolve().parent
STATIC_DIR = BASE_DIR / "static"

# النطاقات المسموح بها فقط (Allowlist) لمنع هجمات SSRF
ALLOWED_DOMAINS = (
    "youtube.com",
    "youtu.be",
    "m.youtube.com",
    "music.youtube.com",
    "tiktok.com",
    "vm.tiktok.com",
    "vt.tiktok.com",
    "instagram.com",
    "facebook.com",
    "fb.watch",
    "m.facebook.com",
    "x.com",
    "twitter.com",
    "t.co",
    "reddit.com",
    "redd.it",
    "v.redd.it",
    "vimeo.com",
    "dailymotion.com",
    "dai.ly",
    "pinterest.com",
    "pin.it",
    "soundcloud.com",
    "twitch.tv",
    "clips.twitch.tv",
    "threads.net",
)

# إعدادات الحماية والحدود
RATE_LIMIT_WINDOW_SEC = int(os.getenv("RATE_LIMIT_WINDOW_SEC", "60"))
RATE_LIMIT_MAX_REQUESTS = int(os.getenv("RATE_LIMIT_MAX_REQUESTS", "60"))
MAX_VIDEO_DURATION_SEC = int(os.getenv("MAX_VIDEO_DURATION_SEC", "10800"))  # ساعة كحد أقصى
MAX_FILESIZE_BYTES = int(os.getenv("MAX_FILESIZE_BYTES", str(2 * 1024 * 1024 * 1024)))  # 500MB

_rate_buckets: dict[str, deque[float]] = defaultdict(deque)
_download_slots = threading.BoundedSemaphore(int(os.getenv("MAX_CONCURRENT_DOWNLOADS", "2")))

app = FastAPI(title="حمّل API", version="1.0.0")

allowed_origins = [
    o.strip() for o in os.getenv("ALLOWED_ORIGINS", "*").split(",") if o.strip()
]
app.add_middleware(
    CORSMiddleware,
    allow_origins=allowed_origins,
    allow_credentials=False,
    allow_methods=["GET", "POST"],
    allow_headers=["Content-Type"],
)


class UrlRequest(BaseModel):
    url: str = Field(..., min_length=8, max_length=2048)


class DownloadRequest(BaseModel):
    url: str = Field(..., min_length=8, max_length=2048)
    format_type: str = Field(default="video", pattern="^(video|audio)$")
    height: int | None = Field(default=None, ge=144, le=2160)


def check_rate_limit(request: Request) -> None:
    """تحديد عدد الطلبات لكل IP لمنع الضغط المفرط على السيرفر."""
    if os.getenv("TRUST_PROXY_HEADERS") == "1":
        forwarded = request.headers.get("x-forwarded-for")
        client_ip = forwarded.split(",")[0].strip() if forwarded else "unknown"
    else:
        client_ip = request.client.host if request.client else "unknown"
    now = time.monotonic()
    bucket = _rate_buckets[client_ip]
    while bucket and now - bucket[0] > RATE_LIMIT_WINDOW_SEC:
        bucket.popleft()
    if len(bucket) >= RATE_LIMIT_MAX_REQUESTS:
        raise HTTPException(
            status_code=429,
            detail="تم تجاوز الحد المسموح من الطلبات. حاول مرة أخرى بعد دقيقة.",
        )
    bucket.append(now)


def _is_domain_allowed(hostname: str) -> bool:
    host = hostname.lower().rstrip(".")
    for domain in ALLOWED_DOMAINS:
        if host == domain or host.endswith("." + domain):
            return True
    return False


def _ensure_public_ip(hostname: str) -> None:
    """منع الاتصال بالعناوين الداخلية أو المحلية (SSRF Protection)."""
    try:
        infos = socket.getaddrinfo(hostname, None, proto=socket.IPPROTO_TCP)
    except socket.gaierror:
        raise HTTPException(
            status_code=400, detail="تعذر التحقق من نطاق الرابط. تأكد من صحته."
        )
    for info in infos:
        ip_str = info[4][0]
        try:
            ip_obj = ipaddress.ip_address(ip_str)
        except ValueError:
            continue
        if (
            ip_obj.is_private
            or ip_obj.is_loopback
            or ip_obj.is_link_local
            or ip_obj.is_multicast
            or ip_obj.is_reserved
        ):
            raise HTTPException(status_code=400, detail="الرابط غير مسموح به.")


def validate_url(raw_url: str) -> str:
    url = raw_url.strip()
    parsed = urlparse(url)
    if parsed.scheme not in ("http", "https") or not parsed.hostname:
        raise HTTPException(
            status_code=400,
            detail="من فضلك أدخل رابط صحيح يبدأ بـ http:// أو https://",
        )
    if not _is_domain_allowed(parsed.hostname):
        raise HTTPException(
            status_code=400,
            detail="هذه المنصة غير مدعومة حالياً. جرّب رابط من YouTube أو TikTok أو Instagram أو Facebook أو X.",
        )
    _ensure_public_ip(parsed.hostname)
    return url


def format_duration(seconds: int | float | None) -> str:
    if not seconds:
        return "—"
    total = int(seconds)
    hours, remainder = divmod(total, 3600)
    minutes, secs = divmod(remainder, 60)
    if hours > 0:
        return f"{hours}:{minutes:02d}:{secs:02d}"
    return f"{minutes}:{secs:02d}"


def format_size(size_bytes: int | float | None) -> str | None:
    if not size_bytes or size_bytes <= 0:
        return None
    mb = size_bytes / (1024 * 1024)
    if mb >= 1024:
        return f"{mb / 1024:.1f} GB"
    return f"{mb:.1f} MB"


def safe_filename(title: str, ext: str) -> str:
    cleaned = re.sub(r'[\\/*?:"<>|\r\n]+', "_", title or "hammel_video").strip(" ._")
    if not cleaned:
        cleaned = "hammel_video"
    return f"{cleaned[:80]}.{ext}"


def cleanup_dir(path: str) -> None:
    shutil.rmtree(path, ignore_errors=True)


def extract_video_info(url: str) -> dict[str, Any]:
    ydl_opts = {
        "quiet": True,
        "no_warnings": True,
        "noplaylist": True,
        "skip_download": True,
        "socket_timeout": 20,
        "extract_flat": False,
        **({"js_runtimes": {"node": {}}} if shutil.which("node") else {}),
        "extractor_args": {"youtube": {"player_client": ["mweb", "tv", "web_safari", "android_vr", "ios", "web"]}},
    }
    try:
        with yt_dlp.YoutubeDL(ydl_opts) as ydl:
            info = ydl.extract_info(url, download=False)
    except yt_dlp.utils.DownloadError as exc:
        msg = str(exc).lower()
        if "drm" in msg or "protected" in msg:
            raise HTTPException(
                status_code=403,
                detail="هذا الفيديو محمي بحقوق رقمية (DRM) ولا يمكن تحميله.",
            )
        if "private" in msg or "login" in msg or "sign in" in msg:
            raise HTTPException(
                status_code=403,
                detail="هذا الفيديو خاص أو يتطلب تسجيل الدخول. الموقع يدعم الفيديوهات العامة فقط.",
            )
        raise HTTPException(
            status_code=400,
            detail="تعذر قراءة بيانات الفيديو. تأكد أن الرابط عام وصحيح.",
        )

    if not info:
        raise HTTPException(status_code=400, detail="لم يتم العثور على بيانات للفيديو.")

    duration = info.get("duration")
    if duration and duration > MAX_VIDEO_DURATION_SEC:
        raise HTTPException(
            status_code=400,
            detail=f"مدة الفيديو أطول من الحد المسموح ({MAX_VIDEO_DURATION_SEC // 60} دقيقة).",
        )

    # تجميع الجودات المتاحة بدون تكرار
    formats_by_height: dict[int, dict[str, Any]] = {}
    for fmt in info.get("formats") or []:
        if fmt.get("drm") or fmt.get("has_drm"):
            continue
        vcodec = fmt.get("vcodec")
        height = fmt.get("height")
        if vcodec and vcodec != "none" and height and 144 <= height <= 2160:
            size = fmt.get("filesize") or fmt.get("filesize_approx")
            prev = formats_by_height.get(height)
            # تفضيل الصيغة ذات الحجم المعروف أو mp4
            score = (1 if fmt.get("ext") == "mp4" else 0) + (
                1 if fmt.get("acodec") and fmt.get("acodec") != "none" else 0
            )
            if not prev or score > prev["score"]:
                formats_by_height[height] = {
                    "height": int(height),
                    "label": f"{int(height)}p",
                    "ext": "MP4",
                    "size": format_size(size),
                    "score": score,
                }

    # سلم جودات كامل لحد أعلى جودة متاحة، عشان المستخدم يختار براحته
    ladder = [2160, 1440, 1080, 720, 480, 360, 240, 144]
    max_h = max(formats_by_height.keys()) if formats_by_height else 720
    video_formats = []
    for h in ladder:
        if h <= max_h:
            src = formats_by_height.get(h) or {}
            video_formats.append({
                "height": h,
                "label": f"{h}p",
                "ext": "MP4",
                "size": src.get("size"),
                "type": "video",
            })
    if not video_formats:
        video_formats.append({"height": 720, "label": "أفضل جودة", "ext": "MP4", "size": None, "type": "video"})

    return {
        "title": info.get("title") or "فيديو بدون عنوان",
        "thumbnail": info.get("thumbnail"),
        "duration": format_duration(duration),
        "uploader": info.get("uploader") or info.get("channel") or "",
        "platform": info.get("extractor_key") or "Web",
        "url": url,
        "formats": video_formats,
        "audio_available": True,
    }



# كل السيرفرات الشغالة، بالترتيب. لو يوتيوب حظر عنوان سيرفر،
# الطلب بيتنقل للسيرفر اللي بعده لحد ما واحد ينجح.
FALLBACK_BASES = [
    b.strip().rstrip("/") for b in os.getenv(
        "FALLBACK_BASES",
        "https://hammel-downloader-production.up.railway.app,"
        "https://hammel-downloader.apps.zeprun.dev,"
        "https://hammel-downloader.vercel.app",
    ).split(",") if b.strip()
]

def _is_youtube(url: str) -> bool:
    return any(d in url for d in ("youtube.com", "youtu.be"))

def _fallback(path: str, payload: dict, request: Request):
    """جرّب باقي السيرفرات واحد واحد. يرجع أول نجاح، أو None لو كلهم فشلوا."""
    tried = {h.strip() for h in request.headers.get("x-hammel-tried", "").split(",") if h.strip()}
    self_host = request.headers.get("host", "").split(":")[0]
    if self_host:
        tried.add(self_host)
    timeout = 90 if path == "/api/info" else 300
    for base in FALLBACK_BASES:
        host = urlparse(base).netloc or ""
        if host in tried:
            continue
        req = _urlreq.Request(base + path, data=_json.dumps(payload).encode(),
            headers={"Content-Type": "application/json",
                     "x-hammel-tried": ",".join(sorted(tried))}, method="POST")
        try:
            with _urlreq.urlopen(req, timeout=timeout) as r:
                if r.status == 200:
                    return r.status, r.headers.get_content_type(), r.read(), r.headers.get("Content-Disposition")
        except Exception:
            pass
        tried.add(host)
    return None

@app.get("/api/health")
def health() -> dict[str, str]:
    return {"status": "ok", "app": "حمّل"}


@app.get("/api/debug")
def debug_echo(request: Request):
    return {"path": request.url.path}

@app.post("/api/info")
def get_info(payload: UrlRequest, request: Request) -> JSONResponse:
    check_rate_limit(request)
    url = validate_url(payload.url)
    try:
        data = extract_video_info(url)
    except HTTPException:
        if _is_youtube(url):
            got = _fallback("/api/info", {"url": url}, request)
            if got:
                status, ctype, body, _ = got
                return Response(content=body, status_code=status, media_type=ctype)
        raise
    return JSONResponse(content=data)


@app.post("/api/download")
def download_video(
    payload: DownloadRequest,
    request: Request,
    background_tasks: BackgroundTasks,
) -> FileResponse:
    check_rate_limit(request)
    url = validate_url(payload.url)
    if not _download_slots.acquire(blocking=False):
        raise HTTPException(status_code=503, detail="الخادم مشغول حالياً، حاول بعد قليل.")
    try:
        return _download_locked(payload, url, background_tasks)
    except HTTPException:
        if _is_youtube(url):
            got = _fallback("/api/download", payload.model_dump(), request)
            if got:
                status, ctype, body, disp = got
                headers = {"Content-Disposition": disp} if disp else {}
                return Response(content=body, status_code=status, media_type=ctype, headers=headers)
        raise
    finally:
        _download_slots.release()


def _download_locked(payload, url, background_tasks):
    tmp_dir = tempfile.mkdtemp(prefix=f"hammel_{uuid.uuid4().hex[:8]}_")
    out_template = os.path.join(tmp_dir, "media.%(ext)s")

    common_opts: dict[str, Any] = {
        "quiet": True,
        "no_warnings": True,
        "noplaylist": True,
        "outtmpl": out_template,
        "socket_timeout": 30,
        "max_filesize": MAX_FILESIZE_BYTES,
        "match_filter": lambda info, *, incomplete: None if not info.get("duration") or info["duration"] <= MAX_VIDEO_DURATION_SEC else "duration too long",
        "restrictfilenames": True,
        **({"js_runtimes": {"node": {}}} if shutil.which("node") else {}),
        "extractor_args": {"youtube": {"player_client": ["mweb", "tv", "web_safari", "android_vr", "ios", "web"]}},
    }

    if payload.format_type == "audio":
        ydl_opts = {
            **common_opts,
            "format": "bestaudio/best",
            "postprocessors": [
                {
                    "key": "FFmpegExtractAudio",
                    "preferredcodec": "mp3",
                    "preferredquality": "192",
                }
            ],
        }
        target_ext = "mp3"
        media_type = "audio/mpeg"
    else:
        if payload.height and not shutil.which("ffmpeg"):
            fmt_selector = f"best[height<={payload.height}][ext=mp4]/best[height<={payload.height}]/best"
        elif payload.height:
            fmt_selector = (
                f"bestvideo[height<={payload.height}][ext=mp4]+bestaudio[ext=m4a]/"
                f"bestvideo[height<={payload.height}]+bestaudio/"
                f"best[height<={payload.height}]/best"
            )
        else:
            fmt_selector = (
                "bestvideo[ext=mp4]+bestaudio[ext=m4a]/bestvideo+bestaudio/best"
            )
        ydl_opts = {
            **common_opts,
            "format": fmt_selector,
            **({"merge_output_format": "mp4"} if shutil.which("ffmpeg") else {}),
        }
        target_ext = "mp4"
        media_type = "video/mp4"

    try:
        with yt_dlp.YoutubeDL(ydl_opts) as ydl:
            info = ydl.extract_info(url, download=True)
            title = (info or {}).get("title") or "hammel_video"
    except yt_dlp.utils.DownloadError as exc:
        cleanup_dir(tmp_dir)
        msg = str(exc).lower()
        if "file is larger than max-filesize" in msg:
            raise HTTPException(
                status_code=413,
                detail="حجم الملف أكبر من الحد المسموح به على الخادم.",
            )
        raise HTTPException(
            status_code=400,
            detail="تعذر تحميل الملف بهذه الجودة. جرّب جودة أقل أو تأكد أن الفيديو عام.",
        )
    except Exception:
        cleanup_dir(tmp_dir)
        raise HTTPException(
            status_code=500,
            detail="حدث خطأ غير متوقع أثناء معالجة الفيديو.",
        )

    files = [f for f in Path(tmp_dir).glob("*") if f.suffix not in (".part", ".ytdl", ".tmp")]
    if not files:
        cleanup_dir(tmp_dir)
        raise HTTPException(status_code=500, detail="لم يتم إنشاء الملف.")

    # اختيار الملف الناتج الأحدث
    downloaded_file = max(files, key=lambda p: p.stat().st_size)
    actual_ext = downloaded_file.suffix.lstrip(".") or target_ext
    filename = safe_filename(title, actual_ext)

    background_tasks.add_task(cleanup_dir, tmp_dir)
    return FileResponse(
        path=str(downloaded_file),
        media_type=media_type,
        filename=filename,
    )


if STATIC_DIR.exists():
    app.mount("/", StaticFiles(directory=str(STATIC_DIR), html=True), name="static")
