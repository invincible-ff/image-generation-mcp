from __future__ import annotations

import importlib.util
import json
import zipfile
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location('build_share', ROOT / 'scripts/build_share.py')
exporter = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(exporter)


def fake_project(tmp_path):
    root = tmp_path / 'project'
    root.mkdir()
    for name in exporter.ROOT_FILES:
        (root / name).write_text('safe example', encoding='utf-8')
    for directory in ('src', 'tests', 'scripts', 'profiles'):
        (root / directory).mkdir()
    (root / '.env').write_text('IMAGE_API_KEY=private-key-for-export-test\n', encoding='utf-8')
    (root / 'config.json').write_text('{"private":"local"}', encoding='utf-8')
    (root / 'output').mkdir()
    (root / 'output/tasks.sqlite3').write_bytes(b'private task data')
    (root / 'output/image.png').write_bytes(b'private image')
    (root / '.venv').mkdir()
    (root / '.venv/local.txt').write_text('private runtime', encoding='utf-8')
    return root


def test_share_archive_only_contains_whitelisted_source(tmp_path, monkeypatch):
    monkeypatch.delenv('IMAGE_API_KEY', raising=False)
    monkeypatch.delenv('JDCLOUD_API_KEY', raising=False)
    root = fake_project(tmp_path)
    target = tmp_path / 'source.zip'
    result = exporter.build(target, root)
    assert result['known_api_key_scan_passed']
    assert not result['private_files_included']
    with zipfile.ZipFile(target) as archive:
        names = archive.namelist()
        assert 'image-generation-mcp/.env.example' in names
        assert 'image-generation-mcp/.env' not in names
        assert 'image-generation-mcp/config.json' not in names
        assert not any('/output/' in name or '/.venv/' in name for name in names)
        assert not any(b'private-key-for-export-test' in archive.read(name) for name in names)


def test_share_archive_blocks_known_key_in_source(tmp_path, monkeypatch):
    monkeypatch.delenv('IMAGE_API_KEY', raising=False)
    root = fake_project(tmp_path)
    (root / 'README.md').write_text('oops private-key-for-export-test', encoding='utf-8')
    target = tmp_path / 'unsafe.zip'
    with pytest.raises(ValueError, match='known API key'):
        exporter.build(target, root)
    assert not target.exists()


def test_share_archive_refuses_overwrite(tmp_path):
    root = fake_project(tmp_path)
    target = tmp_path / 'existing.zip'
    target.write_bytes(b'original archive')
    with pytest.raises(FileExistsError):
        exporter.build(target, root)
    assert target.read_bytes() == b'original archive'


def test_share_archive_missing_required_manual_fails_closed(tmp_path):
    root = fake_project(tmp_path)
    (root / 'USER_MANUAL.md').unlink()
    with pytest.raises(ValueError, match='Missing'):
        exporter.build(tmp_path / 'incomplete.zip', root)


def test_client_examples_use_generic_service_and_module():
    import tomllib
    json_config = json.loads((ROOT / 'mcp.client.example.json').read_text(encoding='utf-8'))
    assert set(json_config['mcpServers']) == {'image_generation'}
    args = json_config['mcpServers']['image_generation']['args']
    assert args[:2] == ['-m', 'image_generation_mcp']
    config = tomllib.loads((ROOT / 'mcp.codex.example.toml').read_text(encoding='utf-8'))
    assert set(config['mcp_servers']) == {'image_generation'}
