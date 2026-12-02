import pytest

from memory_service.core.neo4j_target import is_local_bolt_uri


@pytest.mark.parametrize(
    ("uri", "expected"),
    [
        ("bolt://127.0.0.1:7687", True),
        ("bolt://localhost:7687", True),
        ("bolt://[::1]:7687", True),
        ("neo4j://db.example.com:7687", False),
        ("bolt://192.168.1.10:7687", False),
        ("bolt://127.0.0.1:9999", False),
        ("bolt://user:password@127.0.0.1:7687", False),
    ],
)
def test_setup_check_only_accepts_local_bolt_targets(uri: str, expected: bool) -> None:
    assert is_local_bolt_uri(uri) is expected
