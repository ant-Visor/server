# Структура

Структура: server/ -> skeleton/ (клон skeleton), modules/ (клоны репозиториев модулей: modules/<id>/<semver>/__init__.py). Список модулей для пользователей = содержимое modules/, ничего настраивать не нужно. Код в образы не вшивается: skeleton монтируется в воркеры (read-only), app/ и modules/ в контейнеры управления. Образы пересобираются только при смене requirements.txt.

TLS делает отдельный репозиторий <https://github.com/ant-Visor/caddy> (см. ниже).

## Установка

```sh
git clone https://github.com/ant-Visor/server.git && cd server
git clone https://github.com/ant-Visor/skeleton.git skeleton
cd modules
git clone https://github.com/ant-Visor/base.git
git clone git@github-spacetw:ant-Visor/spaceTW.git   # приватный, нужен deploy key
cd ..
# создаёт .env: абсолютные HOST_*, случайный ORCHESTRATOR_TOKEN (один раз: повтор затрёт .env)
OTOKEN=$(LC_ALL=C tr -cd '[:alnum:]' < /dev/urandom | head -c 32); < .env.example sed "s|/srv/ub/server|$PWD|; s|replace-with-a-long-random-value|$OTOKEN|" > .env
vim .env   # BOT_TOKEN, TELEGRAM_API_ID, TELEGRAM_API_HASH, WEBAPP_URL
docker compose up -d --build
```

Deploy key для приватного модуля (один ключ на репозиторий):

```sh
ssh-keygen -t ed25519 -f ~/.ssh/spacetw_deploy -C "server-spacetw" -N ""
cat ~/.ssh/spacetw_deploy.pub    # GitHub: репозиторий -> Settings -> Deploy keys
vim ~/.ssh/config
: "
Host github-spacetw
  HostName github.com
  User git
  IdentityFile ~/.ssh/spacetw_deploy
  IdentitiesOnly yes
# "
ssh -T git@github-spacetw
```

Модуль без ключей - любая папка `modules/<id>/<semver>/` с `__init__.py`; удалить модуль = удалить папку. `base` обязателен.

## TLS и домен (caddy)

Mini App требует публичный https. Caddy ставится отдельно (README репозитория caddy: чистая установка, свои сертификаты, nginx, перенос).

Контракт: web слушает только `127.0.0.1:8080` (не открывать 8080 и 8090), `WEBAPP_URL` в `.env` - публичный https. Проверка: `curl -fsS https://<домен>/health` возвращает `{"status":"ok"}`. После этого боту нужен новый `/start`.

## Обновление

```sh
./update.sh        # или: git pull --ff-only в server, skeleton и каждом modules/*/
```

Скрипт обновляет все репозитории, пересобирает образы (из кэша без изменений) и перезапускает web, bot, orchestrator. Воркеров не трогает: пользователи обновляют сами. Новые версии модулей пользователи ставят сами через кнопку «Настройки» у бота (копирование в users/<id>/modules происходит при регистрации и при применении настроек).

Перезапустить всех воркеров вручную: `docker restart $(docker ps -q --filter label=ub.managed=true)`. Не удаляй контейнер воркера (docker rm), если пользователь не будет регистрироваться заново.

Только перезапуск после правки app/: `docker compose restart web bot orchestrator`.

## Чистая переустановка

Caddy не затрагивается. Воркеров создаёт оркестратор, их удаляют отдельно:

```bash
cd ~/ubot
mkdir -p backup && cp -a server/users server/state server/.env backup/ 2>/dev/null
docker compose -f server/compose.yaml down
docker rm -f $(docker ps -aq --filter label=ub.managed=true) 2>/dev/null
rm -rf server
# установка заново (раздел "Установка"), затем при сохранении данных:
cp -a ../backup/users ../backup/state . ; cp ../backup/.env .
docker compose up -d --build
```

Пользователь регистрируется заново, даже если users/ сохранён: воркеры стартуют только при регистрации.

## Перенос на другой сервер

1. Установи server и TLS на новом сервере. В `.env` новые `WEBAPP_URL`, `HOST_USERS_DIR`, `HOST_SKELETON_DIR`. `BOT_TOKEN`, `TELEGRAM_API_ID`, `TELEGRAM_API_HASH`, `ORCHESTRATOR_TOKEN` можно оставить.
2. В BotFather замени URL Mini App, если он задан.
3. Перенос пользователей (необязательно): скопировать `users/` и `state/control.sqlite3`. **Сначала останови воркеров на старом сервере**: одна сессия на двух серверах даёт `AUTH_KEY_DUPLICATED`, сессия аннулируется. Воркеры на новом сервере стартуют только после повторной регистрации.
4. DNS переноси на новый IP после проверки `curl -fsS https://<новый домен>/health`.

## Локальная проверка skeleton без панели (эмуляция Termux)

```bash
docker compose build worker-image
mkdir -p local/data local/modules/base
cp modules/base/1.0.0/*.py local/modules/base/
docker compose --profile local run --rm local-ub
```

## Не приходит код

Проверка входа интерактивно в контейнере:

```bash
docker compose --profile check-code run --rm --no-deps check-code
```

## Особености

Исходники копируются в users/<id>/modules/<id> при регистрации. Прямое монтирование общей папки не подходит: spaceTW пишет config.json, state.json и базу рядом с собой, поэтому у каждого пользователя нужна своя записываемая копия.

в итоге обновляя общий источник server/modules у пользователя еще будет старая версия, и ему самому нужно будет обновляться через бота, также через бота будет выбор выгружать загруженное и подключать новые не выбранные ранее модули из общего источника.