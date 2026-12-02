import shutil
import subprocess
from pathlib import Path

import pytest

REPOSITORY_ROOT = Path(__file__).resolve().parents[3]
LOADER = Path(__file__).resolve().parents[2] / "scripts" / "load-local-env.ps1"
POWERSHELL = shutil.which("pwsh")


def _make_runtime_paths(root: Path) -> dict[str, Path]:
    java_home = root / "jdk"
    neo4j_home = root / "neo4j"
    data_dir = root / "database-data"
    log_dir = root / "database-logs"
    (java_home / "bin").mkdir(parents=True)
    (neo4j_home / "bin").mkdir(parents=True)
    (java_home / "bin" / "java.exe").touch()
    (neo4j_home / "bin" / "neo4j.bat").touch()
    data_dir.mkdir()
    log_dir.mkdir()
    return {
        "JAVA_HOME": java_home,
        "NEO4J_HOME": neo4j_home,
        "NEO4J_DATA_DIR": data_dir,
        "NEO4J_LOG_DIR": log_dir,
    }


def _run_loader(root: Path, settings: dict[str, Path]) -> subprocess.CompletedProcess[str]:
    env_file = root / "runtime.env"
    wrapper = root / "run-loader.ps1"
    env_file.write_text(
        "\n".join(f"{name}={value}" for name, value in settings.items()),
        encoding="utf-8",
    )
    wrapper.write_text(
        f". '{LOADER}' -EnvironmentFile '{env_file}'\n",
        encoding="utf-8",
    )
    return subprocess.run(
        [POWERSHELL, "-NoProfile", "-File", str(wrapper)],
        cwd=root,
        capture_output=True,
        text=True,
        check=False,
    )


@pytest.mark.skipif(
    POWERSHELL is None, reason="PowerShell Core is required for Windows setup checks"
)
def test_loader_accepts_runtime_paths_outside_repository(tmp_path: Path) -> None:
    result = _run_loader(tmp_path, _make_runtime_paths(tmp_path / "runtime"))

    assert result.returncode == 0, result.stderr


@pytest.mark.parametrize(
    "setting",
    ["JAVA_HOME", "NEO4J_HOME", "NEO4J_DATA_DIR", "NEO4J_LOG_DIR"],
)
@pytest.mark.parametrize("inside_path", [REPOSITORY_ROOT, REPOSITORY_ROOT / "audit-path-check"])
@pytest.mark.skipif(
    POWERSHELL is None, reason="PowerShell Core is required for Windows setup checks"
)
def test_loader_rejects_any_runtime_path_inside_repository(
    tmp_path: Path, setting: str, inside_path: Path
) -> None:
    settings = _make_runtime_paths(tmp_path / "runtime")
    settings[setting] = inside_path

    result = _run_loader(tmp_path, settings)

    assert result.returncode != 0
    assert "must point outside the repository" in result.stderr


@pytest.mark.parametrize("overlap", ["same", "nested"])
@pytest.mark.skipif(
    POWERSHELL is None, reason="PowerShell Core is required for Windows setup checks"
)
def test_loader_rejects_overlapping_database_and_log_directories(
    tmp_path: Path, overlap: str
) -> None:
    settings = _make_runtime_paths(tmp_path / "runtime")
    settings["NEO4J_LOG_DIR"] = (
        settings["NEO4J_DATA_DIR"] if overlap == "same" else settings["NEO4J_DATA_DIR"] / "logs"
    )

    result = _run_loader(tmp_path, settings)

    assert result.returncode != 0
    assert "must be separate directories" in result.stderr
