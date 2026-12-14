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
├── modules/            module catalog, built by scripts/sync_modules.py
├── .modules-src/       clones of module sources (internal)
├── users/<id>/         per-user data: data/ (session) and modules/
├── state/              control-plane database
├── .env                settings (not in git)
└── modules.sources.json  list of module repositories (not in git)
```

Code is not baked into images: `skeleton` and `app/` are bind-mounted, the worker image only holds Python and dependencies. The image is rebuilt only when `skeleton/requirements.txt` changes.

## Install

Requires `git`, `python3`, Docker with compose and a domain with HTTPS (see caddy).

```sh
git clone https://github.com/ant-Visor/server.git
cd server
./install.sh
```

The script clones `skeleton`, creates `.env` (absolute `HOST_USERS_DIR`, `HOST_SKELETON_DIR` and a random `ORCHESTRATOR_TOKEN` are filled in), creates `modules.sources.json` and builds the `modules/` catalog. It is safe to run again.

Then fill in `.env` (`BOT_TOKEN`, `TELEGRAM_API_ID`, `TELEGRAM_API_HASH`, `WEBAPP_URL`) and start:

```sh
docker compose up -d --build
curl -fsS https://<domain>/health
```

Web listens on `127.0.0.1:8080` only; Caddy exposes it. After changing `WEBAPP_URL`, send the bot a new `/start`.

### Module sources

`modules.sources.json` lists the repositories the catalog is built from. By default:

- `modules`: public, base modules, over https.
- `spaceTW`: private, over ssh. It needs a deploy key (GitHub: repository Settings -> Deploy keys) and an ssh alias `github-spacetw` (see the Russian README for the exact commands). Remove the entry if you do not need `spaceTW`.

A source is either a collection repository (`<id>/<semver>/{module.json,__init__.py}`) or a single-module repository (`module.json` and `__init__.py` in the root; the module id is the source `name`).

`SERVER_MODULE_ALLOWLIST` in `.env` (default `base,spaceTW`) decides what users see, not what is in the catalog.

## Update

```sh
./update.sh
```

Runs `git pull` for server and skeleton, rebuilds the catalog, rebuilds images (cached unless dependencies changed) and restarts the control services. It does not touch user workers: they keep the previous code until the user updates. To restart all workers: `docker restart $(docker ps -q --filter label=ub.managed=true)`.

## Storage

```text
users/<telegram_id>/data/            Telethon session, api credentials
users/<telegram_id>/modules/<id>/    module source and its data (config, state, DB)
```

A worker sees only its own two directories; the rest of its filesystem is read-only. On registration the orchestrator copies the `.py` files of the selected modules from the catalog into the user's directory. Installed versions are not updated automatically and are recorded in `data/installed-modules.json`.

## Reinstall

Workers are created by the orchestrator, not compose, so remove them separately:

```sh
mkdir -p ../backup && cp -a users state .env ../backup/
docker compose down
docker rm -f $(docker ps -aq --filter label=ub.managed=true)
cd .. && rm -rf server && git clone https://github.com/ant-Visor/server.git && cd server
./install.sh
cp -a ../backup/users ../backup/state . && cp ../backup/.env .   # skip for a clean install
docker compose up -d --build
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

The device profile used for login is `TELEGRAM_DEVICE_PROFILE` (`app/device_profiles.py`).

## Limitations

- Pending logins live in `web` memory and expire after 10 minutes or on restart.
- `HOST_USERS_DIR` must point to the same host directory that is mounted as `users/`, otherwise Docker cannot bind it into workers.
- `skeleton` files must be readable by uid 10001 (`umask 022` is enough).
- Never run one Telegram session in two places at once.
- Logs: `docker compose logs -f`; a worker: `docker logs ub-user-<telegram_id>`.
- Do not publish `.env` or print `docker compose config`: they contain tokens.
