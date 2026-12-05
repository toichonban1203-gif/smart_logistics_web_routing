import subprocess
import time
import spaces
import gradio as gr
from fastapi import FastAPI
from fastapi.responses import HTMLResponse

@spaces.GPU
def dummy_gpu():
    return "GPU Ready"

# Chạy ngầm Streamlit trên cổng 8501
subprocess.Popen([
    "streamlit", "run", "main_app.py",
    "--server.port", "8501",
    "--server.address", "127.0.0.1",
    "--server.headless", "true",
    "--server.enableCORS", "false",
    "--server.enableXsrfProtection", "false"
])
time.sleep(3)

# Dùng Gradio mount vào FastAPI để điều hướng thẳng sang Streamlit
app = FastAPI()

with gr.Blocks() as demo:
    gr.Markdown("Đang tải ứng dụng...")

@app.get("/", response_class=HTMLResponse)
def root():
    return """
    <html>
      <head>
        <meta http-equiv="refresh" content="0; url=/streamlit/" />
      </head>
      <body></body>
    </html>
    """

app = gr.mount_gradio_app(app, demo, path="/gradio")

if __name__ == "__main__":
    import uvicorn
    uvicorn.run(app, host="0.0.0.0", port=7860)
