from __future__ import annotations

import json
import struct
from pathlib import Path

import pytest

from basalt_launcher.model_family import ModelFamilyCatalog, read_model_meta
from basalt_launcher.types import ModelMeta

HEADER = struct.Struct("<8sIIQBB6s32s")
ENTRY = struct.Struct("<64sQQ32sB15s")
HEADER_BYTES = 65536
MAGIC = b"BASALTMF"


def _write_fake_basalt(
    path: Path,
    meta: dict | bytes,
    *,
    version: int = 2,
    file_part: int = 0,
    magic: bytes = MAGIC,
    meta_part: int = 0,
    pack_id: bytes = b"\x11" * 32,
) -> Path:
    payload = meta if isinstance(meta, bytes) else json.dumps(meta).encode("utf-8")
    off = HEADER_BYTES
    header = HEADER.pack(magic, version, 1, off + len(payload), file_part, 0, b"\0" * 6, pack_id)
    entry = ENTRY.pack(b"meta", off, len(payload), b"\0" * 32, meta_part, b"\0" * 15)
    blob = header + entry
    blob += b"\0" * (HEADER_BYTES - len(blob))
    blob += payload
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(blob)
    return path


def _sample_meta(arch: str = "qwen4exp", layers: int = 40, experts: int = 256) -> dict:
    kv = {
        "general.architecture": arch,
        f"{arch}.block_count": layers,
        f"{arch}.context_length": 262144,
    }
    if experts:
        kv[f"{arch}.expert_count"] = experts
    return {"name": f"{arch} sample", "gguf_kv": kv}


def test_read_model_meta_synthetic_versions(tmp_path: Path) -> None:
    for version in (2, 3):
        p = _write_fake_basalt(tmp_path / f"m{version}.basalt", _sample_meta(), version=version)
        meta = read_model_meta(p)
        assert meta.exists is True
        assert meta.error == ""
        assert meta.path == str(p.resolve())
        assert meta.size_bytes == p.stat().st_size
        assert meta.arch == "qwen4exp"
        assert meta.layers == 40
        assert meta.experts == 256
        assert meta.context_length == 262144
        assert meta.meta_name == "qwen4exp sample"
        assert meta.pack_id == (b"\x11" * 32).hex()
        assert meta.family_id == ""


def test_read_model_meta_fallback_arch_and_dense_experts(tmp_path: Path) -> None:
    raw = {"arch": "museglimmer", "name": "Muse fallback", "gguf_kv": {"museglimmer.block_count": 52}}
    p = _write_fake_basalt(tmp_path / "dense.basalt", raw)
    meta = read_model_meta(p)
    assert meta.exists and meta.error == ""
    assert meta.arch == "museglimmer"
    assert meta.layers == 52
    assert meta.experts is None
    assert meta.context_length is None
    assert meta.meta_name == "Muse fallback"


def test_read_model_meta_invalid_and_missing_never_raise(tmp_path: Path) -> None:
    missing = read_model_meta(tmp_path / "nope.basalt")
    assert missing.exists is False
    assert Path(missing.path).is_absolute()

    bad_magic = read_model_meta(_write_fake_basalt(tmp_path / "magic.basalt", _sample_meta(), magic=b"NOTMAGIC"))
    assert bad_magic.exists is True and bad_magic.error

    bad_ver = read_model_meta(_write_fake_basalt(tmp_path / "ver.basalt", _sample_meta(), version=1))
    assert bad_ver.exists is True and "version" in bad_ver.error.lower()

    part2 = read_model_meta(_write_fake_basalt(tmp_path / "part2.basalt", _sample_meta(), version=3, file_part=1))
    assert part2.exists is True
    assert "part" in part2.error and "not part 1" in part2.error

    bad_json = read_model_meta(_write_fake_basalt(tmp_path / "badjson.basalt", b"{not valid json"))
    assert bad_json.exists is True and "JSON" in bad_json.error

    other_part_meta = read_model_meta(_write_fake_basalt(tmp_path / "pt1.basalt", _sample_meta(), version=3, meta_part=1))
    assert other_part_meta.exists is True and other_part_meta.error


def test_read_model_meta_real_files(qwen_model_file: Path, muse_model_file: Path) -> None:
    if not qwen_model_file.is_file():
        pytest.skip("real Qwen4 model file not present")
    q = read_model_meta(qwen_model_file)
    assert q.exists and q.error == ""
    assert q.arch == "qwen4exp" and q.layers == 40 and q.experts == 256

    if muse_model_file.is_file():
        m = read_model_meta(muse_model_file)
        assert m.exists and m.error == ""
        assert m.arch == "museglimmer"


def test_catalog_loading_and_matching(basalt_root: Path, tmp_path: Path) -> None:
    if not (basalt_root / "docs" / "models" / "models.json").is_file():
        pytest.skip("basalt_root model catalog missing")
    cat = ModelFamilyCatalog(basalt_root, cache_path=tmp_path / "cache.json")
    fams = cat.families()
    assert len(fams) in (14, 15)
    assert all(f.arch for f in fams)
    cats = cat.families_by_category()
    assert len(cats["moe"]) + len(cats["dense"]) == len(fams)

    hy41 = cat.get_family("Hy4.1-flash")
    if hy41 is not None:
        assert hy41.arch == "hy4flash"
        assert cat.guide_path("Hy4.1-flash") is not None
        assert cat.match_family(ModelMeta(path="Hy4.1-flash-NVFP4.basalt", arch="hy4flash"), filename="Hy4.1-flash-NVFP4.basalt") == "Hy4.1-flash"
        assert cat.match_family(ModelMeta(path="Hy4-flash-NVFP4.basalt", arch="hy4flash"), filename="Hy4-flash-NVFP4.basalt") == "Hy4-flash"
    assert cats["moe"] and cats["dense"]

    q4 = cat.get_family("Qwen4-35B-A3B")
    muse = cat.get_family("Muse-Glimmer-1.5-30B")
    flash = cat.get_family("Qwen3.8-Flash-Next")
    assert q4 is not None and q4.arch == "qwen4exp"
    assert muse is not None and muse.arch == "museglimmer"
    assert flash is not None and flash.arch == "qwen4exp"
    assert cat.get_family("does-not-exist") is None

    m40 = ModelMeta(path="x.basalt", exists=True, arch="qwen4exp", layers=40, experts=256)
    m48 = ModelMeta(path="x.basalt", exists=True, arch="qwen4exp", layers=48, experts=512)
    assert cat.match_family(m40) == "Qwen4-35B-A3B"
    assert cat.match_family(m48) == "Qwen3.8-Flash-Next"
    assert cat.match_family(ModelMeta(path="x", arch="qwen4exp", layers=40, experts=256), filename="Qwen4-35B-A3B-NVFP4.basalt") == "Qwen4-35B-A3B"
    assert cat.match_family(ModelMeta(path="x", arch="unknownarch", layers=10)) == "unknownarch"
    assert cat.match_family(ModelMeta(path="x", arch="")) == ""

    assert cat.default_recipe_overrides("Qwen4-35B-A3B") == {"kv": "int8", "max-context": 262144}
    assert cat.default_recipe_overrides("does-not-exist") == {}
    g = cat.guide_path("Qwen4-35B-A3B")
    assert g is not None and g.is_file()
    assert cat.guide_path("does-not-exist") is None

    profs = cat.expert_profiles("qwen4exp", 40, 256)
    assert profs and profs[0].name == "qwen4exp-40x256.prof"
    all_profs = cat.expert_profiles("qwen4exp")
    assert len(all_profs) >= 2
    assert all_profs[0].name == "qwen4exp-40x256.prof"
    rest_names = [p.name for p in all_profs[1:]]
    assert rest_names == sorted(rest_names, key=str.lower)


def test_inspect_model_caching_and_invalidation(
    basalt_root: Path,
    qwen_model_file: Path,
    muse_model_file: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    if not (basalt_root / "docs" / "models" / "models.json").is_file() or not qwen_model_file.is_file():
        pytest.skip("real catalog or Qwen model file missing")
    cache_file = tmp_path / "cache" / "meta.json"
    cat = ModelFamilyCatalog(basalt_root, cache_path=cache_file)
    q = cat.inspect_model(qwen_model_file)
    assert q.family_id == "Qwen4-35B-A3B" and q.arch == "qwen4exp" and q.layers == 40
    assert cache_file.is_file()

    if muse_model_file.is_file():
        m = cat.inspect_model(muse_model_file)
        assert m.family_id == "Muse-Glimmer-1.5-30B" and m.arch == "museglimmer"

    def boom(path):  # type: ignore[no-untyped-def]
        raise AssertionError("read_model_meta should not run on cache hit")

    monkeypatch.setattr("basalt_launcher.model_family.read_model_meta", boom)
    cat2 = ModelFamilyCatalog(basalt_root, cache_path=cache_file)
    q_cached = cat2.inspect_model(qwen_model_file)
    assert q_cached == q

    monkeypatch.undo()
    cache_file.write_text("{broken json", encoding="utf-8")
    cat3 = ModelFamilyCatalog(basalt_root, cache_path=cache_file)
    assert cat3.inspect_model(qwen_model_file).family_id == "Qwen4-35B-A3B"


def test_inspect_model_invalidates_on_size_change(basalt_root: Path, tmp_path: Path) -> None:
    if not (basalt_root / "docs" / "models" / "models.json").is_file():
        pytest.skip("basalt_root model catalog missing")
    p = _write_fake_basalt(tmp_path / "local.basalt", _sample_meta("qwen4exp", 40, 256))
    cat = ModelFamilyCatalog(basalt_root, cache_path=tmp_path / "c.json")
    first = cat.inspect_model(p)
    assert first.family_id == "Qwen4-35B-A3B"

    _write_fake_basalt(p, _sample_meta("museglimmer", 52, 0))
    second = ModelFamilyCatalog(basalt_root, cache_path=tmp_path / "c.json").inspect_model(p)
    assert second.arch == "museglimmer" and second.family_id == "Muse-Glimmer-1.5-30B"


def test_scan_model_files_depth_parts_hidden_and_cap(basalt_root: Path, tmp_path: Path) -> None:
    if not (basalt_root / "docs" / "models" / "models.json").is_file():
        pytest.skip("basalt_root model catalog missing")
    root = tmp_path / "models"
    meta = _sample_meta("qwen4exp", 40, 256)
    _write_fake_basalt(root / "top.basalt", meta)
    _write_fake_basalt(root / "sub" / "one.basalt", meta)
    _write_fake_basalt(root / "sub" / "deep" / "two.basalt", meta)
    _write_fake_basalt(root / "sub" / "deep" / "deeper" / "three.basalt", meta)
    _write_fake_basalt(root / "Pack-01.basalt", meta)
    _write_fake_basalt(root / "Pack-02.basalt", meta)
    _write_fake_basalt(root / ".git" / "hidden.basalt", meta)
    _write_fake_basalt(root / "$RECYCLE.BIN" / "rec.basalt", meta)
    _write_fake_basalt(root / "node_modules" / "nm.basalt", meta)
    (root / "notes.txt").write_text("ignore", encoding="ascii")

    cat = ModelFamilyCatalog(basalt_root)
    depth0 = cat.scan_model_files([root], max_depth=0)
    names0 = {Path(m.path).name for m in depth0}
    assert names0 == {"top.basalt", "Pack-01.basalt"}

    d1 = cat.scan_model_files([root, root], max_depth=1, max_files=100)
    names1 = [Path(m.path).name for m in d1]
    assert set(names1) == {"top.basalt", "Pack-01.basalt", "one.basalt"}
    assert len(names1) == len(set(names1))
    assert [(m.family_id, m.path.lower()) for m in d1] == sorted((m.family_id, m.path.lower()) for m in d1)

    sub_d1 = cat.scan_model_files([root / "sub"], max_depth=1)
    assert {Path(m.path).name for m in sub_d1} == {"one.basalt", "two.basalt"}

    capped = cat.scan_model_files([root], max_depth=5, max_files=2)
    assert len(capped) == 2
