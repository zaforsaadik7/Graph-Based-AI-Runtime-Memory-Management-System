"""Safety tests for the local migration history gate."""

from pathlib import Path
from runpy import run_path

import pytest

guard = run_path(str(Path(__file__).parents[2] / "scripts" / "migration_guard.py"))
EXPECTED_CHANGESETS = guard["EXPECTED_CHANGESETS"]
validate_history = guard["validate_history"]
EXPECTED_INDEXES = guard["EXPECTED_INDEXES"]


def test_source_payload_reference_index_is_required_by_migration_postflight():
    assert "source_payload_ref" in EXPECTED_INDEXES


@pytest.mark.parametrize("count", range(len(EXPECTED_CHANGESETS) + 1))
def test_migration_history_accepts_only_an_ordered_known_prefix(count):
    rows = [{"id": item, "execType": "EXECUTED"} for item in EXPECTED_CHANGESETS[:count]]
    validate_history(rows, complete=False)


def test_postflight_requires_the_complete_ordered_migration_history():
    rows = [{"id": item, "execType": "EXECUTED"} for item in EXPECTED_CHANGESETS]
    validate_history(rows, complete=True)

    with pytest.raises(ValueError, match="ordered project changeset sequence"):
        validate_history(rows[:-1], complete=True)


@pytest.mark.parametrize(
    "rows",
    [
        [{"id": "legacy-unexpected", "execType": "EXECUTED"}],
        [{"id": EXPECTED_CHANGESETS[0], "execType": "FAILED"}],
        [
            {"id": EXPECTED_CHANGESETS[1], "execType": "EXECUTED"},
            {"id": EXPECTED_CHANGESETS[0], "execType": "EXECUTED"},
        ],
    ],
)
def test_migration_history_rejects_unknown_failed_or_misordered_entries(rows):
    with pytest.raises(ValueError):
        validate_history(rows, complete=False)
