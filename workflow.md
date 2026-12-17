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

Учёт в `state/control.sqlite3` (CONTROL_DB): `users` — состояние пользователя, `user_modules` — выбранные модули с installed_commit/notified_commit. Сравниваются коммиты каталога и installed_commit. Наличие строки модуля определяет галочку и получателей уведомлений; `.unload` на это не влияет. notified_commit предотвращает повторные уведомления при обычном повторном запуске.

Старые module-inventory.json, module-notifications.json, enabled-modules.json и installed-modules.json не читаются и не импортируются. Старое поле users.modules_json удаляется автоматически при подготовке SQLite.

Кнопка «Применить и перезапустить» / «Обновление модулей из источника»: подготовить исходники → остановить контейнер → сохранить устройство → проверить сессию → заново скопировать код ВСЕХ выбранных модулей с доступным источником (даже при одинаковых коммитах), удалить отключённые папки с данными → выставить права → записать коммиты → запустить тот же контейнер. Данные оставшихся модулей и сессия сохраняются. Без изменений тоже выполняется перезапуск. Отсутствующий контейнер настройки не создают: для этого есть «Мой userbot».

Переход на SQLite: `docker compose stop web orchestrator`, `git pull --ff-only`, `docker compose up -d --build --force-recreate --no-deps web bot orchestrator`. Старых тестовых пользователей удалить скриптом ниже, затем проверить восстановление или новую авторизацию. JSON-учёт не переносится.

При переходе с папок версий обнови server и репозитории base/spaceTW вместе. Проверь наличие `modules/base/__init__.py` и `modules/spaceTW/__init__.py`. В `users/` структура уже плоская, перенос данных не нужен; старый `data/installed-modules.json` игнорируется.

Перезапустить всех воркеров вручную без обновления файлов: `docker restart $(docker ps -q --filter label=ub.managed=true)`. Если контейнера нет, пользователь создаёт его из «Мой userbot» с сохранённой сессией.

Только перезапуск после правки app/: `docker compose restart web bot orchestrator`.

При переходе на общую папку modules старые контейнеры с отдельными монтированиями модулей однократно пересоздаются при следующем применении настроек или запуске. Дальше используется stop/start того же контейнера. После обновления отправь `/start` для новой кнопки «Мой userbot». Перезапуск web сбрасывает незавершённые авторизации.

## Удаление пользователя с сохранением файлов

```bash
bash del-user.sh 123456789
```

Вызывает внутренний API работающего web. Блокируются только операции указанного пользователя, отменяется только его незавершённая авторизация. Оркестратор останавливает/удаляет его контейнер и удаляет строки из двух таблиц SQLite одной транзакцией. Сохранённые сессия, настройки и данные модулей в users/<id>/ остаются; очищается только временная .auth/. Общие сервисы и чужие регистрации продолжают работать. Старые запросы удаляемого пользователя, ожидающие выполнения, отклоняются; новый явный вход/выбор модулей после удаления разрешён.

Вернувшийся пользователь открывает «Мой userbot» и запускает сохранённое окружение: проверяется сессия, по всем папкам модулей с __init__.py восстанавливаются записи БД и галочки, устанавливается отсутствующий base. Существующий код и данные не обновляются. Неизвестный коммит отмечается как restored. «Создать новую сессию» всегда выполняет новую авторизацию с устройством/языком, заменяет прежнюю сессию только после успешного входа и сразу запускает контейнер с восстановленными модулями. Просмотр страницы ничего не запускает.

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

При сохранённой рабочей сессии повторная регистрация не нужна: пользователь запускает воркер из «Мой userbot».

## Перенос на другой сервер

1. Установи server и TLS на новом сервере. В `.env` новые `WEBAPP_URL`, `HOST_USERS_DIR`, `HOST_SKELETON_DIR`. `BOT_TOKEN`, `TELEGRAM_API_ID`, `TELEGRAM_API_HASH`, `ORCHESTRATOR_TOKEN` можно оставить.
2. В BotFather замени URL Mini App, если он задан.
3. Перенос пользователей (необязательно): скопировать `users/` и `state/`. **Сначала останови воркеров и управляющие сервисы на старом сервере** для согласованной копии: одна сессия на двух серверах даёт `AUTH_KEY_DUPLICATED`. На новом сервере запуск из «Мой userbot» с сохранённой сессией.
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

У каждого пользователя своя записываемая папка users/<id>/modules, целиком подключённая к /app/skeleton/modules. Добавление модуля — копирование папки, отключение — удаление всей папки с данными. Обязателен только base; остальные папки обнаруживает skeleton при запуске. Регистрация и восстановление в «Мой userbot» создают/запускают контейнер. Настройки меняют уже существующее окружение.

Обновление общего источника server/modules не меняет пользовательские копии. `.load <имя>` только перечитывает код пользователя. «Применить и перезапустить» всегда обновляет выбранный код и перезапускает контейнер; данные оставшихся модулей сохраняются. Модуль без общего источника остаётся со своим кодом до явного отключения.

Копируются только отслеживаемые `.py` файлы конкретного Git-коммита: незафиксированные изменения и данные из общего источника не распространяются. Инвентаризацию пишет только оркестратор, skeleton в этом механизме не участвует.
