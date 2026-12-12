#!/usr/bin/env bash
# 우분투 24.04 서버에 공개 대시보드와 허니토큰 주소를 설치합니다.
# 사용법: sudo bash setup_ubuntu.sh [도메인]
# 도메인을 주지 않으면 서버 IP로 <IP>.sslip.io 주소를 만들어 씁니다.
# 다시 실행하면 코드만 새로 받고, 비밀키는 그대로 둡니다.
set -euo pipefail

REPO=https://github.com/project-mud-kr/project-mud.git
APP=/srv/mud
DOMAIN=${1:-}
if [ -z "$DOMAIN" ]; then
  IP=$(hostname -I | awk '{print $1}')
  DOMAIN="${IP//./-}.sslip.io"
fi

export DEBIAN_FRONTEND=noninteractive
# 새 서버는 처음 켜질 때 자동 업데이트가 돕니다. 끝날 때까지 기다립니다.
command -v cloud-init >/dev/null && cloud-init status --wait >/dev/null || true
while pgrep -x apt-get >/dev/null || pgrep -x dpkg >/dev/null || pgrep -f 'bin/unattended-upgrade( |$)' >/dev/null; do sleep 5; done
echo 'DPkg::Lock::Timeout "300";' > /etc/apt/apt.conf.d/90mud-lock-wait
apt-get update -q
apt-get install -yq python3-venv git curl gpg ufw debian-keyring debian-archive-keyring apt-transport-https

# Caddy: HTTPS 인증서를 자동으로 받아 주는 웹 서버
if ! command -v caddy >/dev/null; then
  curl -1sLf https://dl.cloudsmith.io/public/caddy/stable/gpg.key | gpg --dearmor -o /usr/share/keyrings/caddy-stable-archive-keyring.gpg
  curl -1sLf https://dl.cloudsmith.io/public/caddy/stable/debian.deb.txt > /etc/apt/sources.list.d/caddy-stable.list
  apt-get update -q
  apt-get install -yq caddy
fi

# 메모리가 작은 서버를 위해 1GB 스왑을 만듭니다.
if [ ! -f /swapfile ]; then
  fallocate -l 1G /swapfile && chmod 600 /swapfile && mkswap /swapfile && swapon /swapfile
  echo '/swapfile none swap sw 0 0' >> /etc/fstab
fi

# 앱은 로그인할 수 없는 전용 계정으로 돌립니다.
id mud >/dev/null 2>&1 || useradd --system --home "$APP" --shell /usr/sbin/nologin mud
root_dir() {
  [ -d "$1" ] && [ ! -L "$1" ] && [ "$(stat -c '%u:%a' -- "$1")" = 0:755 ]
}
if root_dir "$APP" && root_dir "$APP/.git"; then
  (umask 022 && git -C "$APP" pull --ff-only)
else
  # 이전 서비스 계정이 쓸 수 있었던 코드, Git 설정, 가상환경은 사용하지 않는다.
  stage=$(mktemp -d /srv/mud-install.XXXXXX)
  (umask 022 && git clone --depth 1 "$REPO" "$stage/app")
  if [ -e "$APP" ] || [ -L "$APP" ]; then
    if [ -L "$APP" ] || [ ! -d "$APP" ]; then
      echo '설치 위치가 일반 폴더가 아닙니다.' >&2
      exit 1
    fi
    for dir in data results; do
      if [ -L "$APP/$dir" ] || { [ -e "$APP/$dir" ] && [ ! -d "$APP/$dir" ]; }; then
        echo '자료와 결과 위치가 일반 폴더여야 합니다.' >&2
        exit 1
      fi
    done
    if systemctl is-active --quiet mud-web; then
      systemctl stop mud-web
    fi
    mv -T -- "$APP" "$stage/previous"
    for dir in data results; do
      if [ -d "$stage/previous/$dir" ]; then
        if [ -d "$stage/app/$dir" ]; then
          mv -T -- "$stage/app/$dir" "$stage/shipped-$dir"
        fi
        mv -T -- "$stage/previous/$dir" "$stage/app/$dir"
      fi
    done
  fi
  mv -T -- "$stage/app" "$APP"
  rmdir -- "$stage" 2>/dev/null || true
fi
if [ -e "$APP/.venv" ] || [ -L "$APP/.venv" ]; then
  root_dir "$APP/.venv" || { echo '가상환경은 root 소유여야 합니다.' >&2; exit 1; }
fi
(umask 022 && python3 -m venv "$APP/.venv")
# 웹 화면에는 이 세 가지만 필요합니다. 데이터 생성용 패키지는 설치하지 않습니다.
(umask 022 && "$APP/.venv/bin/pip" install -q --upgrade fastapi uvicorn jinja2)
for dir in data results; do
  if [ -L "$APP/$dir" ] || { [ -e "$APP/$dir" ] && [ ! -d "$APP/$dir" ]; }; then
    echo '자료와 결과 위치가 일반 폴더여야 합니다.' >&2
    exit 1
  fi
  install -d -m 0700 -o mud -g mud -- "$APP/$dir"
done

# 허니토큰 비밀키는 처음 한 번만 만들고 root만 읽게 합니다.
mkdir -p /etc/mud
if [ ! -f /etc/mud/env ]; then
  umask 077
  echo "MUD_HMAC_KEY=$(python3 -c 'import secrets; print(secrets.token_urlsafe(48))')" > /etc/mud/env
fi

cat > /etc/systemd/system/mud-web.service <<EOF
[Unit]
Description=Project MUD 공개 대시보드
After=network.target

[Service]
User=mud
UMask=0077
WorkingDirectory=$APP
EnvironmentFile=/etc/mud/env
ExecStart=$APP/.venv/bin/uvicorn mud.web:app --host 127.0.0.1 --port 8087 --no-access-log
Restart=on-failure
MemoryMax=300M
NoNewPrivileges=true
ProtectSystem=strict
ReadWritePaths=$APP/data $APP/results
ProtectHome=true
PrivateTmp=true

[Install]
WantedBy=multi-user.target
EOF

# Caddy는 접속 기록을 남기지 않습니다(허니토큰 주소가 기록에 남지 않게 함).
cat > /etc/caddy/Caddyfile <<EOF
$DOMAIN {
	header {
		Strict-Transport-Security "max-age=31536000"
		X-Content-Type-Options "nosniff"
		X-Frame-Options "DENY"
		Referrer-Policy "no-referrer"
	}
	@admin path /admin /admin/*
	handle @admin {
		respond 404
	}
	handle {
		reverse_proxy 127.0.0.1:8087
	}
}
EOF

# 바깥에서는 SSH와 웹(80, 443)만 열어 둡니다.
ufw allow OpenSSH >/dev/null
ufw allow 80/tcp >/dev/null
ufw allow 443/tcp >/dev/null
ufw --force enable >/dev/null

systemctl daemon-reload
systemctl enable --now mud-web
systemctl restart mud-web
caddy validate --config /etc/caddy/Caddyfile --adapter caddyfile
systemctl reload caddy || systemctl restart caddy

echo "설치 완료: https://$DOMAIN/"
