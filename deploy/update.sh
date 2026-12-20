#!/bin/bash
# Раз в минуту (таймер gifts-update): новый коммит в main на GitHub → обновить код и перезапустить бота.
# Файл deploy/vps_enabled в репозитории решает, работает ли бот на этом сервере: "on" — запущен,
# иначе остановлен (чтобы бот не работал одновременно здесь и на Render).
set -u
# Всё в функции: bash разбирает её целиком до запуска, и git reset, меняющий этот файл, не ломает проход.
main() {
  APP=${GIFTS_APP:-/opt/gifts}
  USR=gifts
  BOT=gifts-bot
  cd "$APP" || return 1
  g() { sudo -u "$USR" git -C "$APP" "$@"; }
  old=$(g rev-parse HEAD)
  g fetch -q origin main || { echo "git fetch не удался"; return 0; }
  new=$(g rev-parse origin/main)
  changed=""
  if [ "$old" != "$new" ]; then
    files=$(g diff --name-only "$old" "$new")
    g reset -q --hard origin/main
    if echo "$files" | grep -qx 'requirements.txt'; then
      sudo -u "$USR" "$APP/venv/bin/pip" install -q -r "$APP/requirements.txt" || echo "pip install не удался"
    fi
    if echo "$files" | grep -q '^deploy/gifts-'; then
      install -m 644 "$APP/deploy/gifts-bot.service" "$APP/deploy/gifts-update.service" \
        "$APP/deploy/gifts-update.timer" /etc/systemd/system/
      systemctl daemon-reload
    fi
    echo "код обновлён: ${old:0:7} → ${new:0:7}"
    changed=1
  fi
  want=$(tr -d ' \r\n' < "$APP/deploy/vps_enabled" 2>/dev/null)
  if [ "$want" = "on" ]; then
    systemctl is-enabled -q "$BOT" || systemctl enable -q "$BOT"
    if ! systemctl is-active -q "$BOT"; then
      systemctl start "$BOT" && echo "бот запущен"
    elif [ -n "$changed" ]; then
      systemctl restart "$BOT" && echo "бот перезапущен на ${new:0:7}"
    fi
  else
    if systemctl is-active -q "$BOT"; then systemctl stop "$BOT" && echo "бот остановлен (vps_enabled != on)"; fi
    systemctl is-enabled -q "$BOT" && systemctl disable -q "$BOT"
  fi
}
main "$@"
exit 0
