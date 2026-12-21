"""Hub app factory and the pieces it is built from. Needs the `server` extra."""

try:
    import alembic  # noqa: F401
    import sqlalchemy  # noqa: F401
except ImportError as e:
    raise ImportError("the hub needs the server extra: pip install 'a2a-hub-protocol[server]'") from e

from a2a_protocol.server.app import create_hub_app
from a2a_protocol.server.echo import EchoExecutor

__all__ = ["EchoExecutor", "create_hub_app"]
