#!/bin/sh
# Обновление server, skeleton и модулей (git pull). Воркеры пользователей не перезапускаются.
set -eu
cd "$(dirname "$0")"

main() {
  before=$(git rev-parse HEAD)
  git pull --ff-only

  if [ -d skeleton/.git ]; then
    git -C skeleton pull --ff-only
  fi

  # образ пересобирается только при изменении skeleton/requirements.txt, иначе берётся кэш
  docker compose build worker-image
  docker compose up -d --build
  # app/ смонтирован в контейнеры, поэтому после обновления server нужен перезапуск
  if [ "$before" != "$(git rev-parse HEAD)" ]; then
    docker compose restart web bot orchestrator
  fi

  bash ./update_modules.sh
  echo "Готово. Воркеры не перезапущены, пользовательские копии модулей не обновлены."
}

main "$@"
exit
