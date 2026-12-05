import subprocess
import time
import spaces
import gradio as gr

@spaces.GPU
def dummy_gpu():
    return "GPU Ready"

# Chạy ngầm Streamlit trên cổng 8501
subprocess.Popen([
    "streamlit", "run", "main_app.py",
    "--server.port", "8501",
    "--server.address", "0.0.0.0",
    "--server.headless", "true"
])
time.sleep(3)

# Nhúng ứng dụng Streamlit vào giao diện Gradio trên cổng 7860 của Hugging Face
with gr.Blocks(fill_height=True) as demo:
    gr.HTML('<iframe src="http://localhost:8501" width="100%" height="900px" frameborder="0"></iframe>')

demo.launch(server_name="0.0.0.0", server_port=7860)
