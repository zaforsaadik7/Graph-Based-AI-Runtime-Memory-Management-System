"""Local Neo4j target validation for setup and connectivity checks."""

from urllib.parse import urlsplit


def is_local_bolt_uri(uri: str) -> bool:
    """Accept only the local Bolt address used by the prototype setup check."""
    try:
        parsed = urlsplit(uri)
        return (
            parsed.scheme == "bolt"
            and parsed.hostname in {"127.0.0.1", "localhost", "::1"}
            and parsed.port == 7687
            and parsed.username is None
            and parsed.password is None
        )
    except ValueError:
        return False
