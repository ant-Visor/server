# UB Server

[Русский](README.md)

Multi-user userbot server. “Мой userbot” (My userbot) shows status and creates/starts the user's Docker worker with a saved session or after a new login. Settings manages modules, device and language and restarts an existing container.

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
│   ├── base/__init__.py
│   └── spaceTW/__init__.py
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

A module is its own Git repository cloned into `modules/`. Installation requires a commit with its sources at the repository root:

```text
modules/<id>/__init__.py   (and the module's other .py files)
```

The list offered to users is the content of `modules/`: each directory with an `__init__.py` appears in the Mini App (names starting with `.` or `_` are skipped). There are no version directories or version selection. `base` is required and always added. To remove a module from the catalog, delete its directory. Access to private repositories (for example a deploy key plus an ssh alias `github-spacetw` for `spaceTW`) is set up by you.

## Update

```sh
./update.sh
```

Updates server and skeleton, rebuilds images and restarts the control services. Then calls `update_modules.sh` to update the shared module catalog and send notifications. Running user workers and their code copies are not changed.

Update modules only:

```sh
bash update_modules.sh           # all repositories in modules/
bash update_modules.sh spaceTW   # one module, or list several names
```

For a nonstandard catalog path, pass the same path used by compose: `MODULES_DIR=../modules bash update_modules.sh`.

The script runs `git pull --ff-only` and asks the orchestrator to notify users. Comparison uses user inventory, not just changes during this pull, so rerunning retries unsuccessful notifications. Successfully sent notifications are not repeated on normal reruns. Other repositories and recipients continue after individual failures; the script returns a nonzero exit code if any failed.

If the catalog was already pulled manually, only check and notify:

```sh
docker compose exec -T orchestrator python -m app.module_admin
docker compose exec -T orchestrator python -m app.module_admin spaceTW
```

A future GitHub Action can call `bash update_modules.sh spaceTW` over SSH. Notifications include changed connected modules, commit subjects and a Settings button. `.unload` does not unsubscribe: saved module checkboxes determine recipients.

When switching to SQLite, update the control services together:

```sh
docker compose stop web orchestrator
git pull --ff-only
docker compose up -d --build --force-recreate --no-deps web bot orchestrator
```

The `user_modules` table is created automatically and the old `users.modules_json` column is dropped. JSON records are not imported. After `del-user.sh`, restore from My userbot.

For this update, run `git pull --ff-only` and `docker compose restart web bot orchestrator` after pending logins finish (restarting web discards them). Send a new `/start` for the renamed button. Existing workers with per-module mounts are recreated once on their next settings application or launch; subsequent changes stop/start the same container with a whole-folder modules mount.

When switching from the versioned catalog, update server and the base/spaceTW repositories together: `__init__.py` must now live directly in `modules/<id>/`. Existing per-user directories are already flat and need no data migration. The old `data/installed-modules.json` is no longer used.

## My userbot: status, restore and registration

The page shows Docker status and worker readiness (`running` alone is not readiness; `healthy` confirms startup). Opening the page does not launch a worker or restore database records.

“Запустить с сохранённой сессией” (Start with saved session) is offered when the container is absent/stopped and session/config files exist. The server checks authorization and account identity, recovers all module folders containing `__init__.py`, installs missing `base` and creates/starts the worker. Existing code and data are preserved, including modules no longer present in the catalog. A revoked session requires a new login; a connection failure does not mean revocation. Starting an already running worker does not interrupt it.

“Создать новую сессию” (Create new session) always performs a new login. Existing files remain until authorization succeeds. After checking the Telegram account against the Mini App user, the server stops the worker, replaces the session/device configuration, recovers modules from disk (with mandatory `base`) and immediately creates/starts the worker. If startup fails after saving the session, retry using the saved-session button without another login.

On the phone-number page the user picks a device type (Userbot by default, PC, laptop, iPhone, Android, tablet), a model and a language (`ru` by default, `en`). The catalog of 39 devices with consistent values (model, OS version, app version) lives in `app/device_profiles.py`.

The choice is saved in `users/<id>/data/config.json` (`device` block) and `skeleton` uses it on every worker connection, so the device in Telegram's session list matches the choice. Without a `device` block skeleton connects as `Userbot`.

## Settings

`/start` sends My userbot and Settings buttons. Settings requires an existing container; otherwise the page points to My userbot. The page offers:

- module selection first, with mandatory `base`;
- device/model and language below, written to `data/config.json` without creating a session;
- one “Применить и перезапустить” (Apply and restart) button: always refresh selected code from available sources and restart, even without changes. Deselection deletes the entire module folder and data after confirmation. A restored module without a catalog source retains its code until deselected.

To temporarily switch a module off or reload it, use `.unload <name>` and `.load <name>` in Telegram. `.load` reloads the user's copy; it does not fetch code from the shared catalog or Git.

Apply and restart: prepare sources → stop worker → save device → check session → refresh selected code and delete deselected folders → set uid 10001 permissions and record commits → start the same worker. Remaining module data and the Telegram session are preserved. Unloaded modules load again on startup. The page waits for readiness and reports the result.

If copying or permissions fail, new commits are not recorded and the worker stays stopped. Fix the problem and press Restart again. A plain `docker restart` does not refresh files.

## Storage

```text
users/<telegram_id>/data/            Telethon session, api credentials
users/<telegram_id>/modules/<id>/    module source and its data (config, state, DB)
state/control.sqlite3               users + user_modules (path set by CONTROL_DB)
```

A worker sees its own `data/` and the whole `users/<id>/modules/` directory mounted at `/app/skeleton/modules`, just like local development. Adding/removing modules changes folder contents, not container mounts. Installation reads `.py` files from a specific committed revision in the local `modules/<id>/` repository, excluding `tests/`, hidden directories and `__pycache__/`. Code and recorded commits therefore agree even during a concurrent `git pull`. Uncommitted changes and untracked source files are not deployed. Each repository needs a commit containing a root `__init__.py`.

SQLite has two tables: `users` stores user status; `user_modules` stores `user_id`, `module_id`, `installed_commit` and `notified_commit`. A module row means a selected checkbox. Settings, restart and notifications use these tables, updated transactionally. A commit identifies installed files; process readiness is reported separately.

`module-inventory.json`, `module-notifications.json`, `enabled-modules.json` and `installed-modules.json` are not used. My userbot recovers selection from saved module folders. Unknown installed revisions after database deletion are marked `restored`, not falsely assigned the current source commit. A later source refresh records the actual installed commit.

Only the shared source and current user copies are kept; there is no separate old-release archive. Changes to Python dependencies still require updating and rebuilding the worker image.

## Delete and restore a user

From the server directory:

```sh
bash del-user.sh 123456789
```

The script calls the running web service's internal API with `ORCHESTRATOR_TOKEN`. Only the target user's mutations are blocked: any executing request finishes, their pending login is cancelled, then the orchestrator stops/removes `ub-user-123456789` and deletes their `user_modules` and `users` rows in one transaction. Target-user requests queued before deletion are rejected so they cannot recreate the deleted record.

Web, orchestrator, the bot and other users' workers remain running; other users' registrations continue. Web and orchestrator must be running for this command. Use the API rather than deleting SQLite rows directly.

**The saved session, configuration and module data in `users/123456789/` are preserved.** Only unfinished login data under `.auth/` is removed. On return, open My userbot and start with the saved session. All saved module folders are restored to inventory with their existing code and data; missing `base` is installed automatically. A revoked session can be replaced on the same page.

This does not revoke the session in Telegram or delete the auxiliary bot in BotFather. Unchecking a module in Settings still deletes that module and its data after confirmation.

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

With a valid saved session, no new login is required: launch from My userbot.

## Move to another server

1. Install server and TLS on the new host; set new `WEBAPP_URL`, `HOST_USERS_DIR`, `HOST_SKELETON_DIR` in `.env`.
2. To move users, copy `users/` and `state/`, but **stop workers and control services on the old server first** for a consistent copy. One session on two servers causes `AUTH_KEY_DUPLICATED`. On the new server, launch from My userbot using the saved session.
3. Update the Mini App URL in BotFather if it was set.

## Local run without the control plane

Emulates a single user (like Termux) with your own `api_id`/`api_hash`. Data goes to `local/data`, modules to `local/modules/<id>/` (flat, e.g. copy `modules/base/*.py` to `local/modules/base/`).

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
