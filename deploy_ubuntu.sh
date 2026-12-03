#!/usr/bin/env bash
set -euo pipefail

APP_DIR="${1:-/opt/ehab_vps_bot}"
mkdir -p "$APP_DIR"
cd "$APP_DIR"

python3 -m venv .venv
source .venv/bin/activate
pip install --upgrade pip
pip install -r requirements-vps.txt

cat <<'EOF' > /etc/systemd/system/ehab-vps.service
[Unit]
Description=EHAB VPS & Telegram Bot Service (24/7)
After=network.target

[Service]
Type=simple
WorkingDirectory=/opt/ehab_vps_bot
Environment=PYTHONUNBUFFERED=1
ExecStart=/opt/ehab_vps_bot/.venv/bin/python /opt/ehab_vps_bot/app.py
Restart=always
RestartSec=5

[Install]
WantedBy=multi-user.target
EOF

systemctl daemon-reload
systemctl enable ehab-vps.service
systemctl restart ehab-vps.service
echo "✅ تم نشر وتشغيل خدمة EHAB VPS بنجاح على Ubuntu."
