# 1

В Compose по умолчанию skeleton ожидается в server/skeleton, каталог модулей собирается скриптом в server/modules. На VPS клонируем skeleton туда и запускаем docker compose up --build.

Сертификатами занимается отдельный репозиторий caddy (см. ниже). Код не вшивается в образы: skeleton монтируется в worker (read-only, /app/skeleton), server/app монтируется в web, bot и orchestrator, server/modules монтируется в web и orchestrator. Образы пересобираются только при смене requirements.txt. Серверный список ограничен SERVER_MODULE_ALLOWLIST. При регистрации выбранные исходники копируются в пользовательский каталог, а затем монтируются в его worker поверх skeleton/modules (data - поверх skeleton/data).

## подготовка сервера

```sh
mkdir ubot
cd ubot/
git clone https://github.com/ant-Visor/server.git
cd server/
git clone https://github.com/ant-Visor/skeleton.git
# Папки skeleton/data и skeleton/modules приходят из репозитория (заглушки .gitignore) и должны существовать.
ls skeleton/data skeleton/modules
# Клоны должны читаться uid 10001 (umask 022)
# server и skeleton публичные (https без ключей). Репозиторий модулей приватный: нужен deploy key
ssh-keygen -t ed25519 -f ~/.ssh/modules_deploy -C "server-modules" -N ""
cat ~/.ssh/modules_deploy.pub
vim ~/.ssh/services/gh_ub_modules.conf
: "
Host github-modules
  HostName github.com
  User git
  IdentityFile ~/.ssh/modules_deploy
  IdentitiesOnly yes
# "
ssh -T git@github-modules

# Каталог модулей собирается из списка репозиториев
cp modules.sources.example.json modules.sources.json
vim modules.sources.json
python3 scripts/sync_modules.py
```

## Configs

```bash
cp .env{.example,}
vim .env   # HOST_USERS_DIR и HOST_SKELETON_DIR - абсолютные пути на хосте (realpath users, realpath skeleton)
docker compose up --build
```

## TLS и домен (отдельный репозиторий caddy)

Mini App требует публичный https. Сертификаты - область всего сервера, поэтому они не входят в compose проекта server: этим занимается отдельный репозиторий <https://github.com/ant-Visor/caddy> (Caddy: чистая установка сама получает Let's Encrypt, отдельно описаны случаи, когда сертификаты или nginx уже есть). Установка, выбор варианта и перенос описаны в его README.

Контракт с этим проектом один: web слушает только `127.0.0.1:8080` (не открывай наружу 8080 и 8090), а `WEBAPP_URL` в `.env` сервера указывает на публичный https-адрес домена. Перезапуск, пересборка и повторный клон server не затрагивают Caddy и сертификаты.

Проверка после установки обоих проектов: `curl -fsS https://<домен>/health` возвращает `{"status":"ok"}` без отключения проверки TLS. Затем отправь боту новый `/start`, чтобы получить кнопку с актуальным `WEBAPP_URL`.

## Чистая переустановка server

Caddy в этом не участвует (отдельный проект), порядок:

```bash
cd ~/ubot
# 1. Резервная копия данных (users/ и state/ - сессии и БД, плюс .env)
mkdir -p backup && cp -a server/users server/state server/.env backup/ 2>/dev/null
# 2. Остановить только проект server и воркеров пользователей
docker compose -f server/compose.yaml down
docker rm -f $(docker ps -aq --filter label=ub.managed=true) 2>/dev/null
# 3. Клонировать заново
rm -rf server
git clone https://github.com/ant-Visor/server.git && cd server
git clone https://github.com/ant-Visor/skeleton.git
cp ../backup/.env . ; cp -a ../backup/state ../backup/users .   # пропусти для полностью чистой установки
python3 scripts/sync_modules.py
docker compose up -d --build
```

`docker compose down` не знает про Caddy. Воркеров пользователей создаёт оркестратор, а не compose, поэтому их удаляют отдельно (шаг 2). Воркеры запускаются только при регистрации пользователя, поэтому после переустановки пользователь регистрируется заново, даже если `users/` сохранён.

## Перенос на другой сервер

Server и Caddy независимы, поэтому перенос сводится к трём вещам: TLS на новом сервере, новый `WEBAPP_URL` и данные.

1. Подними на новом сервере server по инструкциям выше, а TLS настрой по README репозитория caddy: новый сервер без сертификатов, сервер с готовыми сертификатами или сервер с nginx (тогда Caddy не нужен).
2. В `.env` нового сервера укажи новые `WEBAPP_URL` и абсолютные `HOST_USERS_DIR`, `HOST_SKELETON_DIR` (пути на новом хосте). `BOT_TOKEN`, `TELEGRAM_API_ID`, `TELEGRAM_API_HASH`, `ORCHESTRATOR_TOKEN` можно оставить: проверка Mini App привязана к токену бота, а не к домену.
3. Если в BotFather задан URL для кнопки меню или Mini App, замени его на новый домен. Кнопка из `/start` берёт адрес из `WEBAPP_URL`.
4. Перенос пользователей (необязательно, можно регистрироваться заново): скопировать `users/` и `state/control.sqlite3`. **Сначала останови воркеров на старом сервере**: две одновременные работы с одной сессией Telegram приводят к `AUTH_KEY_DUPLICATED`, и сессия аннулируется. Пока нет эндпоинта "поднять воркеров по базе", воркеры на новом сервере стартуют только после повторной регистрации.
5. На старом сервере: `docker compose down`, перенеси DNS на новый IP только после проверки `curl -fsS https://<новый домен>/health`.

## Обновление

Команды `docker compose` в каталоге server работают только с проектом server, Caddy остаётся нетронутым:

```bash
git pull --ff-only
git -C skeleton pull --ff-only
python3 scripts/sync_modules.py
```

Образ воркера пересобирается только если менялся skeleton/requirements.txt (иначе команда ничего не соберёт заново). Код app/ и skeleton монтируется, поэтому пересборка web/bot/orchestrator не нужна:

```bash
docker compose build worker-image
docker compose up -d
```

Новый код skeleton подхватывается перезапуском воркеров (код смонтирован, пересборка не нужна):

```bash
docker restart $(docker ps -q --filter label=ub.managed=true)
```

Обновление модулей у уже запущенных воркеров пока не автоматизировано: оркестратор копирует модули из каталога в users/<id>/modules только в start_user (при регистрации), а воркер запускается только при регистрации. Эндпоинт "обновить модули и перезапустить" - в планах (см. HANDOFF.md). Не удаляй контейнер воркера (docker rm), если пользователь не будет проходить регистрацию заново.

Только перезапуск контрольных сервисов после правки app/:

```bash
docker compose restart web bot orchestrator
```

## Локальная проверка skeleton без панели (эмуляция Termux)

```bash
docker compose build worker-image
mkdir -p local/data local/modules/base
cp ../modules/base/1.0.0/*.py local/modules/base/
docker compose --profile local run --rm local-ub
```

## fuckup

не приходит код, проверка интерактивно в контейнере
docker compose --profile check-code run --rm --no-deps check-code
