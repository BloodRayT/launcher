#!/usr/bin/env bash
# Развёртывание FenixCraft «под ноль» на новом сервере (Ubuntu 24.04+/Debian 12+).
#
# Запуск от root:
#   bash install-fenixcraft.sh /opt/fenixcraft-backup-ГГГГММДД-ЧЧММ.tar.gz
#
# Что делает:
#   1. Распаковывает архив бэкапа в / (бэкенд+админка, сайт, конфиги Apache, сертификаты)
#   2. Ставит зависимости: apache2 (+ssl/headers/proxy/proxy_http), docker.io,
#      docker-compose-v2, certbot
#   3. Привязывает Apache ко всем интерфейсам (в бэкапе — старые IP сервера)
#   4. Выпускает сертификат Let's Encrypt для fenixcraft.ru, если его нет
#   5. Собирает и поднимает контейнер бэкенда, проверяет здоровье
set -euo pipefail

ARCHIVE="${1:-}"
DOMAIN="fenixcraft.ru"
BACKEND_DIR="/opt/fenixcraft/backend"
WEB_ROOT="/var/www/html"

log()  { printf '\n== %s\n' "$*"; }
fail() { printf '\nОшибка: %s\n' "$*" >&2; exit 1; }

[ "$(id -u)" -eq 0 ] || fail "Запустите от root."

# --- 1. Распаковка архива ---------------------------------------------------
if [ -n "$ARCHIVE" ]; then
  [ -f "$ARCHIVE" ] || fail "Архив не найден: $ARCHIVE"
  log "Распаковка $ARCHIVE → /"
  tar -xzf "$ARCHIVE" -C /
  rm -f /install-fenixcraft.sh   # копия из корня архива не нужна
fi
[ -d "$BACKEND_DIR" ] || fail "Нет $BACKEND_DIR — передайте архив бэкапа первым аргументом."
[ -d "$WEB_ROOT" ]    || fail "Нет $WEB_ROOT — передайте архив бэкапа первым аргументом."

# --- 2. Зависимости ----------------------------------------------------------
log "Установка зависимостей: apache2, docker.io, docker-compose-v2, certbot"
export DEBIAN_FRONTEND=noninteractive
apt-get update -y
apt-get install -y apache2 docker.io docker-compose-v2 certbot python3-certbot-apache curl openssl

command -v docker >/dev/null 2>&1 || fail "docker не установился."
docker compose version >/dev/null 2>&1 || fail "плагин docker compose недоступен."

# --- 3. Apache ---------------------------------------------------------------
log "Apache: модули ssl, headers, proxy, proxy_http"
a2enmod ssl headers proxy proxy_http >/dev/null

log "Apache: порты — все интерфейсы (в бэкапе привязка к старым IP)"
cat > /etc/apache2/ports.conf <<'EOF'
Listen 80

<IfModule ssl_module>
	Listen 443
</IfModule>

<IfModule mod_gnutls.c>
	Listen 443
</IfModule>
EOF

# HTTP-винт в бэкапе сохранён с конкретным IP старого сервера — делаем
# универсальным: любой хост на :80, домен и www как ServerName.
IP_CONF=/etc/apache2/sites-enabled/fenixcraft-ip.conf
if [ -f "$IP_CONF" ]; then
  sed -i -E 's|<VirtualHost [0-9.]+:[0-9]+>|<VirtualHost *:80>|' "$IP_CONF"
  sed -i -E "s|ServerName [0-9.]+|ServerName ${DOMAIN}|" "$IP_CONF"
  grep -q 'ServerAlias' "$IP_CONF" || \
    sed -i -E "s|ServerName ${DOMAIN}|ServerName ${DOMAIN}\n    ServerAlias www.${DOMAIN}|" "$IP_CONF"
fi

# Дефолтный сайт привязан к чужому IP — отключаем, чтобы не конфликтовал.
a2dissite 000-default.conf >/dev/null 2>&1 || true
a2ensite fenixcraft-443.conf fenixcraft-8443.conf fenixcraft-ip.conf >/dev/null

# --- 4. Сертификат -----------------------------------------------------------
if [ ! -f "/etc/letsencrypt/live/${DOMAIN}/fullchain.pem" ]; then
  log "Нет сертификата Let's Encrypt для ${DOMAIN} — выпускаю"
  # Временный self-signed, чтобы Apache поднялся и configtest прошёл…
  mkdir -p "/etc/letsencrypt/live/${DOMAIN}"
  openssl req -x509 -nodes -newkey rsa:2048 -days 1 \
    -keyout "/etc/letsencrypt/live/${DOMAIN}/privkey.pem" \
    -out "/etc/letsencrypt/live/${DOMAIN}/fullchain.pem" \
    -subj "/CN=${DOMAIN}" >/dev/null 2>&1
  systemctl enable --now apache2
  systemctl restart apache2
  # …потом certbot заменяет его настоящим (нужна A-запись домена на этот сервер).
  certbot --apache -d "$DOMAIN" -d "www.$DOMAIN" \
    -m "admin@$DOMAIN" --non-interactive --agree-tos \
    --keep-until-expiring --redirect \
    || log "ПРЕДУПРЕЖДЕНИЕ: certbot не выпустил сертификат. Проверьте DNS (A-запись ${DOMAIN} → IP сервера) и повторите: certbot --apache -d $DOMAIN -d www.$DOMAIN"
fi

log "Apache: проверка конфига и перезапуск"
apache2ctl configtest
systemctl enable --now apache2
systemctl restart apache2

# --- 5. Бэкенд-контейнер -----------------------------------------------------
log "Docker: служба и сборка бэкенда"
systemctl enable --now docker
cd "$BACKEND_DIR"
docker compose up -d --build

# --- 6. Проверка здоровья ----------------------------------------------------
log "Проверка здоровья"
sleep 3
curl -fsS http://127.0.0.1:8000/api/launcher/health && echo "  ← контейнер :8000"
curl -fsS -H "Host: $DOMAIN" http://127.0.0.1/api/launcher/health && echo "  ← Apache :80"
IP="$(hostname -I | awk '{print $1}')"
curl -sk --resolve "$DOMAIN:443:$IP" "https://$DOMAIN/api/launcher/health" && echo "  ← Apache :443 ($DOMAIN → $IP)"

cat <<EOF

== Готово ==
Бэкенд:      https://${DOMAIN}/api/launcher/
Админ-панель: https://${DOMAIN}/api/launcher/panel
Сайт:        https://${DOMAIN}/

Не забудьте: A-записи ${DOMAIN} и www.${DOMAIN} должны указывать на этот сервер (${IP}).
Еженедельный бэкап (cron, вс 04:17): /opt/fenixcraft-backup-weekly.tar.gz
EOF