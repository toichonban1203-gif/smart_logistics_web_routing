import subprocess
import time
import spaces
import gradio as gr
from fastapi import FastAPI, Request
from fastapi.responses import Response
import httpx

@spaces.GPU
def dummy_gpu():
    return "GPU Ready"

subprocess.Popen([
    "streamlit", "run", "main_app.py",
    "--server.port", "8501",
    "--server.address", "127.0.0.1",
    "--server.headless", "true",
    "--server.enableCORS", "false",
    "--server.enableXsrfProtection", "false"
])
time.sleep(3)

app = FastAPI()

@app.api_route("/{path:path}", methods=["GET", "POST", "PUT", "DELETE", "OPTIONS", "HEAD"])
async def proxy(request: Request, path: str):
    url = f"http://127.0.0.1:8501/{path}"
    if request.url.query:
        url += f"?{request.url.query}"
    async with httpx.AsyncClient() as client:
        req = client.build_request(
            request.method, url,
            headers={k: v for k, v in request.headers.items() if k.lower() != "host"},
            content=await request.body()
        )
        r = await client.send(req)
        return Response(content=r.content, status_code=r.status_code, headers=dict(r.headers))

with gr.Blocks() as demo:
    gr.Markdown("Loading...")

gr.mount_gradio_app(app, demo, path="/hf_health_check")

if __name__ == "__main__":
    import uvicorn
    uvicorn.run(app, host="0.0.0.0", port=7860)
