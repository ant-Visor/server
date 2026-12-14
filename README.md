# UB Server

[English](README.en.md)

Многопользовательский сервер userbot-ов. Пользователь пишет `/start` управляющему боту, открывает Mini App и входит в свой Telegram-аккаунт, после этого сервер запускает для него отдельный Docker-контейнер (воркер) со `skeleton`.

Сервисы compose:

- `bot` - управляющий бот (aiogram), открывает Mini App.
- `web` - API Mini App и вход через Telethon.
- `orchestrator` - запускает воркеров, единственный сервис с доступом к Docker-сокету.
- воркеры `ub-user-<id>` - по одному контейнеру на пользователя, создаются оркестратором.

TLS не входит в проект: его делает отдельный репозиторий [caddy](https://github.com/ant-Visor/caddy) (или готовый nginx).

## Структура

```text
server/                 репозиторий server
├── skeleton/           клон skeleton (git, игнорируется server)
├── modules/            каталог модулей, собирается scripts/sync_modules.py
├── .modules-src/       клоны источников модулей (служебная папка)
├── users/<id>/         данные пользователей: data/ (сессия) и modules/
├── state/              база управляющего сервиса
├── .env                настройки (не в git)
└── modules.sources.json  список репозиториев с модулями (не в git)
```

Код не вшит в образы: `skeleton` и `app/` монтируются в контейнеры, образ воркера содержит только Python и зависимости. Образ пересобирается только при смене `skeleton/requirements.txt`.

## Установка

Нужны `git`, `python3`, Docker с compose и домен с HTTPS (см. caddy).

```sh
git clone https://github.com/ant-Visor/server.git
cd server
./install.sh
```

Скрипт клонирует `skeleton`, создаёт `.env` (абсолютные `HOST_USERS_DIR` и `HOST_SKELETON_DIR` и `ORCHESTRATOR_TOKEN` подставляются сами), создаёт `modules.sources.json` и собирает каталог `modules/`. Повторный запуск безопасен.

Затем заполни `.env` (`BOT_TOKEN`, `TELEGRAM_API_ID`, `TELEGRAM_API_HASH`, `WEBAPP_URL`) и запусти:

```sh
docker compose up -d --build
curl -fsS https://<домен>/health
```

Web слушает только `127.0.0.1:8080`, наружу открывает Caddy. После смены `WEBAPP_URL` отправь боту новый `/start`.

### Источники модулей

`modules.sources.json` - список репозиториев, из которых собирается каталог. По умолчанию:

- `modules` - публичный, базовые модули, по https.
- `spaceTW` - приватный, по ssh. Нужен deploy key (ключ репозитория, GitHub: Settings -> Deploy keys):

```sh
ssh-keygen -t ed25519 -f ~/.ssh/spacetw_deploy -C "server-spacetw" -N ""
cat ~/.ssh/spacetw_deploy.pub     # добавить в Deploy keys репозитория spaceTW
cat >> ~/.ssh/config <<'EOF'
Host github-spacetw
  HostName github.com
  User git
  IdentityFile ~/.ssh/spacetw_deploy
  IdentitiesOnly yes
EOF
ssh -T git@github-spacetw
```

Источник - либо репозиторий-коллекция (`<id>/<semver>/{module.json,__init__.py}`), либо репозиторий одного модуля (`module.json` и `__init__.py` в корне, id модуля равен `name` источника). Если не нужен `spaceTW`, удали его из `modules.sources.json`.

Что видят пользователи, решает `SERVER_MODULE_ALLOWLIST` в `.env` (по умолчанию `base,spaceTW`), а не содержимое каталога.

## Обновление

```sh
./update.sh
```

Делает `git pull` для server и skeleton, пересобирает каталог модулей, пересобирает образы (из кэша, если зависимости не менялись) и перезапускает контрольные сервисы. Воркеров пользователей скрипт не трогает: у них остаётся прежний код, пока пользователь сам не обновит его. Принудительно перезапустить всех воркеров: `docker restart $(docker ps -q --filter label=ub.managed=true)`.

## Хранилище

```text
users/<telegram_id>/data/            сессия Telethon, api-данные
users/<telegram_id>/modules/<id>/    исходники модуля и его данные (config, state, БД)
```

Воркер видит только свои две папки, остальная файловая система read-only. При регистрации оркестратор копирует `.py` файлы выбранных модулей из каталога в папку пользователя. Уже установленные версии не обновляются автоматически: версии записаны в `data/installed-modules.json`.

## Переустановка

Воркеры создаёт оркестратор, а не compose, поэтому их удаляют отдельно:

```sh
mkdir -p ../backup && cp -a users state .env ../backup/
docker compose down
docker rm -f $(docker ps -aq --filter label=ub.managed=true)
cd .. && rm -rf server && git clone https://github.com/ant-Visor/server.git && cd server
./install.sh
cp -a ../backup/users ../backup/state . && cp ../backup/.env .   # пропусти для чистой установки
docker compose up -d --build
```

После переустановки пользователь регистрируется заново.

## Перенос на другой сервер

1. Установи server и TLS на новом сервере, в `.env` укажи новые `WEBAPP_URL`, `HOST_USERS_DIR`, `HOST_SKELETON_DIR`.
2. Если переносишь пользователей, скопируй `users/` и `state/`, но **сначала останови воркеров на старом сервере**: одна сессия на двух серверах даёт `AUTH_KEY_DUPLICATED`, и сессия аннулируется. Воркеры на новом сервере запустятся только после повторной регистрации.
3. В BotFather замени URL Mini App, если он был задан.

## Локальный запуск без панели

Эмуляция одного пользователя (как в Termux) со своими `api_id`/`api_hash`. Данные в `local/data`, модули в `local/modules/<id>/` (плоско, например скопировать `modules/base/1.0.0/*.py` в `local/modules/base/`).

```sh
docker compose build worker-image
docker compose --profile local run --rm local-ub
```

На Linux задай `LOCAL_UID` и `LOCAL_GID`, чтобы `local/` оставалась доступной для записи.

## Не приходит код входа

Интерактивная проверка входа в контейнере (без `-d` и `-T`):

```sh
docker compose --profile check-code run --rm --no-deps check-code
```

Профиль устройства при входе задаёт `TELEGRAM_DEVICE_PROFILE` (`app/device_profiles.py`).

## Ограничения

- Незавершённые входы хранятся в памяти `web` и сбрасываются через 10 минут или при перезапуске.
- `HOST_USERS_DIR` должен указывать на ту же папку, что смонтирована как `users/`, иначе Docker не примонтирует данные в воркер.
- Файлы `skeleton` должны читаться пользователем uid 10001 (достаточно `umask 022`).
- Нельзя держать одну сессию Telegram в двух местах одновременно.
- Логи: `docker compose logs -f`, воркер: `docker logs ub-user-<telegram_id>`.
- Не публикуй `.env` и не печатай `docker compose config`: там токены.
