# UB Server

[Русский](README.md)

Multi-user userbot server. A user sends `/start` to the control bot, opens the Mini App and logs in to their Telegram account; the server then starts a dedicated Docker container (worker) running `skeleton` for them.

Compose services:

- `bot`: control bot (aiogram), opens the Mini App.
- `web`: Mini App API and the Telethon login flow.
- `orchestrator`: starts workers; the only service with Docker socket access.
- workers `ub-user-<id>`: one container per user, created by the orchestrator.

TLS is not part of this project: it is handled by the separate [caddy](https://github.com/ant-Visor/caddy) repository (or an existing nginx).

## Layout

```text
server/                 the server repository
├── skeleton/           skeleton clone (git, ignored by server)
├── modules/            modules directory: module repositories are cloned into it
│   ├── base/1.0.0/
│   └── spaceTW/1.0.0/
├── users/<id>/         per-user data: data/ (session) and modules/
├── state/              control-plane database
└── .env                settings (not in git)
```

Code is not baked into images: `skeleton` and `app/` are bind-mounted, the worker image only holds Python and dependencies. The image is rebuilt only when `skeleton/requirements.txt` changes.

## Install

Requires `git`, Docker with compose and a domain with HTTPS (see caddy).

```sh
git clone https://github.com/ant-Visor/server.git
cd server
git clone https://github.com/ant-Visor/skeleton.git skeleton
cd modules
git clone https://github.com/ant-Visor/base.git
git clone git@github-spacetw:ant-Visor/spaceTW.git      # private, needs a deploy key
cd ..
# creates .env: absolute HOST_* paths, random ORCHESTRATOR_TOKEN (run once: a rerun overwrites .env)
OTOKEN=$(LC_ALL=C tr -cd '[:alnum:]' < /dev/urandom | head -c 32); < .env.example sed "s|/srv/ub/server|$PWD|; s|replace-with-a-long-random-value|$OTOKEN|" > .env
vim .env   # BOT_TOKEN, TELEGRAM_API_ID, TELEGRAM_API_HASH, WEBAPP_URL
docker compose up -d --build
curl -fsS https://<domain>/health
```

Web listens on `127.0.0.1:8080` only; Caddy exposes it. After changing `WEBAPP_URL`, send the bot a new `/start`.

### Modules

A module is its own repository cloned into `modules/`. It contains version directories:

```text
modules/<id>/<semver>/__init__.py   (and the module's other .py files)
```

The list offered to users is simply the content of `modules/`: any directory with a version directory and `__init__.py` appears in the Mini App, and the user gets the highest version. `base` is required and always added. To remove a module, delete its directory. Access to private repositories (for example a deploy key plus an ssh alias `github-spacetw` for `spaceTW`) is set up by you.

## Update

```sh
./update.sh
```

Runs `git pull --ff-only` in server, skeleton and every repository in `modules/`, rebuilds images (cached unless dependencies changed) and restarts `web`, `bot`, `orchestrator`. It does not touch user workers: they keep the previous code until the user updates. To restart all workers: `docker restart $(docker ps -q --filter label=ub.managed=true)`.

## Device and language

On the phone-number page the user picks a device type (Userbot by default, PC, laptop, iPhone, Android, tablet), a model and a language (`ru` by default, `en`). The catalog of 39 devices with consistent values (model, OS version, app version) lives in `app/device_profiles.py`.

The choice is saved in `users/<id>/data/config.json` (`device` block) and `skeleton` uses it on every worker connection, so the device in Telegram's session list matches the choice. Without a `device` block skeleton connects as `Userbot`.

## Settings

`/start` sends two buttons to the user: "Регистрация" (registration) and "Настройки" (settings). Settings opens a page (Mini App, `?page=set`) for a connected account; if the user is not registered yet, the page asks to register first. The page offers:

- change device and language (values are written to `data/config.json`, the container is recreated, the session is kept);
- restart the userbot container;
- modules: installed and available versions, install a newer version or roll back, connect new modules from `modules/` and delete unneeded ones. A version change replaces only module code (`.py`); its data (config, state, DB) stays. A deselected module is deleted from the user's folder together with its data, after a confirmation on the page. `base` cannot be removed.

To temporarily switch a module off or reload it, use `.unload <name>` and `.load <name>` in Telegram.

## Storage

```text
users/<telegram_id>/data/            Telethon session, api credentials
users/<telegram_id>/modules/<id>/    module source and its data (config, state, DB)
```

A worker sees only its own two directories; the rest of its filesystem is read-only. On registration the orchestrator copies the `.py` files of the highest version of each selected module from `modules/` into the user's directory. Installed versions are not updated automatically: they are recorded in `data/installed-modules.json` and the user installs a newer one in the settings.

## Reinstall

Workers are created by the orchestrator, not compose, so remove them separately:

```sh
mkdir -p ../backup && cp -a users state .env ../backup/
docker compose down
docker rm -f $(docker ps -aq --filter label=ub.managed=true)
cd .. && rm -rf server
# then install again (see above); to keep the data:
cp -a ../backup/users ../backup/state . && cp ../backup/.env .
```

Users register again after a reinstall.

## Move to another server

1. Install server and TLS on the new host; set new `WEBAPP_URL`, `HOST_USERS_DIR`, `HOST_SKELETON_DIR` in `.env`.
2. To move users, copy `users/` and `state/`, but **stop the workers on the old server first**: one session on two servers causes `AUTH_KEY_DUPLICATED` and the session is revoked. Workers on the new server start only after the user registers again.
3. Update the Mini App URL in BotFather if it was set.

## Local run without the control plane

Emulates a single user (like Termux) with your own `api_id`/`api_hash`. Data goes to `local/data`, modules to `local/modules/<id>/` (flat, e.g. copy `modules/base/1.0.0/*.py` to `local/modules/base/`).

```sh
docker compose build worker-image
docker compose --profile local run --rm local-ub
```

On Linux set `LOCAL_UID` and `LOCAL_GID` so `local/` stays writable.

## Login code does not arrive

Interactive login check inside a container (no `-d`, no `-T`):

```sh
docker compose --profile check-code run --rm --no-deps check-code
```

The device used at login is chosen by the user (see above). Check it first: the `web` log prints `device=<id> lang=<language> delivery=<delivery type>`.

## Limitations

- Pending logins live in `web` memory and expire after 10 minutes or on restart.
- `HOST_USERS_DIR` must point to the same host directory that is mounted as `users/`, otherwise Docker cannot bind it into workers.
- `skeleton` files must be readable by uid 10001 (`umask 022` is enough).
- Never run one Telegram session in two places at once.
- Logs: `docker compose logs -f`; a worker: `docker logs ub-user-<telegram_id>`.
- Do not publish `.env` or print `docker compose config`: they contain tokens.
