#!/bin/bash
# Установка бота GiftSatteliteAdapter на VPS (Ubuntu 24.04), рядом с уже работающим htx-mexc. Запуск:
#   curl -fsSL https://raw.githubusercontent.com/ngimrngimr23-ctrl/GiftSatteliteAdapter/main/deploy/setup_vps.sh -o setup_gifts.sh && sudo bash setup_gifts.sh
# Что делает: кладёт код в /opt/gifts (свой пользователь gifts, свой venv), забирает ключи бота из Render
# (Render API key вводится здесь, в чат его слать не надо), ставит автообновление с GitHub (gifts-update).
# Бота НЕ запускает: его включает файл deploy/vps_enabled в репозитории — после остановки бота на Render,
# чтобы не работали две копии сразу. Повторный запуск безопасен.
# НЕ трогает: /opt/htx-mexc, службы htx-*, /etc/caddy/Caddyfile, /etc/htx-ops (страница логов уже отдаёт gifts-*).
# Аргумент (необязательно): имя или id сервиса на Render, если скрипт не найдёт его сам.
set -euo pipefail
REPO=https://github.com/ngimrngimr23-ctrl/GiftSatteliteAdapter.git
APP=/opt/gifts
USR=gifts
NAME=gifts
WANT_SERVICE="${1:-}"
[ "$(id -u)" = 0 ] || { echo "Запусти через sudo: sudo bash setup_gifts.sh"; exit 1; }
export DEBIAN_FRONTEND=noninteractive

# Ключ спрашиваем сразу, пока консоль активна: всё остальное идёт без участия человека.
RKEY=""
if [ ! -s "$APP/.env" ]; then
  printf "Вставь Render API key (символы не отображаются) и нажми Enter: "
  read -rs RKEY < /dev/tty; echo
  [ -n "$RKEY" ] || { echo "Ключ пустой — запусти скрипт ещё раз"; exit 1; }
fi

echo "== 1/5 Пакеты"
apt-get install -y -q python3-venv python3-pip git curl < /dev/null >/dev/null 2>&1 || {
  apt-get update -q >/dev/null; apt-get install -y -q python3-venv python3-pip git curl < /dev/null; }

echo "== 2/5 Код бота"
id "$USR" >/dev/null 2>&1 || useradd --system --create-home --home-dir "/home/$USR" --shell /usr/sbin/nologin "$USR"
[ -d "$APP/.git" ] || git clone -q "$REPO" "$APP"
chown -R "$USR:$USR" "$APP"
[ -x "$APP/venv/bin/python" ] || sudo -u "$USR" python3 -m venv "$APP/venv"
sudo -u "$USR" "$APP/venv/bin/pip" install -q --upgrade pip < /dev/null
sudo -u "$USR" "$APP/venv/bin/pip" install -q -r "$APP/requirements.txt" < /dev/null

echo "== 3/5 Ключи бота из Render"
if [ -s "$APP/.env" ]; then
  echo "  .env уже есть — оставляю как есть"
else
  RENDER_KEY="$RKEY" python3 - "$WANT_SERVICE" > "$APP/.env.tmp" <<'PY'
import json, os, sys, urllib.request
want, key = sys.argv[1].strip().lower(), os.environ["RENDER_KEY"]

def get(path):
    req = urllib.request.Request("https://api.render.com/v1" + path,
                                 headers={"Authorization": f"Bearer {key}", "Accept": "application/json"})
    return json.load(urllib.request.urlopen(req, timeout=30))

def pages(path):
    cursor = None
    while True:
        sep = "&" if "?" in path else "?"
        rows = get(f"{path}{sep}limit=100" + (f"&cursor={cursor}" if cursor else ""))
        yield from rows
        if len(rows) < 100:
            return
        cursor = rows[-1]["cursor"]

services = [r["service"] for r in pages("/services")]
if want:
    found = [s for s in services if want in (s["id"].lower(), s["name"].lower())]
else:
    # сервис этого бота — тот, что собирается из репозитория GiftSatteliteAdapter
    found = [s for s in services if "giftsatteliteadapter" in (s.get("repo") or "").lower()]
if len(found) != 1:
    names = ", ".join(f'{s["name"]} ({s["id"]})' for s in services) or "нет ни одного"
    sys.exit(f"  !! Не смог однозначно найти сервис бота (нашлось {len(found)}). Сервисы в аккаунте: {names}\n"
             f"  Запусти ещё раз с именем сервиса: sudo bash setup_gifts.sh <имя>")
svc = found[0]
print(f"  сервис Render: {svc['name']} ({svc['id']}), приостановлен: {svc.get('suspended')}", file=sys.stderr)

out = {}
# группы переменных (Environment Groups), привязанные к сервису, — если они есть
try:
    for g in pages("/env-groups"):
        g = g.get("envGroup", g)
        if svc["id"] in [l.get("id") for l in g.get("serviceLinks") or []]:
            for v in get(f"/env-groups/{g['id']}").get("envVars") or []:
                out[v["key"]] = v["value"]
except Exception as e:
    print(f"  (группы переменных не прочитал: {type(e).__name__} — если их не было, это нормально)", file=sys.stderr)
for r in pages(f"/services/{svc['id']}/env-vars"):
    out[r["envVar"]["key"]] = r["envVar"]["value"]

for k in ("PYTHON_VERSION", "PORT"):  # настройки Render; порт ниже ставится свой
    out.pop(k, None)
for k, v in out.items():
    # systemd не превращает \n обратно в перенос строки, поэтому JSON (ACCOUNTS_JSON бывает
    # записан в несколько строк) кладём одной строкой — переносы в нём только пробелы
    try:
        if v.lstrip()[:1] in "[{":
            v = json.dumps(json.loads(v), ensure_ascii=False, separators=(",", ":"))
    except ValueError:
        pass
    v = v.replace("\\", "\\\\").replace('"', '\\"').replace("\n", "\\n")
    print(f'{k}="{v}"')
print(f"  перенесено переменных: {len(out)} ({', '.join(sorted(out))})", file=sys.stderr)
missing = [k for k in ("TG_BOT_TOKEN", "ACCOUNTS_JSON", "UPSTASH_REDIS_REST_URL", "UPSTASH_REDIS_REST_TOKEN")
           if k not in out]
if missing:
    print(f"  !! нет обязательных: {', '.join(missing)}", file=sys.stderr)
PY
  mv "$APP/.env.tmp" "$APP/.env"
fi
unset RKEY

# Порт health-сервера: 10000 занят htx-mexc. Берём первый свободный с 10001 и держим его в .env.
PORT=$(sed -n 's/^PORT="\{0,1\}\([0-9]*\)"\{0,1\}$/\1/p' "$APP/.env" | tail -1)
if [ -z "$PORT" ]; then
  PORT=10001
  while ss -ltnH "sport = :$PORT" | grep -q .; do PORT=$((PORT + 1)); done
  echo "PORT=\"$PORT\"" >> "$APP/.env"
fi
chown "$USR:$USR" "$APP/.env"; chmod 600 "$APP/.env"
echo "  порт health-сервера: $PORT"

echo "== 4/5 Службы"
install -m 644 "$APP/deploy/$NAME-bot.service" "$APP/deploy/$NAME-update.service" \
  "$APP/deploy/$NAME-update.timer" /etc/systemd/system/
systemctl daemon-reload
systemctl enable -q --now "$NAME-update.timer"
systemctl start "$NAME-update.service" || true  # первый проход сразу: включит бота, если vps_enabled = on

echo "== 5/5 Доступ к сервисам с этого сервера"
# .env не исполняем (в значениях могут быть $ и кавычки) — достаём только два адреса
envv() { sed -n "s/^$1=\"\(.*\)\"$/\1/p" "$APP/.env" | tail -1; }
check() { printf '  %-14s %s\n' "$1" "$(curl -s -o /dev/null -m 10 -w '%{http_code}' "$2" || true)"; }
check Telegram https://api.telegram.org/
GAPI=$(envv GIFT_API_BASE_URL)
check Gift-API "${GAPI:-$(sed -n 's/^BASE_URL = "\(.*\)".*/\1/p' "$APP/api_client.py")}"
UPS=$(envv UPSTASH_REDIS_REST_URL)
if [ -n "$UPS" ]; then check Upstash "$UPS"; fi
check Fragment https://nft.fragment.com/
check GitHub https://api.github.com/

echo
echo "================ ГОТОВО ================"
echo "Пришли Claude (это не секреты): строки «перенесено переменных» и проверки доступа выше."
echo "Бот пока НЕ запущен: Claude включит его после остановки бота на Render."
echo "Состояние: $(systemctl is-active $NAME-bot) / таймер обновления: $(systemctl is-active $NAME-update.timer)"
