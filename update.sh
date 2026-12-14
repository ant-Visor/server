#!/bin/sh
# Обновление server, skeleton и каталога модулей. Воркеры пользователей не перезапускаются.
set -eu
cd "$(dirname "$0")"

main() {
  PYTHON=${PYTHON:-python3}
  before=$(git rev-parse HEAD)

  git pull --ff-only
  git -C skeleton pull --ff-only
  "$PYTHON" scripts/sync_modules.py

  # образ пересобирается только при изменении skeleton/requirements.txt, иначе берётся кэш
  docker compose build worker-image
  docker compose up -d --build
  # app/ смонтирован в контейнеры, поэтому после обновления server нужен перезапуск
  if [ "$before" != "$(git rev-parse HEAD)" ]; then
    docker compose restart web bot orchestrator
  fi

  echo "Готово. Запущенные воркеры работают на прежнем коде skeleton и модулей: пользователи обновляют их сами."
}

main "$@"
exit
