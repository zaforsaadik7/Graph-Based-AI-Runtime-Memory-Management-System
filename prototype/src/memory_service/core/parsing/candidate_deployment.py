"""Host-side verification of an installed parser evaluation runtime."""

from __future__ import annotations

import argparse
import ctypes
import hashlib
import json
import re
import shutil
import stat
import sys
from importlib.metadata import distributions
from os import stat_result
from pathlib import Path

if sys.platform == "win32":
    _get_file_attributes = ctypes.WinDLL("kernel32", use_last_error=True).GetFileAttributesW
    _get_file_attributes.argtypes = [ctypes.c_wchar_p]
    _get_file_attributes.restype = ctypes.c_uint32
else:
    _get_file_attributes = None


def _unaliased_stat(path: Path) -> stat_result:
    if _get_file_attributes is not None:
        windows_path = str(path)
        extended_path = (
            "\\\\?\\UNC\\" + windows_path[2:]
            if windows_path.startswith("\\\\") else "\\\\?\\" + windows_path
        )
        attributes = _get_file_attributes(extended_path)
        if attributes == 0xFFFFFFFF:
            raise ctypes.WinError(ctypes.get_last_error())
        if attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT:
            raise ValueError("candidate package path is aliased")
    info = path.lstat()
    if stat.S_ISLNK(info.st_mode):
        raise ValueError("candidate package path is aliased")
    return info


def _manifest_name(requirements: Path) -> str:
    return requirements.stem.removesuffix("-windows-x64") + "-deployment.json"


def _sha256(path: Path) -> str:
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def _model_manifest(requirements: Path) -> Path | None:
    stem = requirements.stem.removesuffix("-windows-x64")
    if stem in {"m6-ppocr-v6-small", "m6-silero-vad-6-2-3", "m6-whisper-base-cpu"}:
        return requirements.with_name(f"{stem}-models.json")
    return None


def _verify_models(directory: Path, manifest: Path) -> str:
    if not stat.S_ISDIR(_unaliased_stat(directory).st_mode):
        raise ValueError("candidate models must be in an owned directory")
    catalog = json.loads(manifest.read_text(encoding="utf-8"))
    if {entry.name for entry in directory.iterdir()} != {model["name"] for model in catalog}:
        raise ValueError("candidate model directories differ from the model lock")
    for model in catalog:
        root = directory / model["name"]
        if not stat.S_ISDIR(_unaliased_stat(root).st_mode):
            raise ValueError("candidate model directory is not owned")
        actual_files = {entry.name for entry in root.iterdir()}
        if actual_files != {file["filename"] for file in model["files"]}:
            raise ValueError("candidate model files differ from the model lock")
        for file in model["files"]:
            path = root / file["filename"]
            info = _unaliased_stat(path)
            if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
                raise ValueError("candidate model must own each file")
            if info.st_size != file["bytes"] or _sha256(path) != file["sha256"]:
                raise ValueError("candidate model file differs from its pinned hash")
    return _sha256(manifest)


def _deployment(environment: Path, requirements: Path) -> dict:
    packages = environment / "Lib" / "site-packages"
    for directory in (environment, packages.parent, packages):
        if not stat.S_ISDIR(_unaliased_stat(directory).st_mode):
            raise ValueError("candidate packages must be in the approved environment")
    pins = {}
    for line in requirements.read_text(encoding="utf-8").splitlines():
        match = re.fullmatch(r"([\w-]+)==([^ ]+) --hash=sha256:[a-f0-9]{64}", line)
        if match:
            pins[match[1]] = match[2]
        elif line.strip() and not line.lstrip().startswith("#"):
            raise ValueError("candidate lock contains an unpinned requirement")
    files = {}
    pending = [packages]
    while pending:
        for path in pending.pop().iterdir():
            info = _unaliased_stat(path)
            if stat.S_ISDIR(info.st_mode):
                pending.append(path)
            elif stat.S_ISREG(info.st_mode) and info.st_nlink == 1:
                files[path.relative_to(packages).as_posix()] = _sha256(path)
            else:
                raise ValueError("candidate package must own its installed files")
    installed = [
        (re.sub(r"[-_.]+", "-", dist.metadata["Name"]).lower(), dist.version)
        for dist in distributions(path=[str(packages)])
    ]
    if sorted(installed) != sorted(pins.items()):
        raise ValueError("installed candidate packages differ from the lock")
    base = Path(sys.base_prefix).resolve()
    record = {
        "format": 1,
        "python_version": list(sys.version_info[:3]),
        "python_base": str(base),
        "pythonw_sha256": _sha256(base / "pythonw.exe"),
        "python_dll_sha256": _sha256(base / "python312.dll"),
        "requirements_sha256": _sha256(requirements),
        "packages": pins,
        "files": files,
    }
    if (manifest := _model_manifest(requirements)) is not None:
        record["models_manifest_sha256"] = _verify_models(environment / "models", manifest)
    return record


def verify_deployment(environment: Path, requirements: Path) -> None:
    manifest = environment / _manifest_name(requirements)
    if not stat.S_ISDIR(_unaliased_stat(environment).st_mode):
        raise ValueError("candidate runtime must be an owned directory")
    info = _unaliased_stat(manifest)
    if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
        raise ValueError("candidate manifest must be an owned file")
    supplied = json.loads(manifest.read_text(encoding="utf-8"))
    if supplied != _deployment(environment, requirements):
        raise ValueError("candidate deployment differs from its verified installation")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("record", "verify", "stage-models"))
    parser.add_argument("environment", type=Path)
    parser.add_argument("requirements", type=Path)
    parser.add_argument("model_source", type=Path, nargs="?")
    args = parser.parse_args()
    # Keep the supplied directory entry visible to the reparse check.
    environment = args.environment.absolute()
    if args.action == "stage-models":
        model_manifest = _model_manifest(args.requirements)
        if model_manifest is None or args.model_source is None:
            parser.error("model staging requires a model lock and source")
        source = args.model_source.absolute()
        _verify_models(source, model_manifest)
        shutil.copytree(source, environment / "models", symlinks=True)
        _verify_models(environment / "models", model_manifest)
        return
    if args.model_source is not None:
        parser.error("model source is accepted only when staging models")
    if args.action == "verify":
        verify_deployment(environment, args.requirements)
        return
    manifest = environment / _manifest_name(args.requirements)
    record = _deployment(environment, args.requirements)
    with manifest.open("x", encoding="utf-8") as stream:
        json.dump(record, stream, indent=2, sort_keys=True)
        stream.write("\n")


if __name__ == "__main__":
    main()
