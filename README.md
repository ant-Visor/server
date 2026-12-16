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
├── modules/            папка модулей: в неё клонируются репозитории модулей
│   ├── base/__init__.py
│   └── spaceTW/__init__.py
├── users/<id>/         данные пользователей: data/ (сессия) и modules/
├── state/              база управляющего сервиса
└── .env                настройки (не в git)
```

Код не вшит в образы: `skeleton` и `app/` монтируются в контейнеры, образ воркера содержит только Python и зависимости. Образ пересобирается только при смене `skeleton/requirements.txt`.

## Установка

Нужны `git`, Docker с compose и домен с HTTPS (см. caddy).

```sh
git clone https://github.com/ant-Visor/server.git
cd server
git clone https://github.com/ant-Visor/skeleton.git skeleton
cd modules
git clone https://github.com/ant-Visor/base.git
git clone git@github-spacetw:ant-Visor/spaceTW.git      # приватный, нужен deploy key
cd ..
# создаёт .env: абсолютные HOST_*, случайный ORCHESTRATOR_TOKEN (один раз: повтор затрёт .env)
OTOKEN=$(LC_ALL=C tr -cd '[:alnum:]' < /dev/urandom | head -c 32); < .env.example sed "s|/srv/ub/server|$PWD|; s|replace-with-a-long-random-value|$OTOKEN|" > .env
vim .env   # BOT_TOKEN, TELEGRAM_API_ID, TELEGRAM_API_HASH, WEBAPP_URL
docker compose up -d --build
curl -fsS https://<домен>/health
```

Web слушает только `127.0.0.1:8080`, наружу открывает Caddy. После смены `WEBAPP_URL` отправь боту новый `/start`.

### Модули

Модуль - отдельный репозиторий, который клонируется в `modules/`. Исходники лежат в его корне:

```text
modules/<id>/__init__.py   (и другие .py файлы модуля)
```

Список модулей для пользователей - это содержимое `modules/`: папка с `__init__.py` попадает в Mini App (служебные папки с именами на `.` или `_` пропускаются). Папок версий и выбора версии нет. Модуль `base` обязателен и добавляется всем. Чтобы убрать модуль из каталога, удали его папку. Ключи и доступ к приватным репозиториям настраиваешь сам, например deploy key для `spaceTW`:

```sh
ssh-keygen -t ed25519 -f ~/.ssh/spacetw_deploy -C "server-spacetw" -N ""
cat ~/.ssh/spacetw_deploy.pub     # добавить в Deploy keys репозитория
cat >> ~/.ssh/config <<'EOF'
Host github-spacetw
  HostName github.com
  User git
  IdentityFile ~/.ssh/spacetw_deploy
  IdentitiesOnly yes
EOF
ssh -T git@github-spacetw
```

## Обновление

```sh
./update.sh
```

Скрипт делает `git pull --ff-only` в server, skeleton и каждом репозитории в `modules/`, пересобирает образы (из кэша, если зависимости не менялись) и перезапускает `web`, `bot`, `orchestrator`. Воркеров пользователей он не перезапускает и код в `users/<id>/modules/` не обновляет. Механизм обновления установленных пользовательских модулей пока отложен. Принудительно перезапустить всех воркеров: `docker restart $(docker ps -q --filter label=ub.managed=true)`; это перечитает общий skeleton и существующие пользовательские копии модулей.

При переходе с версионного каталога обнови вместе server и репозитории base/spaceTW: теперь `__init__.py` должен лежать прямо в `modules/<id>/`. Пользовательские папки уже плоские, переносить их данные не нужно. Старый `data/installed-modules.json` больше не используется.

## Устройство и язык

На странице ввода телефона пользователь выбирает тип устройства (Userbot по умолчанию, ПК, ноутбук, iPhone, Android, планшет), модель и язык (`ru` по умолчанию, `en`). Каталог из 39 устройств с согласованными значениями (модель, версия ОС, версия приложения) лежит в `app/device_profiles.py`.

Выбор сохраняется в `users/<id>/data/config.json` (блок `device`), и `skeleton` использует его при каждом подключении воркера, поэтому в списке сессий Telegram устройство совпадает с выбранным. Без блока `device` skeleton подключается как `Userbot`.

## Настройки

`/start` у управляющего бота присылает две кнопки: «Регистрация» и «Настройки». «Настройки» открывают страницу (Mini App, `?page=set`) для подключённого аккаунта; если регистрации ещё не было, страница просит сначала пройти её. На странице:

- смена устройства и языка (значения записываются в `data/config.json`, контейнер пересоздаётся, сессия сохраняется);
- перезапуск контейнера userbot;
- модули: подключение новых модулей из `modules/` и удаление ненужных. Уже подключённые модули при сохранении настроек не обновляются. Снятый модуль удаляется из папки пользователя вместе с данными, перед этим страница просит подтверждение. `base` удалить нельзя.

Временно выключить или перезагрузить модуль можно командами `.unload <имя>` и `.load <имя>` в Telegram. `.load` перечитывает пользовательскую копию, а не скачивает код из общего каталога или Git.

## Хранилище

```text
users/<telegram_id>/data/            сессия Telethon, api-данные
users/<telegram_id>/modules/<id>/    исходники модуля и его данные (config, state, БД)
```

Воркер видит только свои две папки, остальная файловая система read-only. При установке оркестратор копирует `.py` файлы выбранных модулей из `modules/<id>/` в папку пользователя, исключая `tests/`, скрытые каталоги и `__pycache__/`. Список подключённых модулей хранится в `data/enabled-modules.json`. Существующие копии и данные сохраняются при повторном применении того же выбора.

## Переустановка

Воркеры создаёт оркестратор, а не compose, поэтому их удаляют отдельно:

```sh
mkdir -p ../backup && cp -a users state .env ../backup/
docker compose down
docker rm -f $(docker ps -aq --filter label=ub.managed=true)
cd .. && rm -rf server
# затем установка заново (см. выше), для сохранённых данных:
cp -a ../backup/users ../backup/state . && cp ../backup/.env .
```

После переустановки пользователь регистрируется заново.

## Перенос на другой сервер

1. Установи server и TLS на новом сервере, в `.env` укажи новые `WEBAPP_URL`, `HOST_USERS_DIR`, `HOST_SKELETON_DIR`.
2. Если переносишь пользователей, скопируй `users/` и `state/`, но **сначала останови воркеров на старом сервере**: одна сессия на двух серверах даёт `AUTH_KEY_DUPLICATED`, и сессия аннулируется. Воркеры на новом сервере запустятся только после повторной регистрации.
3. В BotFather замени URL Mini App, если он был задан.

## Локальный запуск без панели

Эмуляция одного пользователя (как в Termux) со своими `api_id`/`api_hash`. Данные в `local/data`, модули в `local/modules/<id>/` (плоско, например скопировать `modules/base/*.py` в `local/modules/base/`).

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

Устройство при входе выбирает пользователь (см. ниже). Если код не приходит, это стоит проверить в первую очередь: в логе `web` пишется `device=<id> lang=<язык> delivery=<тип доставки>`.

## Ограничения

- Незавершённые входы хранятся в памяти `web` и сбрасываются через 10 минут или при перезапуске.
- `HOST_USERS_DIR` должен указывать на ту же папку, что смонтирована как `users/`, иначе Docker не примонтирует данные в воркер.
- Файлы `skeleton` должны читаться пользователем uid 10001 (достаточно `umask 022`).
- Нельзя держать одну сессию Telegram в двух местах одновременно.
- Логи: `docker compose logs -f`, воркер: `docker logs ub-user-<telegram_id>`.
- Не публикуй `.env` и не печатай `docker compose config`: там токены.
