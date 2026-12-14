# UB Server

The server stack has four roles:

- `bot`: aiogram polling bot that opens the Mini App.
- `web`: HTTPS-facing Mini App API and Telethon login flow.
- `orchestrator`: private worker launcher. It is the only service with Docker socket access.
- tenant workers: one isolated `ub-worker` container per Telegram user.

This is the `server` repository. Clone `skeleton` inside this repository directory (ignored by the server Git repo, referenced by Compose through `SKELETON_DIR`). The module catalog (`modules/`) is not a clone: `scripts/sync_modules.py` builds it from the repositories listed in `modules.sources.json`.

Nothing from `skeleton` or the catalog is baked into any image. The worker image holds only Python and dependencies; `skeleton/` is bind-mounted read-only at `/app/skeleton` and each tenant's `data/` and `modules/` are mounted over `skeleton/data` and `skeleton/modules`. The control images mount `./app` read-only. Code changes need a restart, not a rebuild. Only server-allowlisted modules are shown. Python source is installed into each tenant's module directory; runtime config, state, databases, and bot tokens are created separately per tenant.

## Configure

The local `.env` is ignored by this repository. It already contains the temporary bot token supplied for this setup. Do not publish it; rotate it with BotFather before exposing the service to real users.

Fill these values in `.env`:

- `TELEGRAM_API_ID` and `TELEGRAM_API_HASH`: server-side Telegram application credentials from `my.telegram.org`.
- `TELEGRAM_DEVICE_PROFILE`: metadata sent by the registration client. Defaults to `iphone_14_pro_max`; use `telethon_default` to compare with Telethon's default device metadata. Profiles live in `app/device_profiles.py`. This does not change the worker or control code delivery.
- `WEBAPP_URL`: public HTTPS URL serving this Mini App. Telegram Web Apps do not work from a plain HTTP or localhost URL.
- `HOST_USERS_DIR`: absolute path to `server/users` as seen by the Docker daemon. On a Linux host, for example, `/opt/ub/server/users`.
- `HOST_SKELETON_DIR`: absolute path to the `skeleton` checkout as seen by the Docker daemon (mounted into every worker).
- `SKELETON_DIR`, `MODULES_DIR`: paths used by Compose itself (default `./skeleton`, `./modules`).
- `ORCHESTRATOR_TOKEN`: replace the development value with a long random secret.

The Compose stack binds the web/API to `127.0.0.1:8080` only. TLS is not part of this project: it is handled per server by the separate `caddy` repository (https://github.com/ant-Visor/caddy: clean install gets Let's Encrypt automatically; existing certificates and nginx are covered separately). Set `WEBAPP_URL` to the public HTTPS URL and restart the bot service. For local development, a temporary HTTPS tunnel can forward to port 8080.

## Run

From this directory, after cloning `skeleton` into `server/skeleton` and building the catalog (see below):

```sh
docker compose up --build
```

Compose builds `ub-worker:local` through a one-shot image-build service, then starts the orchestrator and control plane. Send `/start` to the configured bot and open the Mini App. `base` is always enabled and `spaceTW` is selected by default. The Telegram account logged into the Mini App must match the account authorized by phone/code. After authorization, the server creates that user's data/module directories and starts their worker.

`spaceTW` creates its notification bot through BotFather on the user's account during the first worker start. That token and its state/database are written only under that user's module directory.

## Interactive Telegram login test

From the `server` directory with `TELEGRAM_API_ID` and `TELEGRAM_API_HASH` set in `.env`:

```sh
docker compose --profile check-code run --rm --no-deps check-code
```

This runs `check_code/cc.py` in the foreground using the existing worker image (`WORKER_IMAGE`, default `ub-worker:local`). If the image is missing, run `docker compose build worker-image` first. `run` starts only the diagnostic container and attaches the terminal so you can enter the phone number, login code, and 2FA password if prompted. Do not use `-d` or `-T` for this test.

The script is mounted read-only; script changes do not require an image rebuild. Telethon uses an in-memory session and does not write a session file. A successful login may still appear in Telegram's active sessions; revoke the test login there if no longer needed. The test neither launches userbot modules nor uses existing users' sessions. It prints the Telethon version in the worker image, which may differ from the `web` image.

## Storage and module catalog

```text
server/users/<telegram_id>/
  data/                 # Telethon session, server API credentials, selection
  modules/<module_id>/  # per-user module source and persistent module files
```

The worker receives only that user's two directories. Worker filesystems are read-only outside those mounts and `/tmp`; workers have memory, CPU, and PID limits. The control service does not receive Docker socket access.

The catalog directory (`MODULES_DIR`, default `./modules`) is bind-mounted read-only into web and orchestrator containers and is built by `scripts/sync_modules.py` from `modules.sources.json` (copy `modules.sources.example.json`). Each source repo contains `<module-id>/<semver>/{module.json,__init__.py,...}`; the script clones each source into `.modules-src/`, merges the releases, fails if two sources provide the same `id@version`, and updates the catalog in place (the directory is bind-mounted, so it is never replaced). It refuses to write into a git checkout. Being in the catalog does not expose a module: only `SERVER_MODULE_ALLOWLIST` entries are offered. Releases are immutable version directories, for example `modules/spaceTW/1.0.0/`; the backend lists the highest semantic version allowed.

```sh
cp modules.sources.example.json modules.sources.json   # then edit
python scripts/sync_modules.py
``` The worker image only needs rebuilding when the skeleton runtime or its Python dependencies change. Each tenant records its installed module versions in `data/installed-modules.json`.

When a module is selected, the orchestrator copies only `.py` files from its selected catalog release into that tenant's existing module folder, preserving config, state, and databases. That per-user folder is then bind-mounted into the worker. Initial registration installs the latest catalog version and records it; existing tenants remain pinned to their copied version. The user-facing update action is not implemented in this first server slice. Before adding it, define backup/migration behavior for module databases.

## Important limitations

- Pending login clients are held in control-process memory and expire after ten minutes. If the control service restarts during authorization, the user starts registration again.
- The test bot token has been placed in the ignored local `.env`; do not commit it. Rotate it before public deployment.
- `spaceTW` automation depends on the user's account being able to create a bot through BotFather. Worker startup logs are available with `docker compose logs -f` and `docker logs ub-user-<telegram_id>`.
- `HOST_USERS_DIR` must identify the same host directory mounted as `server/users`; otherwise the Docker daemon cannot bind the tenant folders into workers.
- This repository intentionally ignores the nested `skeleton/` clone and the generated `modules/` catalog. Keep each repository's Git history separate.
- `skeleton/data` and `skeleton/modules` must exist before workers start (they are tracked as placeholders in the skeleton repo): Docker cannot create mount points inside the read-only skeleton mount.
- The skeleton files must be readable by uid 10001 (default `umask 022` is fine).

## Local run without the control plane

Emulates a single-user (Termux-like) install with your own `api_id`/`api_hash`: skeleton runs from the mounted checkout and prompts in the console. Data lives in `server/local/data` and modules go into `server/local/modules/<id>/` (flat, e.g. copy `modules/base/1.0.0/*.py` to `local/modules/base/`).

```sh
docker compose build worker-image
docker compose --profile local run --rm local-ub      # first login, interactive
```

On Linux set `LOCAL_UID`/`LOCAL_GID` to your user so `local/` stays writable.
