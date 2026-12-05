import subprocess
import time
import spaces
import gradio as gr
import uvicorn
from fastapi import FastAPI, Request, WebSocket
from fastapi.responses import Response
import httpx
import websockets
import asyncio

@spaces.GPU
def dummy_gpu():
    return "GPU Ready"

# Chạy ngầm Streamlit trên cổng nội bộ 8501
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

# Chuyển tiếp WebSocket để giao diện Streamlit tải được dữ liệu
@app.websocket("/{path:path}")
async def ws_proxy(websocket: WebSocket, path: str):
    await websocket.accept()
    query = f"?{websocket.url.query}" if websocket.url.query else ""
    uri = f"ws://127.0.0.1:8501/{path}{query}"
    async with websockets.connect(uri) as ws_backend:
        async def client_to_backend():
            try:
                while True:
                    data = await websocket.receive_text()
                    await ws_backend.send(data)
            except Exception:
                pass

        async def backend_to_client():
            try:
                while True:
                    data = await ws_backend.recv()
                    await websocket.send_text(data)
            except Exception:
                pass

        await asyncio.gather(client_to_backend(), backend_to_client())

# Chuyển tiếp HTTP thông thường
@app.api_route("/{path:path}", methods=["GET", "POST", "PUT", "DELETE", "OPTIONS", "HEAD"])
async def http_proxy(request: Request, path: str):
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
    gr.Markdown("Running")

gr.mount_gradio_app(app, demo, path="/hf_gradio")

if __name__ == "__main__":
    uvicorn.run(app, host="0.0.0.0", port=7860)
