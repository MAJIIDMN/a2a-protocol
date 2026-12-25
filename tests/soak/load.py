"""Load for soak.sh: device 0 sends to devices 1..N in a shared session while each of them reads
its inbox stream, acks what arrives and drops the stream every few seconds to reconnect."""

import os
import random
import sys
import time
from pathlib import Path

import anyio

from a2a_protocol.client import ClientConfig, HubClient

work, devices, minutes = Path(sys.argv[1]), int(sys.argv[2]), float(sys.argv[3])
deadline = time.monotonic() + minutes * 60
counts: dict[str, int] = {"sent": 0, "received": 0}


def failed(e: Exception) -> None:
    name = f"error {type(e).__name__}: {str(e)[:80]}"
    counts[name] = counts.get(name, 0) + 1


def client(i: int) -> HubClient:
    os.environ["A2A_KEY"] = str(work / f"d{i}.pem")
    return HubClient.from_config(ClientConfig.load(work / f"d{i}.yaml", cwd=work))


async def reader(c: HubClient) -> None:
    while time.monotonic() < deadline:
        stop = anyio.Event()
        with anyio.move_on_after(random.uniform(2, 8)):
            try:
                async for item in c.inbox(stop=stop):
                    counts["received"] += 1
                    await c.call("inbox/Ack", {"itemIds": [item["itemId"]]})
            except Exception as e:
                failed(e)
                await anyio.sleep(1)
        stop.set()


async def main() -> None:
    sender = client(0)
    session = (await sender.call("session/Create", {"slug": "soak"}))["session"]["sessionId"]
    code = (await sender.call("session/Code", {"session": session, "rotate": True}))["code"]
    readers = [client(i) for i in range(1, devices + 1)]
    for c in readers:
        await c.call("session/Join", {"code": code})
        c.session = session
    sender.session = session
    async with anyio.create_task_group() as tg:
        for c in readers:
            tg.start_soon(reader, c)
        while time.monotonic() < deadline:
            try:
                await sender.send(f"{random.choice(readers).agent_id}", "soak ping", context_id=session)
                counts["sent"] += 1
            except Exception as e:
                failed(e)
            await anyio.sleep(0.05)
    print(counts, flush=True)


anyio.run(main)
