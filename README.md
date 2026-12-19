# حمّل — موقع تحميل الفيديوهات من مواقع التواصل

مشروع متكامل يتكون من واجهة أمامية عربية متجاوبة (`static/index.html`) وخادم خلفي بـ **Python (FastAPI)** مبني على `yt-dlp` و `FFmpeg`.

## التشغيل السريع باستخدام Docker (الأسهل)

تأكد من تثبيت Docker، ثم داخل مجلد المشروع نفّذ:

```bash
docker compose up --build -d
```

بعدها افتح المتصفح على:
`http://localhost:8000`

## التشغيل بدون Docker (على جهازك مباشرة)

1. تأكد من تثبيت **Python 3.10+** و **FFmpeg** على النظام.
   - على Ubuntu/Debian: `sudo apt install ffmpeg`
   - على macOS: `brew install ffmpeg`
   - على Windows: `winget install Gyan.FFmpeg`

2. ثبّت المكتبات:
```bash
python -m venv venv
# Windows:
venv\Scripts\activate
# Linux / macOS:
source venv/bin/activate

pip install -r requirements.txt
```

3. شغّل الخادم:
```bash
uvicorn main:app --host 0.0.0.0 --port 8000
```

4. افتح المتصفح على `http://localhost:8000`.

## تحديث yt-dlp عند الحاجة

مواقع التواصل تغيّر بنيتها باستمرار، لذا يُنصح بتحديث `yt-dlp` بشكل دوري:

```bash
pip install -U yt-dlp
```

## ملاحظات الأمان والقانونية

- الخادم يحتوي على قائمة نطاقات مسموح بها (`ALLOWED_DOMAINS`) وحماية ضد SSRF وتحديد عدد الطلبات لكل IP (`RATE_LIMIT_MAX_REQUESTS`).
- عند النشر على الإنترنت، ضع Nginx أو Caddy أمام الخادم لتفعيل شهادة **HTTPS** وتحديد `ALLOWED_ORIGINS` لنطاق موقعك فقط.
- الموقع مخصص لتحميل الفيديوهات العامة وغير المحمية فقط ولا يدعم تجاوز أنظمة حماية الحقوق الرقمية (DRM) أو المحتوى الخاص.
