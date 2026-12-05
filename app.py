import os
import spaces

@spaces.GPU
def dummy_gpu():
    pass

os.system("streamlit run main_app.py --server.port 7860 --server.address 0.0.0.0")
