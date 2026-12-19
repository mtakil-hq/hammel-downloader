from fastapi import FastAPI, Request
app = FastAPI()
@app.api_route("/{path:path}", methods=["GET","POST"])
def echo(path: str, request: Request):
    return {"path": path, "url": str(request.url)}
