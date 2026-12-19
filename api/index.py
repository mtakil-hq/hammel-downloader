import sys, os
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from main import app

@app.get("/debug-path")
def debug_path():
    return {"ok": True}

# Vercel بيبعت المسار من غير /api أحياناً، نصلحه
_orig = app.router
class _Fix:
    def __init__(self, inner): self.inner = inner
    async def __call__(self, scope, receive, send):
        if scope.get("type") == "http":
            p = scope.get("path", "")
            if p.startswith("/api/index"):
                scope["path"] = "/api" + p[len("/api/index"):]
            elif not p.startswith("/api/"):
                scope["path"] = "/api" + p
        await self.inner(scope, receive, send)
app = _Fix(app)
