from __future__ import annotations

import json
import time
from pathlib import Path
from typing import Any

from textual.widgets import Checkbox, Input, Select, Static

from basalt_launcher import cli
from basalt_launcher.config_io import load_jsonc
from basalt_launcher.flags_catalog import FlagCatalog
from basalt_launcher.modals import TextPromptModal
from basalt_launcher.process import InstanceSupervisor
from basalt_launcher.profiles import (
    ProfileStore,
    build_family_profile,
    build_profile_launch_config,
    merge_profile_into_config,
    prune_profile_defaults,
    validate_profile,
    value_differs_from_default,
)
from basalt_launcher.screens.launch import LaunchView
from basalt_launcher.screens.models import ModelsView
from basalt_launcher.testing import FakeAppContext, HostApp
from basalt_launcher.types import EnvironmentProfile, FamilyInfo, ModelMeta, ModelRecipe

FAM_QWEN = "Qwen4-35B-A3B"
FAM_MUSE = "Muse-Glimmer-1.5-30B"


class FakeFamilyCatalog:
    def __init__(self, families_meta: dict[str, tuple[str, str]]) -> None:
        self._map = {self._norm(p): (fid, arch) for p, (fid, arch) in families_meta.items()}

    @staticmethod
    def _norm(p: Any) -> str:
        import os

        return os.path.normcase(os.path.abspath(str(p)))

    def inspect_model(self, path: Path | str) -> ModelMeta:
        fid, arch = self._map.get(self._norm(path), ("", ""))
        return ModelMeta(path=str(path), exists=True, family_id=fid, arch=arch, meta_name=fid)

    def families(self) -> list[FamilyInfo]:
        ids = list(dict.fromkeys(fid for fid, _ in self._map.values() if fid))
        return [
            FamilyInfo(
                id=fid,
                name=fid,
                category="moe" if "Qwen" in fid else "dense",
                arch="qwen4exp" if "Qwen" in fid else "museglimmer",
            )
            for fid in ids
        ]

    def get_family(self, family_id: str) -> FamilyInfo | None:
        for f in self.families():
            if f.id == family_id:
                return f
        return None

    def guide_path(self, family_id: str) -> Path | None:
        return None

    def default_recipe_overrides(self, family_id: str, arch: str = "") -> dict[str, Any]:
        return {}

    def scan_model_files(self, directories: Any, max_depth: int = 3, max_files: int = 500) -> list[Any]:
        return []


def _setup_fixture(tmp_path: Path) -> tuple[Path, Path, dict[str, Path], FakeFamilyCatalog, FlagCatalog]:
    import test_basalt_012 as t012

    root = t012._make_basalt_fixture_root(tmp_path)
    (root / "models").mkdir(exist_ok=True)
    q1 = root / "models" / "qwen-a.basalt"
    q2 = root / "models" / "qwen-b.basalt"
    ms = root / "models" / "muse-stq.basalt"
    for p in (q1, q2, ms):
        p.write_bytes(b"dummy")

    cfg = {
        "version": 2,
        "server": {"host": "127.0.0.1", "port": 8080},
        "models": [
            {"model": "models/qwen-a.basalt", "alias": "claude-haiku-5.5"},
            {"model": "models/qwen-b.basalt", "alias": "claude-haiku-5.5-abliterated"},
            {"model": "models/muse-stq.basalt", "alias": "claude-sonnet-5.5"},
        ],
    }
    cfg_path = root / "basalt_config.json"
    cfg_path.write_bytes((json.dumps(cfg, indent=2) + "\n").encode("ascii"))
    fcat = FakeFamilyCatalog(
        {
            str(q1): (FAM_QWEN, "qwen4exp"),
            str(q2): (FAM_QWEN, "qwen4exp"),
            str(ms): (FAM_MUSE, "museglimmer"),
        }
    )
    fc = FlagCatalog(root)
    return root, cfg_path, {"q1": q1, "q2": q2, "ms": ms}, fcat, fc


def test_merge_is_surgical_per_family_and_idempotent(tmp_path: Path) -> None:
    root, cfg_path, paths_map, fcat, fc = _setup_fixture(tmp_path)
    base = load_jsonc(cfg_path)
    snapshot_bytes = cfg_path.read_bytes()

    muse_prof = EnvironmentProfile(
        id="muse-speed",
        name="Muse Speed",
        basalt_root=str(root),
        port=19999,
        server={"port": 19999},
        engine={"kv": "int8", "spec": 16, "vram-reserve-mib": 300, "kv-disk": "D:/should-not-land-on-muse"},
        models=[
            ModelRecipe(model="", overrides={"max-context": 131072}),
        ],
        family_id=FAM_MUSE,
        only_changed=True,
    )
    assert validate_profile(muse_prof, fc) == []

    merged1 = merge_profile_into_config(muse_prof, base, config_dir=cfg_path.parent, flags=fc, catalog=fcat)
    assert merged1["models"][0] == base["models"][0]
    assert merged1["models"][1] == base["models"][1]
    m_entry = merged1["models"][2]
    assert m_entry["model"] == base["models"][2]["model"] and m_entry["alias"] == "claude-sonnet-5.5"
    assert m_entry["kv"] == "int8" and m_entry["max-context"] == 131072 and m_entry["spec"] == 16
    assert "kv-disk" not in m_entry  # arch-filtered: kv-disk is qwen4exp-only in flags
    assert "engine" not in merged1  # minimal top-level shape preserved
    assert merged1["server"]["port"] == 8080  # port never replaced by family preset

    # Repeated merges from base config are identical (idempotent).
    merged2 = merge_profile_into_config(muse_prof, base, config_dir=cfg_path.parent, flags=fc, catalog=fcat)
    assert merged2 == merged1
    assert cfg_path.read_bytes() == snapshot_bytes and base["models"][2] == {"model": "models/muse-stq.basalt", "alias": "claude-sonnet-5.5"}

    # Applying a Qwen family preset afterwards keeps Muse preset intact.
    qwen_prof = EnvironmentProfile(
        id="qwen-ctx",
        name="Qwen Context",
        engine={"max-context": 65536},
        family_id=FAM_QWEN,
        only_changed=True,
    )
    both = merge_profile_into_config(qwen_prof, merged1, config_dir=cfg_path.parent, flags=fc, catalog=fcat)
    assert both["models"][0]["max-context"] == 65536 and both["models"][1]["max-context"] == 65536
    assert both["models"][2]["max-context"] == 131072 and both["models"][2]["kv"] == "int8"

    # Specific path recipe overrides beat generic template overrides for matching entries only.
    specific = EnvironmentProfile(
        id="qwen-mixed",
        name="Qwen Mixed",
        engine={"kv": "int8"},
        models=[
            ModelRecipe(model="", overrides={"max-context": 32768, "spec": 4}),
            ModelRecipe(model=str(paths_map["q1"]), alias="claude-haiku-5.5", overrides={"spec": 8}),
        ],
        family_id=FAM_QWEN,
    )
    sp_m = merge_profile_into_config(specific, base, config_dir=cfg_path.parent, flags=fc, catalog=fcat)
    assert sp_m["models"][0]["spec"] == 8 and sp_m["models"][0]["max-context"] == 32768
    assert sp_m["models"][1]["spec"] == 4


def test_only_changed_defaults_and_pruning(tmp_path: Path) -> None:
    _root, cfg_path, _pm, fcat, fc = _setup_fixture(tmp_path)
    assert value_differs_from_default(fc, "answer-room", "auto") is False
    assert value_differs_from_default(fc, "answer-room", 4096) is True

    prof = build_family_profile("Muse Preset", FAM_MUSE, cfg_path, catalog=fcat)
    assert prof.family_id == FAM_MUSE and prof.only_changed is True
    assert len(prof.models) == 1 and prof.models[0].alias == "claude-sonnet-5.5"
    clone = EnvironmentProfile.from_dict(prof.to_dict())
    assert clone.family_id == FAM_MUSE and clone.only_changed is True

    legacy = EnvironmentProfile(id="g", name="G")
    assert "family_id" not in legacy.to_dict() and "only_changed" not in legacy.to_dict()
    assert EnvironmentProfile.from_dict(legacy.to_dict()) == legacy

    prof.engine = {"answer-room": "auto", "kv": "int8"}
    prof.models[0].overrides = {"answer-room": "auto", "max-context": 65536}
    prune_profile_defaults(prof, fc)
    assert prof.engine == {"kv": "int8"}
    assert prof.models[0].overrides == {"max-context": 65536}


def test_profile_launch_config_and_instance_config_merge_all_models(tmp_path: Path) -> None:
    root, cfg_path, _pm, fcat, _fc = _setup_fixture(tmp_path)
    before = cfg_path.read_bytes()
    (root / "bin").mkdir(exist_ok=True)
    (root / "bin" / "basalt.exe").write_bytes(b"dummy-exe")

    fam = build_family_profile("Muse 128K", FAM_MUSE, cfg_path, catalog=fcat)
    fam.engine = {"kv": "int8"}
    for rec in fam.models:
        rec.overrides["max-context"] = 131072

    launch_cfg = build_profile_launch_config(fam, root, catalog=fcat)
    assert len(launch_cfg["models"]) == 3
    assert Path(launch_cfg["models"][0]["model"]).is_absolute()
    assert "kv" not in launch_cfg["models"][0]  # Qwen untouched in launch merge
    assert launch_cfg["models"][2]["kv"] == "int8" and launch_cfg["models"][2]["max-context"] == 131072

    sup = InstanceSupervisor(root=root, data_dir=tmp_path / "sup_data")
    inst = sup.create_instance("MuseInst", profile=fam, port=18080)
    inst_disk = load_jsonc(Path(inst.info.config_path))
    assert len(inst_disk["models"]) == 3
    assert inst_disk["server"]["port"] == 18080
    assert inst_disk["models"][2]["kv"] == "int8" and "kv" not in inst_disk["models"][0]
    assert cfg_path.read_bytes() == before
    sup.close()


def test_launch_view_family_filter_changed_only_and_apply(tmp_path: Path) -> None:
    import asyncio

    import test_basalt_012 as t012
    from textual.widgets import Button, OptionList

    root, cfg_path, _pm, fcat, fc = _setup_fixture(tmp_path)
    ctx = FakeAppContext(root=root)
    ctx._flags[str(root)] = fc
    ctx._families[str(root)] = fcat
    store = ProfileStore(directory=tmp_path / "profiles")
    store.directory.mkdir(parents=True, exist_ok=True)
    ctx.profile_store = store

    muse = EnvironmentProfile(
        id="muse-128k",
        name="Muse 128K",
        family_id=FAM_MUSE,
        only_changed=True,
        engine={"kv": "int8", "answer-room": "auto"},
        models=[],
    )
    qwen = EnvironmentProfile(
        id="qwen-defaults",
        name="Qwen Defaults",
        family_id=FAM_QWEN,
        only_changed=False,
        engine={"kv": "fp16"},
        models=[ModelRecipe(model=str(root / "models" / "qwen-a.basalt"), alias="a", family_id=FAM_QWEN)],
    )
    store.save(muse)
    store.save(qwen)

    async def run() -> None:
        view = LaunchView()
        async with HostApp(view, context=ctx).run_test(size=(150, 40)) as pilot:
            assert await t012.settle(pilot, lambda: len(view._profiles) == 2 and view._working_profile is not None)
            await pilot.pause(0.15)
            opt_list = view.query_one("#profile-list", OptionList)
            assert opt_list.option_count == 2

            # Family filter narrows the visible list cleanly.
            view.filter_family(FAM_MUSE)
            await pilot.pause(0.1)
            assert opt_list.option_count == 1
            assert view._active_profile_id == "muse-128k"
            assert view.query_one("#only-changed-check", Checkbox).value is True

            # Changed-only shows kv (changed) but hides answer-room (= default) and unset keys.
            view.set_layer("engine")
            view._rebuild_params_table()
            assert "kv" in view._param_row_keys
            assert "answer-room" not in view._param_row_keys
            assert "max-context" not in view._param_row_keys

            # Save prunes default-equal answer-room and persists only_changed + family_id.
            view.save_profile()
            assert await t012.settle(pilot, lambda: (store.get("muse-128k") or EnvironmentProfile(id="x", name="x")).engine == {"kv": "int8"})
            saved_raw = json.loads((store.directory / "muse-128k.json").read_text(encoding="utf-8"))
            assert saved_raw["only_changed"] is True and saved_raw["family_id"] == FAM_MUSE
            assert saved_raw["engine"] == {"kv": "int8"}

            # Apply merges onto root basalt_config.json, preserving Qwen entries and port.
            view.apply_to_config(confirmed=True)
            assert await t012.settle(
                pilot,
                lambda: load_jsonc(cfg_path)["models"][2].get("kv") == "int8",
            )
            disk = load_jsonc(cfg_path)
            preview_txt = str(view.query_one("#config-preview", Static).content)
            assert "qwen-a.basalt" in preview_txt and "muse-stq.basalt" in preview_txt
            assert len(disk["models"]) == 3
            assert "kv" not in disk["models"][0] and "kv" not in disk["models"][1]
            assert disk["models"][2]["kv"] == "int8"
            assert disk["server"]["port"] == 8080 and "engine" not in disk
            assert (root / "basalt_config.prev.json").is_file()

            # Toggle Changed only off via real checkbox click shows unset parameter rows again.
            await pilot.click("#only-changed-check")
            assert await t012.settle(pilot, lambda: view._working_profile is not None and view._working_profile.only_changed is False)
            view._rebuild_params_table()
            assert len(view._param_row_keys) > 5

            # New button opens TextPromptModal and creates a family preset with only_changed=True.
            view.filter_family(FAM_QWEN)
            view.query_one("#btn-prof-new", Button).press()
            assert await t012.settle(pilot, lambda: isinstance(pilot.app.screen, TextPromptModal))
            modal = pilot.app.screen
            assert isinstance(modal, TextPromptModal)
            modal.query_one("#prompt-input", Input).value = "Qwen Custom"
            modal.query_one("#confirm", Button).press()
            assert await t012.settle(pilot, lambda: view._working_profile is not None and view._working_profile.name == "Qwen Custom")
            assert view._working_profile.family_id == FAM_QWEN
            assert view._working_profile.only_changed is True

        # Compact geometry check (120, 30) with family bar and family filter present.
        async with HostApp(LaunchView(), context=ctx).run_test(size=(120, 30)) as pilot2:
            v2 = pilot2.app.query_one(LaunchView)
            assert await t012.settle(pilot2, lambda: v2._working_profile is not None)
            for sel in ("#profile-family-select", "#only-changed-check", "#btn-family-models", "#params-table"):
                r = v2.query_one(sel).region
                assert 0 <= r.y and r.y + r.height <= pilot2.app.size.height, (sel, r)
            f1 = v2.query_one("#profile-family-select").region
            f2 = v2.query_one("#only-changed-check").region
            f3 = v2.query_one("#btn-family-models").region
            assert f1.x + f1.width <= f2.x and f2.x + f2.width <= f3.x
            assert v2.query_one("#params-table").region.height >= 8
            assert v2.query_one("#profile-list", OptionList).region.height >= 1 or not v2.query_one("#profiles-pane").display

    asyncio.run(run())


def test_full_app_bidirectional_models_profiles_linkage(tmp_path: Path, monkeypatch: Any) -> None:
    import asyncio
    from test_app_integration import make_app

    root, cfg_path, _pm, fcat, fc = _setup_fixture(tmp_path)
    # Point make_app's Basalt root config to our multi-family fixture config via app root.
    async def run() -> None:
        app = make_app(tmp_path / "fullapp", monkeypatch)
        root_dir = app.root
        target_cfg = root_dir / "basalt_config.json"
        target_cfg.write_bytes(cfg_path.read_bytes())
        # Place models under root_dir paths by rewriting config paths to fixture models.
        raw = json.loads(target_cfg.read_text(encoding="utf-8"))
        fixture_root = root
        for e in raw["models"]:
            e["model"] = str(fixture_root / e["model"])
        target_cfg.write_bytes(json.dumps(raw, indent=2).encode("ascii"))
        # Map fake catalog to resolved model paths in target config.
        mapping: dict[str, tuple[str, str]] = {}
        for e in raw["models"]:
            m = str(e["model"])
            fid = FAM_QWEN if "qwen" in m else FAM_MUSE
            mapping[m] = (fid, "qwen4exp" if fid == FAM_QWEN else "museglimmer")
        cat = FakeFamilyCatalog(mapping)
        monkeypatch.setattr(app, "family_catalog_for", lambda *a, **k: cat)
        app.flag_catalog_for = lambda *a, **k: fc  # type: ignore[method-assign]

        default_inst = app.supervisor.get_instance("default")
        default_inst.info.config_path = str(target_cfg)
        default_inst.info.root = str(root_dir)
        default_inst.info.status = "stopped"

        store = ProfileStore(directory=tmp_path / "fullapp-profiles")
        store.save(
            EnvironmentProfile(
                id="muse-tuned",
                name="Muse Tuned",
                family_id=FAM_MUSE,
                only_changed=True,
                engine={"kv": "int8"},
            )
        )
        app.profile_store = store

        async with app.run_test(size=(150, 40)) as pilot:
            await pilot.pause(0.3)
            # 1. Models -> Profiles via real app method and shortcut on ModelsView.
            app.switch_tab("models")
            await pilot.pause(0.2)
            mv = app.query_one("#view-models", ModelsView)
            assert await t012_settle(pilot, lambda: len(mv._items) >= 3)
            muse_item = next(x for x in mv._items if x.get("family_id") == FAM_MUSE)
            mv.select_model(muse_item["alias"])
            await pilot.pause(0.1)
            mv._update_details()
            ov_text = str(app.query_one("#model-overview").content)
            assert "Family presets" in ov_text and "Muse Tuned" in ov_text

            assert mv.handle_shortcut("p")
            assert await t012_settle(pilot, lambda: app.active_view_id == "view-launch")
            lv = app.query_one("#view-launch", LaunchView)
            assert await t012_settle(pilot, lambda: lv._profile_family_filter == FAM_MUSE and lv._working_profile is not None)
            assert lv._working_profile.family_id == FAM_MUSE
            assert lv._active_profile_id == "muse-tuned"
            assert lv._layer == "engine"
            assert all(p.family_id == FAM_MUSE for p in lv._visible_profiles())

            # 2. Open Qwen family with NO existing profile -> auto-creates a family preset.
            lv.open_for_family(FAM_QWEN)
            assert await t012_settle(
                pilot,
                lambda: lv._working_profile is not None and (lv._working_profile.family_id or "") == FAM_QWEN and lv._profile_family_filter == FAM_QWEN,
            )
            assert lv._working_profile.only_changed is True

            # 3. Profiles -> Models via button jumps back to Models focused on Qwen family.
            lv.jump_to_family_models()
            assert await t012_settle(pilot, lambda: app.active_view_id == "view-models")
            assert await t012_settle(pilot, lambda: mv.query_one("#model-filter", Input).value == FAM_QWEN)
            assert mv._group_mode == "family"

    asyncio.run(run())


def t012_settle(pilot: Any, pred: Any, timeout: float = 4.0) -> Any:
    import test_basalt_012 as t012

    return t012.settle(pilot, pred, timeout=timeout)


def test_cli_family_create_and_merge_apply(tmp_path: Path, monkeypatch: Any) -> None:
    import basalt_launcher.model_family as mf_mod

    root, cfg_path, _pm, fcat, _fc = _setup_fixture(tmp_path)
    monkeypatch.setattr(mf_mod, "ModelFamilyCatalog", lambda *a, **k: fcat)
    monkeypatch.setenv("BASALT_LAUNCHER_DATA_DIR", str(tmp_path / "cli_data"))
    rc = cli.main(["profile", "create", "MuseFam", "--from-config", str(cfg_path), "--family", FAM_MUSE, "--root", str(root), "--json"])
    assert rc == 0

    profs = ProfileStore().list(seed=False)
    assert len(profs) == 1 and profs[0].family_id == FAM_MUSE
    prof = profs[0]
    prof.engine = {"kv": "int8", "max-context": 131072}
    ProfileStore().save(prof)

    target = root / "apply_target.json"
    target.write_bytes(cfg_path.read_bytes())
    rc2 = cli.main(["profile", "apply", prof.id, "--config", str(target), "--root", str(root), "--json"])
    assert rc2 == 0
    out = load_jsonc(target)
    assert len(out["models"]) == 3
    assert out["models"][2]["kv"] == "int8"
    assert "kv" not in out["models"][0] and "kv" not in out["models"][1]
