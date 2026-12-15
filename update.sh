#!/bin/sh
# Обновление server, skeleton и модулей (git pull). Воркеры пользователей не перезапускаются.
set -eu
cd "$(dirname "$0")"

main() {
  before=$(git rev-parse HEAD)
  git pull --ff-only

  for repo in skeleton modules/*/; do
    [ -d "$repo/.git" ] || continue
    git -C "$repo" pull --ff-only || echo "не обновлён: $repo" >&2
  done

  # образ пересобирается только при изменении skeleton/requirements.txt, иначе берётся кэш
  docker compose build worker-image
  docker compose up -d --build
  # app/ смонтирован в контейнеры, поэтому после обновления server нужен перезапуск
  if [ "$before" != "$(git rev-parse HEAD)" ]; then
    docker compose restart web bot orchestrator
  fi

  echo "Готово. Запущенные воркеры работают на прежнем коде: пользователи обновляют его сами."
}

main "$@"
exit
