#!/usr/bin/env bash
# Бэкап FenixCraft: бэкенд + админ-панель + сайт + конфиги Apache + сертификаты
# + скрипт автоустановки (со всеми зависимостями).
#
# Запуск вручную:   bash /opt/fenixcraft/backend/deploy/backup.sh
#                   → /opt/fenixcraft-backup-ГГГГММДД-ЧЧММ.tar.gz
# Еженедельно:      backup.sh --weekly  (cron, воскресенье 04:17)
#                   → /opt/fenixcraft-backup-weekly.tar.gz (старый затирается)
set -euo pipefail

WEEKLY=0
[ "${1:-}" = "--weekly" ] && WEEKLY=1

if [ "$WEEKLY" -eq 1 ]; then
  ARCHIVE="/opt/fenixcraft-backup-weekly.tar.gz"
else
  ARCHIVE="/opt/fenixcraft-backup-$(date +%Y%m%d-%H%M).tar.gz"
fi

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
DOMAIN="fenixcraft.ru"

echo "== Бэкап FenixCraft ($(date '+%Y-%m-%d %H:%M')) =="
[ -d /opt/fenixcraft/backend ] || { echo "Ошибка: нет /opt/fenixcraft/backend" >&2; exit 1; }
[ -d /var/www/html ] || { echo "Ошибка: нет /var/www/html" >&2; exit 1; }

INSTALL_SRC="$SCRIPT_DIR/install-fenixcraft.sh"
[ -f "$INSTALL_SRC" ] || { echo "Ошибка: нет $INSTALL_SRC" >&2; exit 1; }
# Копия нужна, только если скрипт лежит не в backend/deploy (например, в корне архива).
if [ "$INSTALL_SRC" != "$SCRIPT_DIR/install-fenixcraft.sh" ]; then
  cp "$INSTALL_SRC" "$SCRIPT_DIR/install-fenixcraft.sh"
fi
chmod +x "$SCRIPT_DIR/install-fenixcraft.sh"

# Служебная записка — живёт внутри backend/ и попадает в архив.
cat > /opt/fenixcraft/backend/BACKUP-INFO.txt <<EOF
FenixCraft backup $(date '+%Y-%m-%d %H:%M')$( [ "$WEEKLY" -eq 1 ] && echo ' (еженедельный, перезаписывается)' )
Хост: $(hostname)
Публичные IP: $(hostname -I 2>/dev/null || true)
Домен: ${DOMAIN}

Содержимое архива (пути от /):
  opt/fenixcraft/backend          — бэкенд + админ-панель: код, data/ (admin.db,
                                     totp.key, admin_password.txt, косметика),
                                     storage/ (моды), updates/ (сборки), catalog/,
                                     .env, Dockerfile, docker-compose.yml, deploy/
  var/www/html                    — сайт (index.html, assets/, download/)
  etc/apache2/sites-enabled/fenixcraft-443.conf   — HTTPS-винт (домен + прокси API)
  etc/apache2/sites-enabled/fenixcraft-8443.conf  — запасной HTTPS-порт 8443
  etc/apache2/sites-enabled/fenixcraft-ip.conf    — HTTP-винт (сайт + прокси API)
  etc/letsencrypt                 — сертификаты ${DOMAIN} (HTTPS поднимется сразу)
  install-fenixcraft.sh           — скрипт автоустановки (в корне архива)

Зависимости нового сервера ставит install-fenixcraft.sh:
  apache2 (+модули ssl/headers/proxy/proxy_http), docker.io, docker-compose-v2,
  certbot + python3-certbot-apache. Python-зависимости бэкенда ставятся внутри
  Docker-образа из requirements.txt при сборке контейнера.

Развёртывание на НОВОМ сервере (одной командой, от root):
  scp $(basename "$ARCHIVE") root@НОВЫЙ_СЕРВЕР:/opt/
  ssh root@НОВЫЙ_СЕРВЕР "bash -s -- /opt/$(basename "$ARCHIVE")" < install-fenixcraft.sh
  — или проще, если скрипт уже скопирован:
  bash /opt/fenixcraft/backend/deploy/install-fenixcraft.sh /opt/$(basename "$ARCHIVE")

ВНИМАНИЕ: архив содержит секреты (admin_password.txt, totp.key, .env с
GitHub-токеном, приватные ключи сертификатов). Храните и передавайте только
в доверенные места.
EOF

# Временный мусор и кэши в архив не кладём.
tar -czf "$ARCHIVE" \
  --exclude='__pycache__' --exclude='.pytest_cache' \
  --exclude='*.pyc' --exclude='*.part' \
  -C / \
  opt/fenixcraft/backend \
  var/www/html \
  etc/apache2/sites-enabled/fenixcraft-443.conf \
  etc/apache2/sites-enabled/fenixcraft-8443.conf \
  etc/apache2/sites-enabled/fenixcraft-ip.conf \
  etc/letsencrypt \
  -C "$SCRIPT_DIR" install-fenixcraft.sh

echo
echo "Готово: $ARCHIVE ($(du -h "$ARCHIVE" | cut -f1))"
echo "Верхний уровень архива:"
tar -tzf "$ARCHIVE" | awk -F/ '{print $1"/"$2}' | sort -u