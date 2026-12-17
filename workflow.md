# Структура

Структура: server/ -> skeleton/ (клон skeleton), modules/ (клоны репозиториев модулей: modules/<id>/__init__.py). Список модулей для пользователей = содержимое modules/, ничего настраивать не нужно. Папок версий нет. Код в образы не вшивается: skeleton монтируется в воркеры (read-only), app/ и modules/ в контейнеры управления. Образы пересобираются только при смене requirements.txt.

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

Публичный модуль клонируется по HTTPS в `modules/<id>/`, ключи не нужны. Для установки требуется Git-коммит с `__init__.py` в корне (имя модуля не начинается с `.` или `_`). Удалить модуль из каталога = удалить папку. `base` обязателен.

## TLS и домен (caddy)

Mini App требует публичный https. Caddy ставится отдельно (README репозитория caddy: чистая установка, свои сертификаты, nginx, перенос).

Контракт: web слушает только `127.0.0.1:8080` (не открывать 8080 и 8090), `WEBAPP_URL` в `.env` - публичный https. Проверка: `curl -fsS https://<домен>/health` возвращает `{"status":"ok"}`. После этого боту нужен новый `/start`.

## Обновление

```sh
./update.sh        # или: git pull --ff-only в server, skeleton и каждом modules/*/
```

Скрипт обновляет server/skeleton, пересобирает образы и перезапускает web, bot, orchestrator. Затем обновляет каталог модулей и рассылает уведомления через `update_modules.sh`. Работающих воркеров и их копии кода не меняет.

```sh
bash update_modules.sh           # обновить все модули и уведомить пользователей
bash update_modules.sh spaceTW   # только spaceTW
docker compose exec -T orchestrator python -m app.module_admin  # уведомить после ручного git pull
```

Если MODULES_DIR в compose отличается от `./modules`, передай его и скрипту через окружение. Будущий Actions вызывает тот же скрипт по SSH.

Сравниваются коммиты каталога и `state/module-inventory.json`: `{user_id: {module_id: git_commit}}`. Это единственный источник выбора модулей: ключи записи пользователя определяют галочки и получателей уведомлений. `.unload` на уведомления не влияет. `state/module-notifications.json` предотвращает повторные уведомления об одном коммите при обычном повторном запуске; неудачные отправки можно повторить запуском скрипта.

`users/<id>/data/enabled-modules.json` больше не используется и не создаётся; старые файлы можно удалить после обновления, если записи пользователей есть в общей инвентаризации.

Кнопка «Перезапустить» / «Обновление модулей из источника»: остановить контейнер → заново скопировать код ВСЕХ выбранных модулей (даже при одинаковых коммитах) → выставить права → записать коммиты → запустить контейнер. Данные и сессия сохраняются. После ошибки копирования контейнер остаётся остановленным, инвентаризация не обновляется.

Первое развёртывание: `docker compose up -d --build` (Git в образе orchestrator, монтирование state). Старых тестовых пользователей зарегистрировать заново; миграции инвентаризации нет.

При переходе с папок версий обнови server и репозитории base/spaceTW вместе. Проверь наличие `modules/base/__init__.py` и `modules/spaceTW/__init__.py`. В `users/` структура уже плоская, перенос данных не нужен; старый `data/installed-modules.json` игнорируется.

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
cp modules/base/*.py local/modules/base/
docker compose --profile local run --rm local-ub
```

## Не приходит код

Проверка входа интерактивно в контейнере:

```bash
docker compose --profile check-code run --rm --no-deps check-code
```

## Особености

Исходники копируются в users/<id>/modules/<id> при регистрации. Прямое монтирование общей папки не подходит: spaceTW пишет config.json, state.json и базу рядом с собой, поэтому у каждого пользователя нужна своя записываемая копия.

Обновление общего источника server/modules не меняет уже установленные пользовательские копии. `.load <имя>` только перечитывает код из папки пользователя. В настройках можно подключать новые модули и удалять ненужные вместе с данными; повторное сохранение того же выбора сохраняет существующий код и данные. Для обновления всех выбранных модулей нажать «Перезапустить».

Копируются только отслеживаемые `.py` файлы конкретного Git-коммита: незафиксированные изменения и данные из общего источника не распространяются. Инвентаризацию пишет только оркестратор, skeleton в этом механизме не участвует.
