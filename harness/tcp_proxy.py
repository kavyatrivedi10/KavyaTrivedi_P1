"""Small asyncio TCP proxy with commandable blackhole/drop state."""

from __future__ import annotations

import argparse
import asyncio
from dataclasses import dataclass, field
import logging


LOG = logging.getLogger(__name__)


@dataclass
class ProxyState:
    blackhole: bool = False
    connections: set[tuple[asyncio.StreamReader, asyncio.StreamWriter]] = field(default_factory=set)
    changed: asyncio.Event = field(default_factory=asyncio.Event)

    async def command(self, value: str) -> str:
        value = value.strip().lower()
        if value == "blackhole":
            self.blackhole = True
        elif value == "heal":
            self.blackhole = False
            self.changed.set()
            self.changed = asyncio.Event()
        elif value == "drop":
            for _reader, writer in tuple(self.connections):
                writer.close()
            self.blackhole = False
            self.changed.set()
            self.changed = asyncio.Event()
        elif value == "status":
            return f"blackhole={self.blackhole} connections={len(self.connections)}"
        else:
            return "ERROR commands: blackhole|heal|drop|status"
        return f"OK {value}"


async def _pipe(reader: asyncio.StreamReader, writer: asyncio.StreamWriter, state: ProxyState) -> None:
    while True:
        if state.blackhole:
            await state.changed.wait()
            continue
        try:
            data = await reader.read(65536)
        except (ConnectionError, asyncio.IncompleteReadError):
            break
        if not data:
            break
        writer.write(data)
        await writer.drain()


async def proxy_client(
    client_reader: asyncio.StreamReader,
    client_writer: asyncio.StreamWriter,
    state: ProxyState,
    target_host: str,
    target_port: int,
) -> None:
    try:
        server_reader, server_writer = await asyncio.open_connection(target_host, target_port)
    except OSError:
        client_writer.close()
        await client_writer.wait_closed()
        return
    pair = (client_reader, client_writer)
    state.connections.add(pair)
    try:
        await asyncio.gather(
            _pipe(client_reader, server_writer, state),
            _pipe(server_reader, client_writer, state),
        )
    finally:
        state.connections.discard(pair)
        client_writer.close()
        server_writer.close()
        await asyncio.gather(client_writer.wait_closed(), server_writer.wait_closed(), return_exceptions=True)


async def control_client(reader: asyncio.StreamReader, writer: asyncio.StreamWriter, state: ProxyState) -> None:
    try:
        command = (await reader.readline()).decode().strip()
        writer.write((await state.command(command) + "\n").encode())
        await writer.drain()
    finally:
        writer.close()
        await writer.wait_closed()


async def run(args: argparse.Namespace) -> None:
    state = ProxyState()
    proxy = await asyncio.start_server(
        lambda r, w: proxy_client(r, w, state, args.target_host, args.target_port),
        args.listen_host,
        args.listen_port,
    )
    control = await asyncio.start_server(
        lambda reader, writer: control_client(reader, writer, state),
        args.control_host,
        args.control_port,
    )
    LOG.info("proxy listening=%s:%s control=%s:%s target=%s:%s", args.listen_host, args.listen_port, args.control_host, args.control_port, args.target_host, args.target_port)
    async with proxy, control:
        await asyncio.gather(proxy.serve_forever(), control.serve_forever())


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--listen-host", default="127.0.0.1")
    parser.add_argument("--listen-port", type=int, required=True)
    parser.add_argument("--control-host", default="127.0.0.1")
    parser.add_argument("--control-port", type=int, required=True)
    parser.add_argument("--target-host", default="127.0.0.1")
    parser.add_argument("--target-port", type=int, default=5432)
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    asyncio.run(run(args))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
