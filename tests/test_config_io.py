from __future__ import annotations

import json
from pathlib import Path

import pytest

from basalt_launcher import config_io
from basalt_launcher.types import ConfigError


def test_strip_comments_after_value_and_block() -> None:
    src = (
        '{\n'
        '  "a": 1, // trailing comment\n'
        '  /* multi\nline block */ "b": [2, 3] /* inline */\n'
        '}\n'
    )
    out = config_io.strip_json_comments(src)
    assert json.loads(out) == {"a": 1, "b": [2, 3]}
    assert out.count("\n") == src.count("\n")


def test_strip_comments_preserves_strings_urls_and_escapes() -> None:
    src = (
        '{"url": "http://127.0.0.1:8080/path", '
        '"escaped": "foo\\" // not comment", '
        '"backslash": "C:\\\\path\\\\", '
        '"block": "/* keep */"}'
    )
    out = config_io.strip_json_comments(src)
    assert json.loads(out) == {
        "url": "http://127.0.0.1:8080/path",
        "escaped": 'foo" // not comment',
        "backslash": "C:\\path\\",
        "block": "/* keep */",
    }


def test_strip_comments_line_numbers_preserved_and_crlf() -> None:
    src = '{\r\n/* one\r\ntwo\r\nthree */ "x": 5, // tail\r\n"y": 6\r\n}\r\n'
    out = config_io.strip_json_comments(src)
    assert out.count("\n") == src.count("\n")
    try:
        json.loads(out)
    except json.JSONDecodeError as exc:
        pytest.fail(f"expected valid JSON, got {exc}")
    bad = config_io.strip_json_comments('{\n/* a\nb */\n"x": 1,\nBAD\n}')
    with pytest.raises(json.JSONDecodeError) as err:
        json.loads(bad)
    assert err.value.lineno == 5


def test_strip_comments_unterminated_block_raises() -> None:
    with pytest.raises(ValueError, match="Unterminated block comment"):
        config_io.strip_json_comments('{"a": 1 /* never closed')


def test_load_jsonc_valid_and_bom(tmp_path: Path) -> None:
    p = tmp_path / "cfg.json"
    p.write_text('// header\n{"port": 1234, "url": "http://x" /* c */}\n', encoding="utf-8")
    assert config_io.load_jsonc(p) == {"port": 1234, "url": "http://x"}
    bom = tmp_path / "bom.json"
    bom.write_bytes(b'\xef\xbb\xbf{"a": true}')
    assert config_io.load_jsonc(bom) == {"a": True}


def test_load_jsonc_malformed_includes_line(tmp_path: Path) -> None:
    p = tmp_path / "bad.json"
    p.write_text('{\n  "a": 1,\n  "b": ,\n}\n', encoding="utf-8")
    with pytest.raises(ConfigError) as err:
        config_io.load_jsonc(p)
    assert "line 3" in str(err.value)
    assert str(p) in str(err.value)


def test_load_jsonc_non_dict_and_missing(tmp_path: Path) -> None:
    arr = tmp_path / "arr.json"
    arr.write_text("[1, 2, 3]", encoding="utf-8")
    with pytest.raises(ConfigError, match="expected a JSON object"):
        config_io.load_jsonc(arr)
    with pytest.raises(ConfigError):
        config_io.load_jsonc(tmp_path / "does-not-exist.json")


def test_prev_config_path() -> None:
    p = config_io.prev_config_path(Path("/tmp/basalt_config.json"))
    assert p.name == "basalt_config.prev.json"


def test_atomic_write_text_creates_parents_and_no_tmp_left(tmp_path: Path) -> None:
    target = tmp_path / "deep" / "nested" / "out.json"
    config_io.atomic_write_text(target, '{"ok": true}\n')
    assert json.loads(target.read_text(encoding="utf-8")) == {"ok": True}
    leftovers = [p for p in target.parent.iterdir() if p.suffix == ".tmp" or ".tmp" in p.name]
    assert leftovers == []


def test_save_with_backup_and_restore(tmp_path: Path) -> None:
    target = tmp_path / "basalt_config.json"
    bak = config_io.prev_config_path(target)

    returned = config_io.save_json_with_backup(target, {"v": 1})
    assert returned is None
    assert target.is_file()
    assert not bak.exists()
    assert json.loads(target.read_text(encoding="utf-8")) == {"v": 1}

    returned2 = config_io.save_json_with_backup(target, {"v": 2})
    assert returned2 == bak
    assert json.loads(bak.read_text(encoding="utf-8")) == {"v": 1}
    assert json.loads(target.read_text(encoding="utf-8")) == {"v": 2}

    res = config_io.restore_prev_config(target)
    assert res.ok, res.message
    assert res.data == str(target)
    assert json.loads(target.read_text(encoding="utf-8")) == {"v": 1}


def test_restore_prev_config_missing_or_corrupt(tmp_path: Path) -> None:
    target = tmp_path / "basalt_config.json"
    config_io.save_json_with_backup(target, {"v": 1}, backup=False)
    fail = config_io.restore_prev_config(target)
    assert not fail.ok

    bak = config_io.prev_config_path(target)
    bak.write_text("{ broken json", encoding="utf-8")
    fail2 = config_io.restore_prev_config(target)
    assert not fail2.ok
    assert json.loads(target.read_text(encoding="utf-8")) == {"v": 1}


def test_backup_file_missing_source(tmp_path: Path) -> None:
    assert config_io.backup_file(tmp_path / "missing.json") is None
