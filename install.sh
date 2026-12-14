#!/bin/sh
# Первичная установка server: клонирует skeleton, создаёт .env, собирает каталог модулей.
# Повторный запуск безопасен: готовое не перезаписывается.
set -eu
umask 022
cd "$(dirname "$0")"

SKELETON_REPO=${SKELETON_REPO:-https://github.com/ant-Visor/skeleton.git}
PYTHON=${PYTHON:-python3}
ROOT=$(pwd -P)

set_env() {
  # set_env KEY VALUE DEFAULT: заменяет значение, только если оно пустое или осталось из .env.example
  current=$(grep "^$1=" .env | head -n 1 | cut -d= -f2- | tr -d '\r' || true)
  if [ -z "$current" ] || [ "$current" = "$3" ]; then
    KEY=$1 VAL=$2 awk 'BEGIN { FS = "=" } $1 == ENVIRON["KEY"] { print ENVIRON["KEY"] "=" ENVIRON["VAL"]; next } { print }' .env > .env.tmp
    mv .env.tmp .env
  fi
}

random_token() {
  if command -v openssl >/dev/null 2>&1; then
    openssl rand -hex 32
  else
    head -c 32 /dev/urandom | od -An -tx1 | tr -d ' \n'
  fi
}

if [ -d skeleton/.git ]; then
  echo "skeleton: уже установлен"
else
  git clone "$SKELETON_REPO" skeleton
fi

mkdir -p users state modules

if [ ! -f .env ]; then
  cp .env.example .env
  chmod 600 .env
  echo ".env: создан из .env.example"
fi
# Docker-демон принимает только абсолютные пути для монтирования из оркестратора
set_env HOST_USERS_DIR "$ROOT/users" /srv/ub/server/users
set_env HOST_SKELETON_DIR "$ROOT/skeleton" /srv/ub/server/skeleton
set_env ORCHESTRATOR_TOKEN "$(random_token)" replace-with-a-long-random-value

if [ ! -f modules.sources.json ]; then
  cp modules.sources.example.json modules.sources.json
  echo "modules.sources.json: создан из примера"
fi

missing=""
for key in BOT_TOKEN TELEGRAM_API_ID TELEGRAM_API_HASH; do
  value=$(grep "^$key=" .env | head -n 1 | cut -d= -f2- | tr -d '\r' || true)
  [ -n "$value" ] || missing="$missing $key"
done
webapp=$(grep "^WEBAPP_URL=" .env | head -n 1 | cut -d= -f2- | tr -d '\r' || true)
[ "$webapp" != "https://bot.example.com" ] || missing="$missing WEBAPP_URL"

if ! "$PYTHON" scripts/sync_modules.py; then
  echo >&2
  echo "Каталог модулей не собран (причина выше)." >&2
  echo "Для приватного источника spaceTW нужен deploy key и ssh-алиас github-spacetw; без него удали источник из modules.sources.json." >&2
  echo "Исправь и запусти ./install.sh ещё раз." >&2
  exit 1
fi

echo
[ -z "$missing" ] || echo "Заполни в .env:$missing"
echo "Затем: docker compose up -d --build"
