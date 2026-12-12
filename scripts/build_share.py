"""Build a source-only ZIP from an explicit allowlist. Never includes local credentials."""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import zipfile
from pathlib import Path

from dotenv import dotenv_values

ROOT = Path(__file__).resolve().parents[1]
ROOT_FILES = (
    "README.md", "USER_MANUAL.md", "CLIENT_INSTRUCTIONS.md", "PUBLISHING.md", "SECURITY.md",
    ".env.example", ".gitignore", ".gitattributes", "pyproject.toml", "requirements.lock.txt",
    "config.auto.example.json", "config.example.json", "mcp.codex.example.toml",
    "mcp.client.example.json",
)


def source_files(root: Path) -> list[Path]:
    files = [root / name for name in ROOT_FILES]
    for directory, pattern in (("src", "*.py"), ("tests", "*.py"), ("scripts", "*.py"),
                                ("profiles", "*.json")):
        files.extend((root / directory).rglob(pattern))
    optional_license = root / "LICENSE"
    if optional_license.is_file():
        files.append(optional_license)
    for path in files:
        if not path.is_file() or path.is_symlink() or not path.resolve().is_relative_to(root.resolve()):
            raise ValueError("Missing, linked or external source file; export stopped.")
    return sorted(files)


def known_secrets(root: Path) -> list[bytes]:
    local = dotenv_values(root / ".env", encoding="utf-8-sig")
    names = ("IMAGE_API_KEY", "JDCLOUD_API_KEY")
    values = {local.get(name) or "" for name in names}
    values.update(os.environ.get(name, "") for name in names)
    return [value.encode("utf-8") for value in values if value]


def build(destination: Path, root: Path = ROOT) -> dict:
    root = root.resolve()
    files = source_files(root)
    secrets = known_secrets(root)
    entries = []
    for path in files:
        data = path.read_bytes()
        if any(secret in data for secret in secrets):
            # Print neither the matched content nor the secret.
            raise ValueError("A known API key was found in a publishable file; export stopped.")
        entries.append((path.relative_to(root).as_posix(), data))
    destination = destination.resolve()
    if destination.exists():
        raise FileExistsError("Archive already exists; use a new output path instead of overwriting.")
    destination.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(destination, "x", compression=zipfile.ZIP_DEFLATED) as archive:
        for name, data in entries:
            archive.writestr("image-generation-mcp/" + name, data)
    digest = hashlib.sha256(destination.read_bytes()).hexdigest()
    return {"archive": str(destination), "source_file_count": len(entries), "sha256": digest,
            "known_api_key_scan_passed": True,
            "private_files_included": False,
            "notice": "Known-key checking is not a complete secret scanner. Review before publishing."}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Export source only; no local key, images or database")
    parser.add_argument("--output", type=Path,
                        default=ROOT.parent / "image-generation-mcp-0.2.0-source.zip")
    arguments = parser.parse_args()
    try:
        print(json.dumps(build(arguments.output), ensure_ascii=False, indent=2))
    except (ValueError, FileExistsError) as error:
        raise SystemExit(str(error)) from None
