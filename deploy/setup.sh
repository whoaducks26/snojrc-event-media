#!/usr/bin/env bash
# One-time setup of SNOJRC Event Media on a fresh Ubuntu server (e.g. Oracle Cloud Always Free).
# Safe to run again: it keeps the existing password, photos and tags.
#
#   sudo bash setup.sh photos.example.com        # your own (sub)domain, pointed at this server
#   sudo bash setup.sh 140.238.12.34.sslip.io    # no domain? use the server's IP + .sslip.io
#
# Installs: the app (gunicorn, managed by systemd) behind Caddy, which handles HTTPS automatically.
set -euo pipefail

DOMAIN="${1:-}"
REPO="${REPO:-https://github.com/whoaducks26/snojrc-event-media.git}"
APP_DIR=/opt/snojrc
DATA_DIR=/srv/snojrc
ENV_FILE=/etc/snojrc.env

if [[ $EUID -ne 0 ]]; then
  echo "Please run with sudo:  sudo bash $0 <domain>"; exit 1
fi
if [[ -z "$DOMAIN" ]]; then
  echo "Usage: sudo bash $0 <domain>   e.g.  sudo bash $0 140.238.12.34.sslip.io"; exit 1
fi

echo "==> Installing system packages"
export DEBIAN_FRONTEND=noninteractive
apt-get update -q
apt-get install -y -q python3 python3-venv git curl gpg debian-keyring debian-archive-keyring \
  apt-transport-https iptables-persistent netfilter-persistent
if ! command -v caddy >/dev/null; then
  # Official Caddy package repository (https://caddyserver.com/docs/install#debian-ubuntu-raspbian)
  curl -1sLf https://dl.cloudsmith.io/public/caddy/stable/gpg.key \
    | gpg --dearmor --yes -o /usr/share/keyrings/caddy-stable-archive-keyring.gpg
  curl -1sLf https://dl.cloudsmith.io/public/caddy/stable/debian.deb.txt \
    > /etc/apt/sources.list.d/caddy-stable.list
  apt-get update -q
  apt-get install -y -q caddy
fi

# Small servers (e.g. the 1 GB "Micro" shape) need swap so resizing big photos can't run out of memory.
if [[ ! -f /swapfile ]] && (( $(awk '/MemTotal/ {print $2}' /proc/meminfo) < 4000000 )); then
  echo "==> Adding 2 GB swap"
  fallocate -l 2G /swapfile && chmod 600 /swapfile && mkswap /swapfile && swapon /swapfile
  echo '/swapfile none swap sw 0 0' >> /etc/fstab
fi

echo "==> Setting up app user and folders"
id snojrc &>/dev/null || useradd --system --home-dir "$DATA_DIR" --shell /usr/sbin/nologin snojrc
mkdir -p "$DATA_DIR/media" "$DATA_DIR/cache"
chown -R snojrc:snojrc "$DATA_DIR"

echo "==> Downloading the app"
if [[ -d "$APP_DIR/.git" ]]; then
  git -C "$APP_DIR" pull --ff-only
else
  git clone "$REPO" "$APP_DIR"
fi
python3 -m venv "$APP_DIR/.venv"
"$APP_DIR/.venv/bin/pip" install -q --upgrade pip
"$APP_DIR/.venv/bin/pip" install -q -r "$APP_DIR/requirements.txt"

if [[ ! -f "$ENV_FILE" ]]; then
  echo "==> Choose the admin password (used to log in and upload photos)"
  while true; do
    read -rsp "Admin password (at least 10 characters): " PW; echo
    read -rsp "Type it again: " PW2; echo
    if [[ "$PW" != "$PW2" ]]; then echo "They don't match, try again."; continue; fi
    if (( ${#PW} < 10 )); then echo "Too short, try again."; continue; fi
    case "$PW" in
      *[\"\'\\\ \$]*) echo "Please avoid quotes, backslashes, spaces and \$."; continue ;;
    esac
    break
  done
  (
    umask 077
    cat > "$ENV_FILE" <<EOF
ADMIN_PASSWORD=$PW
SECRET_KEY=$(python3 -c 'import secrets; print(secrets.token_hex(32))')
MEDIA_ROOT=$DATA_DIR/media
CACHE_ROOT=$DATA_DIR/cache
SECURE_COOKIES=1
BEHIND_PROXY=1
EOF
  )
  unset PW PW2
fi

echo "==> Installing the app service"
cat > /etc/systemd/system/snojrc.service <<EOF
[Unit]
Description=SNOJRC Event Media
After=network.target

[Service]
User=snojrc
Group=snojrc
WorkingDirectory=$APP_DIR
EnvironmentFile=$ENV_FILE
# Long timeout so big "Download all" zips have time to build.
ExecStart=$APP_DIR/.venv/bin/gunicorn --workers 2 --threads 4 --timeout 600 --bind 127.0.0.1:8000 main:app
Restart=always
RestartSec=3
PrivateTmp=true

[Install]
WantedBy=multi-user.target
EOF

echo "==> Configuring Caddy (HTTPS) for $DOMAIN"
cat > /etc/caddy/Caddyfile <<EOF
$DOMAIN {
	reverse_proxy 127.0.0.1:8000
}
EOF

echo "==> Opening ports 80 and 443 in the server firewall"
# Oracle's Ubuntu images block everything except SSH by default, even after opening the ports
# in the Oracle console, so both need to allow web traffic.
for port in 80 443; do
  iptables -C INPUT -p tcp --dport "$port" -j ACCEPT 2>/dev/null \
    || iptables -I INPUT -p tcp --dport "$port" -j ACCEPT
done
netfilter-persistent save >/dev/null

systemctl daemon-reload
systemctl enable --now snojrc
systemctl restart snojrc caddy

sleep 3
if curl -fsS -o /dev/null http://127.0.0.1:8000/; then
  echo
  echo "Done! Open https://$DOMAIN"
  echo "(The first visit can take up to a minute while the HTTPS certificate is issued.)"
else
  echo
  echo "The app did not start. See what went wrong with:  sudo journalctl -u snojrc -n 50"
  exit 1
fi
