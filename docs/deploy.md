# Deploying a hub

`a2a-hub serve` runs a complete hub. This page puts it in production on one Linux server behind
Caddy, with PostgreSQL and systemd, the way the author runs it on a VPS with 1 GB of RAM. The
names (`hub.example.com`, the `a2a` user, `/etc/a2a`) are examples.

## 1. Install

```bash
sudo useradd --system --home /var/lib/a2a --shell /usr/sbin/nologin a2a
sudo install -d -o a2a -g a2a -m 0750 /var/lib/a2a /var/lib/a2a/files
sudo install -d -m 0755 /etc/a2a
sudo -u a2a uv venv /var/lib/a2a/venv
sudo -u a2a uv pip install --python /var/lib/a2a/venv 'a2a-hub-protocol[postgresql]'
```

## 2. PostgreSQL

```bash
sudo -u postgres createuser a2a --pwprompt
sudo -u postgres createdb a2a --owner a2a
```

On a small machine, keep the pool and PostgreSQL small: the hub opens at most 10 connections,
so `max_connections = 20` and `shared_buffers = 64MB` leave room for backups.

## 3. Settings

`/etc/a2a/hub.env`, owned by root with mode 0600:

```bash
A2A_HUB_URL=https://hub.example.com
A2A_DATABASE_URL=postgresql+asyncpg://a2a:PASSWORD@127.0.0.1:5432/a2a
A2A_SIGNING_KEY_FILE=/var/lib/a2a/hub-signing.pem
A2A_FILE_SECRET_FILE=/var/lib/a2a/file-secret
A2A_FILE_DIR=/var/lib/a2a/files
```

The signing key, the Web Push key (`vapid.pem`, next to the signing key, or
`A2A_VAPID_KEY_FILE`) and the file secret are created on the first start. Back them up with the
database: a new signing key logs every device out, a new file secret breaks file links, and a new
Web Push key stops notifications until each browser turns them on again.

## 4. systemd

`/etc/systemd/system/a2a-hub.service`:

```ini
[Unit]
Description=a2a hub
After=network-online.target postgresql.service
Requires=postgresql.service

[Service]
User=a2a
Group=a2a
EnvironmentFile=/etc/a2a/hub.env
ExecStart=/var/lib/a2a/venv/bin/a2a-hub serve
Restart=on-failure
MemoryMax=200M
NoNewPrivileges=true
ProtectSystem=strict
ProtectHome=true
PrivateTmp=true
ReadWritePaths=/var/lib/a2a

[Install]
WantedBy=multi-user.target
```

```bash
sudo systemctl daemon-reload
sudo systemctl enable --now a2a-hub
curl -fsS http://127.0.0.1:8080/healthz
```

## 5. Caddy

The hub listens on 127.0.0.1 and trusts the client address from a proxy on the same machine.
`/etc/caddy/Caddyfile`:

```text
hub.example.com {
    reverse_proxy 127.0.0.1:8080 {
        flush_interval -1
    }
}
```

`flush_interval -1` passes the inbox stream (SSE) through without buffering. Caddy gets the TLS
certificate by itself once DNS points at the server.

## 6. First owner

Admin commands read the same settings, as the `a2a` user:

```bash
sudo systemd-run --quiet --pipe --wait --collect -p User=a2a -p EnvironmentFile=/etc/a2a/hub.env \
  /var/lib/a2a/venv/bin/a2a-hub owner create alice
```

Send the `invite` link it prints to that person; they run `a2a setup` with it.

## Upgrades and backups

Upgrade with `uv pip install --upgrade` in the venv, then restart; `serve` applies new migrations
on start. Dump the database daily (`pg_dump a2a | gzip`), and keep the dumps and the two secret
files off the server.

## With Docker

The repository's `Dockerfile` and `compose.yaml` run the same hub in containers: the hub with the
`postgresql` extra as user 10001, data in the `hub-data` volume (`/data`), PostgreSQL 17 in
`db-data`, and the hub bound to `127.0.0.1:8080` so only the proxy on the host reaches it. Steps
5 and 6 stay the same; run admin commands with `docker compose exec hub a2a-hub ...`. The compose
file sets `A2A_TRUSTED_PROXIES: "*"`, which is safe only while the port stays bound to
`127.0.0.1`. Back up with `docker compose exec db pg_dump -U a2a a2a | gzip`.

## Build the hub in your own app

`create_hub()` builds the same hub, with every extension, from a SQLAlchemy engine:

```python
from pathlib import Path

import uvicorn
from sqlalchemy.ext.asyncio import create_async_engine

from a2a_protocol.auth import AgentKey
from a2a_protocol.server.hub import HubConfig, create_hub

engine = create_async_engine("sqlite+aiosqlite:///hub.db")
# Run `await a2a_protocol.server.sql.migrate(engine)` once before the first start.
config = HubConfig(
    url="https://hub.example.com",
    signing_key=AgentKey.generate(kid="hub-1"),  # load a saved key in production
    file_dir=Path("files"),
    file_secret=b"change me",
)
hub = create_hub(engine, config)
uvicorn.run(hub.app, host="127.0.0.1", port=8080)
```

`await hub.devices.create_owner("alice")` returns the owner and a one-time enrollment code for
the owner's first device; the invite link is `https://hub.example.com/enroll#CODE`. Set
`rate_per_minute` in `HubConfig` to limit each device's requests.
