#!/bin/bash
# Starts both the Qwen severity server (port 7860) and the YOLO inference
# server (port 8001) in the same container.
#
# HuggingFace Spaces exposes port 7860 externally. The gateway (main.py)
# connects to the YOLO server via AI_INFERENCE_SERVER_URL (default :8001).
# YOLO connects to Qwen via VLM_SEVERITY_URL which defaults to localhost:7860.

set -e

echo "[START] Launching Qwen severity server on port 7860..."
python severity_api.py &
QWEN_PID=$!

echo "[START] Waiting for Qwen to be ready..."
for i in $(seq 1 60); do
    if curl -sf http://localhost:7860/health > /dev/null 2>&1; then
        echo "[START] Qwen severity server is ready."
        break
    fi
    sleep 2
done

echo "[START] Launching YOLO inference server on port 8001..."
AI_SERVER_PORT=8001 python ai_inference_server.py &
YOLO_PID=$!

echo "[START] Both servers are running."
echo "  Qwen  PID=$QWEN_PID  → port 7860"
echo "  YOLO  PID=$YOLO_PID  → port 8001"

# Keep the container alive; exit if either server dies
wait -n $QWEN_PID $YOLO_PID
echo "[ERROR] One of the servers exited. Shutting down."
kill $QWEN_PID $YOLO_PID 2>/dev/null || true
exit 1
