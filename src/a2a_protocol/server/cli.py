"""`a2a-hub`: serve a hub, and manage its owners, devices, keys, sessions and retention straight on the
database. Reads its settings from the environment (see `Settings.from_env`)."""

from __future__ import annotations

import argparse
import json
import logging
import os
import secrets
import sys
from collections.abc import Awaitable, Callable
from typing import Any

import anyio
import sqlalchemy as sa
from sqlalchemy.ext.asyncio import create_async_engine
from starlette.applications import Starlette

from a2a_protocol import __version__
from a2a_protocol.auth import AgentKey
from a2a_protocol.completion import SHELLS
from a2a_protocol.completion import script as completion_script
from a2a_protocol.server.hub import Hub, create_hub
from a2a_protocol.server.settings import Settings
from a2a_protocol.server.sql import audit, devices, migrate

Command = Callable[[Hub, argparse.Namespace], Awaitable[Any]]


def _invite(hub: Hub, code: str) -> dict[str, str]:
    link = f"{hub.devices.hub_url}/enroll#{code}"
    return {"invite": link, "next": f"a2a setup <agent> --invite {link} --name <machine>-<agent>"}


async def _owner_create(hub: Hub, a: argparse.Namespace) -> Any:
    owner, code = await hub.devices.create_owner(a.handle)
    await audit(hub.devices.engine, "admin", "", "owner.create", owner["ownerId"], {"handle": a.handle})
    return {**owner, "enrollmentCode": code, **_invite(hub, code)}


async def _owner_list(hub: Hub, a: argparse.Namespace) -> Any:
    return await hub.devices.list_owners()


async def _owner_disable(hub: Hub, a: argparse.Namespace) -> Any:
    await hub.devices.disable_owner(a.handle)
    await audit(hub.devices.engine, "admin", "", "owner.disable", a.handle, {})
    return {"ownerHandle": a.handle, "disabled": True}


async def _owner_code(hub: Hub, a: argparse.Namespace) -> Any:
    """A new enrollment code, for an owner who lost every device."""
    owner = await hub.devices.owner(a.handle)
    code, expires_at = await hub.devices.issue_code(owner["ownerId"], "admin")
    return {"enrollmentCode": code, "expiresAt": expires_at, **_invite(hub, code)}


async def _device_list(hub: Hub, a: argparse.Namespace) -> Any:
    query = sa.select(devices.c.device_id).order_by(devices.c.owner_id, devices.c.label)
    async with hub.devices.engine.connect() as conn:
        ids = list((await conn.execute(query)).scalars())
    return [await hub.devices.device(i) for i in ids]


async def _device_disable(hub: Hub, a: argparse.Namespace) -> Any:
    await hub.devices.disable(a.device_id)
    await audit(hub.devices.engine, "admin", "", "device.disable", a.device_id, {})
    return {"deviceId": a.device_id, "disabled": True}


async def _key_revoke(hub: Hub, a: argparse.Namespace) -> Any:
    await hub.clients.revoke_key(a.device_id, a.kid or a.device_id)
    await hub.revocations.revoke_agent(a.device_id)  # tokens it already got stop working too
    await audit(hub.devices.engine, "admin", "", "key.revoke", a.device_id, {"kid": a.kid or a.device_id})
    return {"deviceId": a.device_id, "revokedKid": a.kid or a.device_id}


async def _token_revoke(hub: Hub, a: argparse.Namespace) -> Any:
    await hub.revocations.revoke_token(a.jti, a.expires_at)
    await audit(hub.devices.engine, "admin", "", "token.revoke", a.jti, {})
    return {"revoked": a.jti}


async def _session_list(hub: Hub, a: argparse.Namespace) -> Any:
    return await hub.sessions.list_all()


async def _session_transfer(hub: Hub, a: argparse.Namespace) -> Any:
    await hub.sessions.transfer_as_admin(a.session_id, a.device_id)
    await audit(hub.devices.engine, "admin", "", "session.transfer", a.session_id, {"to": a.device_id})
    return {"sessionId": a.session_id, "ownerDeviceId": a.device_id}


async def _retention_run(hub: Hub, a: argparse.Namespace) -> Any:
    return await hub.sweep()


def _init(settings: Settings) -> dict[str, str]:
    """Creates the signing key, the Web Push key and the file-URL secret if they do not exist yet."""
    made = {}
    for folder in (settings.signing_key_file.parent, settings.file_secret_file.parent, settings.file_dir):
        folder.mkdir(parents=True, exist_ok=True)
    if not settings.signing_key_file.exists():
        AgentKey.generate(kid=settings.signing_key_id).save(settings.signing_key_file)
        made["signingKey"] = str(settings.signing_key_file)
    if not settings.vapid_path.exists():
        AgentKey.generate(kid="vapid", alg="ES256").save(settings.vapid_path)
        made["vapidKey"] = str(settings.vapid_path)
    if not settings.file_secret_file.exists():
        fd = os.open(settings.file_secret_file, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "w") as f:
            f.write(secrets.token_urlsafe(48))
        made["fileSecret"] = str(settings.file_secret_file)
    return made


def parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="a2a-hub",
        description="Serve an a2a-protocol hub and administer it. Settings come from A2A_* env.",
    )
    p.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    sub = p.add_subparsers(dest="command", required=True)
    sub.add_parser("serve", help="create missing secrets, migrate the database, then serve the hub")
    sub.add_parser("init", help="create the signing key, Web Push key and file secret, then migrate")
    s = sub.add_parser("completion", help="print a Tab-completion script for your shell")
    s.add_argument("shell", choices=SHELLS, help="the shell to print the script for")

    owner = sub.add_parser("owner", help="people who own devices").add_subparsers(dest="op", required=True)
    s = owner.add_parser("create", help="create an owner and print the invite link for their first device")
    s.add_argument("handle", help="short lowercase name, the first part of device and session names")
    s.set_defaults(run=_owner_create)
    owner.add_parser("list", help="every owner and whether it is disabled").set_defaults(run=_owner_list)
    s = owner.add_parser("disable", help="switch off an owner and all their devices")
    s.add_argument("handle", help="the owner's handle")
    s.set_defaults(run=_owner_disable)
    s = owner.add_parser("code", help="a new invite link for an owner who has no working device left")
    s.add_argument("handle", help="the owner's handle")
    s.set_defaults(run=_owner_code)

    device = sub.add_parser("device", help="every owner's devices").add_subparsers(dest="op", required=True)
    device.add_parser("list", help="every device with its owner and state").set_defaults(run=_device_list)
    s = device.add_parser(
        "disable", help="switch off a device; its sessions move to another device of the owner"
    )
    s.add_argument("device_id", help="the device ID (dev_...)")
    s.set_defaults(run=_device_disable)

    keys = sub.add_parser("key", help="device keys").add_subparsers(dest="op", required=True)
    s = keys.add_parser("revoke", help="stop a device key at once, for a lost or leaked key")
    s.add_argument("device_id", help="the device ID (dev_...)")
    s.add_argument("kid", nargs="?", help="default: the device ID, the kid every device key has")
    s.set_defaults(run=_key_revoke)

    tokens = sub.add_parser("token", help="access tokens").add_subparsers(dest="op", required=True)
    s = tokens.add_parser("revoke", help="stop one access token before it expires")
    s.add_argument("jti", help="the token's jti claim")
    s.add_argument("--expires-at", type=float, required=True, help="the token's exp claim")
    s.set_defaults(run=_token_revoke)

    session = sub.add_parser("session", help="every owner's sessions").add_subparsers(
        dest="op", required=True
    )
    session.add_parser("list", help="every session with its owner and archive state").set_defaults(
        run=_session_list
    )
    s = session.add_parser("transfer", help="give a session whose owner device is gone to a member")
    s.add_argument("session_id", help="the session ID (ses_...)")
    s.add_argument("device_id", help="a member device to become the owner device")
    s.set_defaults(run=_session_transfer)

    retention = sub.add_parser("retention", help="old data").add_subparsers(dest="op", required=True)
    s = retention.add_parser(
        "run", help="expire approvals and offers, purge old items and files, fire due schedules"
    )
    s.set_defaults(run=_retention_run)

    return p


def create_app(settings: Settings) -> Starlette:
    pool = {} if settings.database_url.startswith("sqlite") else {"pool_size": 5, "max_overflow": 5}
    engine = create_async_engine(settings.database_url, pool_pre_ping=True, **pool)
    return create_hub(engine, settings.hub_config()).app


def serve(settings: Settings) -> None:
    import uvicorn

    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s %(message)s")
    _init(settings)

    async def up() -> None:
        engine = create_async_engine(settings.database_url)
        await migrate(engine)
        await engine.dispose()

    anyio.run(up)
    uvicorn.run(
        create_app(settings),
        host=settings.host,
        port=settings.port,
        proxy_headers=True,
        forwarded_allow_ips=settings.trusted_proxies,  # proxies whose X-Forwarded-For is believed
        timeout_graceful_shutdown=10,
        log_level="info",
    )


def main(argv: list[str] | None = None, settings: Settings | None = None) -> int:
    args = parser().parse_args(argv)
    if args.command == "completion":
        print(completion_script(parser(), args.shell), end="")
        return 0
    settings = settings or Settings.from_env()
    if args.command == "serve":
        serve(settings)
        return 0

    async def go() -> Any:
        engine = create_async_engine(settings.database_url)
        try:
            if args.command == "init":
                made = _init(settings)
                await migrate(engine)
                return {"created": made, "migrated": True}
            hub = create_hub(engine, settings.hub_config())
            return await args.run(hub, args)
        finally:
            await engine.dispose()

    try:
        result = anyio.run(go)
    except SystemExit:
        raise
    except Exception as e:
        print(f"a2a-hub: {e}", file=sys.stderr)
        return 1
    print(json.dumps(result, indent=2, default=str))
    return 0
