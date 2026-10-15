# Use an official Python 3.10 slim image
FROM python:3.10-slim

# Install system dependencies required by OpenCV and PyTorch
RUN apt-get update && apt-get install -y \
    ffmpeg \
    libglib2.0-0 \
    libgomp1 \
    && rm -rf /var/lib/apt/lists/*


# Set up working directory
WORKDIR /code

# Copy and install python dependencies
COPY requirements.txt /code/requirements.txt
RUN pip install --no-cache-dir --upgrade -r /code/requirements.txt

# Create a non-root user (UID 1000 is required by Hugging Face Spaces)
RUN useradd -m -u 1000 user
USER user
ENV HOME=/home/user \
    PATH=/home/user/.local/bin:$PATH

# Set working directory inside user's home
WORKDIR $HOME/app

# Copy the YOLO inference server, Qwen severity server, weights, and startup script
COPY --chown=user:user ai_inference_server.py .
COPY --chown=user:user severity_api.py .
COPY --chown=user:user final_best.pt .
COPY --chown=user:user start.sh .

# Create the static folder for annotated video storage
RUN mkdir -p static

# Expose port 7860 (Hugging Face's default port)
EXPOSE 7860

# Both servers run via the startup script.
# YOLO runs on port 8001 internally; Qwen on port 7860 (HF default).
# The gateway (main.py) calls YOLO on 8001 via AI_INFERENCE_SERVER_URL.
# YOLO calls Qwen on 7860 via VLM_SEVERITY_URL.
CMD ["bash", "start.sh"]
