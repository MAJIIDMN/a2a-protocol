"""Hub app factory and the pieces it is built from."""

from a2a_protocol.server.app import create_hub_app
from a2a_protocol.server.echo import EchoExecutor

__all__ = ["EchoExecutor", "create_hub_app"]
