from __future__ import annotations

from basalt_launcher.console_logs import (
    apply_carriage_returns,
    clean_message,
    filter_native_console,
    format_progress_line,
    normalize_level,
    normalize_src,
    parse_load_progress,
    strip_ansi,
)
from basalt_launcher.testing import sample_logs


def test_normalize_level() -> None:
    assert normalize_level("ERR") == "error"
    assert normalize_level("err") == "error"
    assert normalize_level("Error") == "error"
    assert normalize_level("ERROR") == "error"
    assert normalize_level("WARN") == "warn"
    assert normalize_level("warning") == "warn"
    assert normalize_level("info") == "info"
    assert normalize_level("INFO") == "info"
    assert normalize_level("") == "info"
    assert normalize_level(None) == "info"


def test_normalize_src() -> None:
    assert normalize_src("eng") == "eng"
    assert normalize_src("ENG") == "eng"
    assert normalize_src(" Eng ") == "eng"
    assert normalize_src("srv") == "srv"
    assert normalize_src("server") == "srv"
    assert normalize_src("local") == "srv"
    assert normalize_src(None) == "srv"


def test_strip_ansi_variants() -> None:
    assert strip_ansi("\x1b[31mERROR\x1b[0m boom") == "ERROR boom"
    assert strip_ansi("\x1b[2K\rredraw") == "\rredraw"
    assert strip_ansi("\x1b]0;window title\x07body") == "body"
    assert strip_ansi("plain text") == "plain text"


def test_apply_carriage_returns_overwrite() -> None:
    assert apply_carriage_returns("loading 10%\rloading 55%\rloading 100%") == "loading 100%"
    assert apply_carriage_returns("abc\r") == "abc"
    assert apply_carriage_returns("123456\rab") == "ab3456"
    assert apply_carriage_returns("done 1%\nitem 5%\ritem 9%") == "done 1%\nitem 9%"
    assert apply_carriage_returns("no returns") == "no returns"


def test_clean_message_prefix_cr_and_urls() -> None:
    url_line = "[server] ready    http://127.0.0.1:8080/v1  openai+anthropic"
    assert clean_message(url_line) == "ready    http://127.0.0.1:8080/v1  openai+anthropic"
    assert clean_message("[server] [server] nested") == "[server] nested"
    assert clean_message("\x1b[32m[server] ok\x1b[0m   ") == "ok"
    assert clean_message("progress 10%\rprogress 99%   ") == "progress 99%"
    assert clean_message("  indented continuation  ") == "  indented continuation"
    snow = chr(0x2603)
    assert isinstance(clean_message(snow + " ok"), str)


def test_parse_load_progress_real_and_negative() -> None:
    real = "12-24 23:03:32 basalt load: weights 16041586352 22797491536"
    assert parse_load_progress(real) == (16041586352, 22797491536)
    assert parse_load_progress("[server] " + real) == (16041586352, 22797491536)
    assert parse_load_progress("basalt load: share ram 1073741824 2147483648") == (1073741824, 2147483648)
    assert parse_load_progress("basalt load: share cuda0 512 1024") == (512, 1024)
    assert parse_load_progress("basalt load: weights 0 0") is None
    assert parse_load_progress("basalt load: weights -10 1000") is None
    assert parse_load_progress("legend   pp=prompt read  tg=generation") is None
    assert parse_load_progress("ready http://127.0.0.1:8080/v1") is None
    assert parse_load_progress("") is None


def test_format_progress_line() -> None:
    gib = 1024 ** 3
    mib = 1024 ** 2
    assert format_progress_line(15 * gib, int(21.2 * gib)) == "Load progress: 15.0 / 21.2 GiB (71%)"
    assert format_progress_line(512 * mib, gib) == "Load progress: 512.0 MiB / 1.0 GiB (50%)"
    assert format_progress_line(30 * gib, 10 * gib) == "Load progress: 30.0 / 10.0 GiB (100%)"
    assert format_progress_line(0, 100) == "Load progress: 0.0 / 0.0 MiB (0%)"


def test_filter_native_console_modes_and_error_block() -> None:
    entries = [
        {"id": 1, "t": 100.0, "src": "srv", "lvl": "info", "msg": "[server] legend   pp=prompt read"},
        {"id": 2, "t": 100.1, "src": "eng", "lvl": "info", "msg": "12-24 basalt load: weights 100 200"},
        {"id": 3, "t": 100.2, "src": "eng", "lvl": "warn", "msg": "CUDA WARN low VRAM"},
        {"id": 4, "t": 100.3, "src": "eng", "lvl": "err", "msg": "ENGINE FATAL error"},
        {"id": 5, "t": 100.4, "src": "eng", "lvl": "info", "msg": "  File 'engine.py', line 42"},
        {"id": 6, "t": 100.5, "src": "eng", "lvl": "info", "msg": "normal engine info after block"},
        {"id": 7, "t": 100.6, "src": "srv", "lvl": "err", "msg": "server refused request"},
    ]
    native = filter_native_console(entries, include_engine_info=False)
    msgs = [x["msg"] for x in native]
    assert "legend   pp=prompt read" in msgs
    assert "CUDA WARN low VRAM" in msgs
    assert "ENGINE FATAL error" in msgs
    assert "  File 'engine.py', line 42" in msgs
    assert "server refused request" in msgs
    assert all("weights" not in m for m in msgs)
    assert "normal engine info after block" not in msgs
    for item in native:
        assert set(item.keys()) == {"id", "t", "src", "lvl", "msg"}
        assert item["src"] in ("srv", "eng")
        assert item["lvl"] in ("info", "warn", "error")

    verbose = filter_native_console(entries, include_engine_info=True)
    vmsgs = [x["msg"] for x in verbose]
    assert "12-24 basalt load: weights 100 200" in vmsgs
    assert "normal engine info after block" in vmsgs
    assert len(verbose) == len(entries)


def test_filter_native_console_dedup_and_prefix() -> None:
    sample = sample_logs()
    verbose = filter_native_console(sample, include_engine_info=True)
    vmsgs = [x["msg"] for x in verbose]
    assert sum(1 for m in vmsgs if "weights 16041586352" in m) == 1
    assert len(verbose) == len(sample) - 1
    assert verbose[0]["id"] == 1

    windowed = [
        {"id": 10, "t": 100.0, "src": "eng", "lvl": "info", "msg": "[server] same text"},
        {"id": 11, "t": 101.0, "src": "eng", "lvl": "info", "msg": "same text"},
        {"id": 11, "t": 150.0, "src": "eng", "lvl": "info", "msg": "different with reused id"},
        {"id": 12, "t": 110.0, "src": "eng", "lvl": "info", "msg": "same text"},
    ]
    deduped = filter_native_console(windowed, include_engine_info=True, dedupe_window_s=3.0)
    assert [x["id"] for x in deduped] == [10, 12]
    assert deduped[0]["msg"] == "same text"
