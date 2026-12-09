#!/bin/bash
# One-time server setup for the task assistant (Ubuntu). Run from the app folder: bash deploy/setup.sh
set -e
APP_DIR="$(cd "$(dirname "$0")/.." && pwd)"
USER_NAME="$(whoami)"

# Same clock as the PC: reminders use local Indian time
sudo timedatectl set-timezone Asia/Kolkata

# 2 GB swap: the free server has only 1 GB of memory
if [ ! -f /swapfile ]; then
  sudo fallocate -l 2G /swapfile && sudo chmod 600 /swapfile && sudo mkswap /swapfile && sudo swapon /swapfile
  echo '/swapfile none swap sw 0 0' | sudo tee -a /etc/fstab
fi

sudo apt-get update -y
sudo apt-get install -y python3-venv python3-pip curl gnupg sqlite3

# ngrok from its official apt repository
if ! command -v ngrok >/dev/null; then
  curl -sSL https://ngrok-agent.s3.amazonaws.com/ngrok.asc | sudo tee /etc/apt/trusted.gpg.d/ngrok.asc >/dev/null
  echo "deb https://ngrok-agent.s3.amazonaws.com buster main" | sudo tee /etc/apt/sources.list.d/ngrok.list
  sudo apt-get update -y && sudo apt-get install -y ngrok
fi
mkdir -p ~/.config/ngrok && cp "$APP_DIR/deploy/ngrok.yml" ~/.config/ngrok/ngrok.yml && chmod 600 ~/.config/ngrok/ngrok.yml

cd "$APP_DIR"
python3 -m venv venv
venv/bin/pip install -q --upgrade pip
venv/bin/pip install -q -r requirements.txt
PUBLIC_URL=$(grep '^PUBLIC_URL=' .env | cut -d= -f2-)

sudo tee /etc/systemd/system/task-assistant.service >/dev/null <<UNIT
[Unit]
Description=WhatsApp task assistant
After=network-online.target
Wants=network-online.target
[Service]
User=$USER_NAME
WorkingDirectory=$APP_DIR
Environment=PYTHONUNBUFFERED=1 PYTHONIOENCODING=utf-8
ExecStart=$APP_DIR/venv/bin/python app.py
Restart=always
RestartSec=5
[Install]
WantedBy=multi-user.target
UNIT

sudo tee /etc/systemd/system/task-assistant-ngrok.service >/dev/null <<UNIT
[Unit]
Description=ngrok tunnel for the task assistant
After=network-online.target
Wants=network-online.target
[Service]
User=$USER_NAME
ExecStart=/usr/bin/ngrok http 5000 --url=$PUBLIC_URL --log stdout
Restart=always
RestartSec=5
[Install]
WantedBy=multi-user.target
UNIT

sudo systemctl daemon-reload
sudo systemctl enable task-assistant task-assistant-ngrok
echo "Setup done. Start with: sudo systemctl start task-assistant task-assistant-ngrok"
