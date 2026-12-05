#!/bin/bash

# Navigate to the correct directory
cd /root/myserver
source venv/bin/activate

export GEMINI_API_KEY=<insert_your_api_key_Here>
export GEMINI_MODEL=gemini-3.1-flash-lite
export GOOGLE_APPLICATION_CREDENTIALS=/root/thejsonforvertex/key.json
export VERTEX_GEMINI_PROJECT=phoneai-497923
export VERTEX_GEMINI_LOCATION=us-central1
export VERTEX_GEMINI_MODEL=gemini-2.5-flash-lite

# Optional: Kill any existing instances to avoid port in-use errors
pkill -f "uvicorn servingcall:app"
pkill -f "ngrok http 8000"
pkill -f "tailscale funnel 8000"

# Start Uvicorn API
echo "Starting Uvicorn..."
nohup uvicorn servingcall:app --host 0.0.0.0 --port 8000 > uvicorn.log 2>&1 &

# Start ngrok
echo "Starting Ngrok..."
nohup ngrok http 8000 > ngrok.log 2>&1 &

# Start Tailscale Funnel
echo "Starting Tailscale Funnel..."
tailscale funnel --bg 8000

echo "All services started! Check uvicorn.log, ngrok.log, and tailscale.log for details."
