"""Environment profiles, layered v2 config assembly, and launch command building.

Implemented by Agent A2. IMPORTANT Basalt rules (serve/config.py:300-365):
- lazy and mock-engine have action="switch" -> store_true on CLI, NO --no-lazy flag.
  Therefore profile.lazy / profile.mock_engine are written into config["server"]
  ("lazy" and "mock-engine") when set, never emitted as --no-lazy.
- api-key must NEVER appear in a config file (pass --api-key on CLI only).
- config key mapping: config["server"]["port"] is always profile.port.
"""

from __future__ import annotations

import copy
import json
import os
import re
import sys
from pathlib import Path
from typing import TYPE_CHECKING, Any

from basalt_launcher import config_io, paths
from basalt_launcher.flags_catalog import normalize_adapter_paths, validate_adapter_spec
from basalt_launcher.types import EnvironmentProfile, ModelRecipe

if TYPE_CHECKING:
    from basalt_launcher.flags_catalog import FlagCatalog

_MODEL_OPTIONS = frozenset({
    "max-running",
    "kv-pool",
    "vision",
    "vision-exe",
    "vision-cache-mib",
    "media-cache",
    "gpu",
    "gpu-mode",
    "gpu-share",
    "fit-max-tokens",
    "grammar",
    "idle-unload",
    "idle-sleep",
    "temperature",
    "top-p",
    "top-k",
    "min-p",
    "presence-penalty",
    "frequency-penalty",
    "repetition-penalty",
    "penalty-last-n",
    "seed",
    "min-free-vram-mib",
    "reasoning-effort",
    "reasoning-budget-tokens",
    "reasoning-wrap-up",
    "thinking-loop-tokens",
    "thinking-max-codeblocks",
    "video-max-tokens",
    "answer-room",
    "terse",
})

MODEL_OPTIONS = _MODEL_OPTIONS

ADAPTER_ENTRY_OPTIONS = frozenset({
    "temperature",
    "top-p",
    "top-k",
    "min-p",
    "presence-penalty",
    "frequency-penalty",
    "repetition-penalty",
    "penalty-last-n",
    "seed",
    "reasoning-effort",
    "reasoning-budget-tokens",
    "reasoning-wrap-up",
    "thinking-loop-tokens",
    "thinking-max-codeblocks",
    "answer-room",
    "fit-max-tokens",
})

_API_KEY_KEYS = frozenset({"api-key", "api_key", "api-key-file"})
_MODEL_RESERVED = frozenset({"model", "base", "alias", "api-key", "api_key", "api-key-file"})
_GPU_MODES = frozenset({"peer", "split", "tensor", "pool"})


def slugify(text: str) -> str:
    """Lowercase ASCII slug: non-alphanumeric runs -> single '-', stripped of '-' at ends."""
    slug = re.sub(r"[^a-z0-9]+", "-", (text or "").lower()).strip("-")
    return slug or "profile"


def _abs_model_path(model: str, base: Path) -> str:
    p = Path(os.path.expanduser(model))
    if not p.is_absolute():
        p = base / p
    return os.path.normpath(os.path.abspath(str(p)))


def build_config(profile: EnvironmentProfile, base_dir: Path | str | None = None) -> dict[str, Any]:
    """Assemble a v2 config dict {"version": 2, "server": {...}, "engine": {...}, "models": [...]}.

    - Pure dict output; never mutates profile.
    - server: profile.server entries filtered to pure server keys (exclude model/base/adapter/
      alias, api-key-like keys, and MODEL_OPTIONS keys). Any MODEL_OPTIONS misplaced in
      profile.server are moved into engine. Always set server["port"] = int(profile.port).
      If profile.lazy is not None set server["lazy"] = profile.lazy; if profile.mock_engine
      set server["mock-engine"] = True.
    - engine: profile.engine (exclude model/base/adapter/alias and api-key-like keys), plus
      any MODEL_OPTIONS moved out of profile.server.
    - models[i]: normal recipes emit {"model": abs_normalized_path, "alias"?, ...overrides};
      adapter recipes (recipe.base non-empty) emit {"base", "adapter", "alias"?, ...allowed
      sampling/thinking overrides only}, never "model". Relative adapter file paths resolve
      against base_dir. Never inject default overrides not present in recipe.
    """
    server = {
        k: v
        for k, v in (profile.server or {}).items()
        if k not in ("model", "base", "adapter", "alias") and k not in _API_KEY_KEYS and k not in _MODEL_OPTIONS
    }
    moved_options = {
        k: v for k, v in (profile.server or {}).items() if k in _MODEL_OPTIONS
    }
    server["port"] = int(profile.port)
    if profile.lazy is not None:
        server["lazy"] = profile.lazy
    if profile.mock_engine:
        server["mock-engine"] = True

    engine = {
        k: v
        for k, v in (profile.engine or {}).items()
        if k not in ("model", "base", "adapter", "alias") and k not in _API_KEY_KEYS
    }
    merged_engine = {**moved_options, **engine}

    if base_dir is not None:
        base = Path(base_dir)
    elif profile.basalt_root:
        base = Path(profile.basalt_root)
    else:
        base = Path.cwd()

    models: list[dict[str, Any]] = []
    for recipe in profile.models or []:
        alias = (recipe.alias or "").strip()
        if recipe.is_adapter:
            entry: dict[str, Any] = {"base": recipe.base.strip()}
            if recipe.adapter is not None:
                entry["adapter"] = normalize_adapter_paths(recipe.adapter, base)
            if alias:
                entry["alias"] = alias
            for k, v in (recipe.overrides or {}).items():
                if k in ADAPTER_ENTRY_OPTIONS:
                    entry[k] = v
        else:
            entry = {"model": _abs_model_path(recipe.model, base)}
            if alias:
                entry["alias"] = alias
            for k, v in (recipe.overrides or {}).items():
                if k not in _MODEL_RESERVED:
                    entry[k] = normalize_adapter_paths(v, base) if k == "adapter" else v
        models.append(entry)

    return {
        "version": 2,
        "server": server,
        "engine": merged_engine,
        "models": models,
    }


def build_launch_command(
    profile: EnvironmentProfile,
    config_path: Path | str,
    basalt_root: Path | str,
    port: int | None = None,
    api_key: str | None = None,
) -> list[str]:
    """Build minimal process-level CLI: [basalt.exe, "serve", "--config", abs_cfg, "--port", str(p)].

    Add "--python", python_exe only when python_exe resolves to an existing file
    (profile.python_exe or <root>/.venv/Scripts/python.exe on Windows, .venv/bin/python
    elsewhere). Add "--api-key", key only when (api_key or profile.api_key) non-empty.
    Append list(profile.extra_cli) last.
    Never add model/engine tuning flags or --no-lazy on CLI.
    """
    root = Path(basalt_root)
    exe = str(paths.basalt_executable(root))
    cfg_abs = os.path.abspath(str(config_path))
    effective_port = port if port is not None else profile.port
    cmd = [exe, "serve", "--config", cfg_abs, "--port", str(effective_port)]

    if profile.python_exe:
        py = Path(profile.python_exe)
    elif os.name == "nt":
        py = root / ".venv" / "Scripts" / "python.exe"
    else:
        py = root / ".venv" / "bin" / "python"
    if py.is_file():
        cmd.extend(["--python", str(py)])

    key = api_key if api_key is not None else profile.api_key
    if key:
        cmd.extend(["--api-key", key])

    cmd.extend(str(a) for a in (profile.extra_cli or []))
    return cmd


def _prefixed(prefix: str, message: str) -> str:
    msg = str(message)
    return msg if msg.startswith(prefix) else f"{prefix}{msg}"


def _to_int(value: Any, default: int | None = None) -> int | None:
    if isinstance(value, bool):
        return default
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def _card_set(gpu_value: Any) -> frozenset[int] | None:
    s = str(gpu_value if gpu_value is not None else "").strip().lower()
    if not s or s == "all":
        return None
    nums: set[int] = set()
    for tok in s.split(","):
        t = tok.strip()
        if not t.isdigit():
            return None
        nums.add(int(t))
    return frozenset(nums) if nums else None


def _has_disjoint_subset(card_sets: list[frozenset[int] | None], k: int) -> bool:
    if k <= 0:
        return True
    n = len(card_sets)
    if k > n:
        return False

    def search(start: int, chosen: list[frozenset[int]]) -> bool:
        if len(chosen) == k:
            return True
        if n - start < k - len(chosen):
            return False
        for i in range(start, n):
            cs = card_sets[i]
            if cs is None:
                continue
            if all(cs.isdisjoint(other) for other in chosen):
                if search(i + 1, chosen + [cs]):
                    return True
        return False

    return search(0, [])


def validate_profile(
    profile: EnvironmentProfile,
    flags: FlagCatalog,
    platform_name: str | None = None,
) -> list[str]:
    """Return list of human-readable English error strings (empty list = valid).

    platform_name defaults to sys.platform ("win32" on Windows). Checks:
    - models non-empty; unique non-empty explicit aliases when set (case-sensitive)
      and non-empty effective names; model paths non-empty.
    - 1 <= profile.port <= 65535.
    - placement + value validation via flags.validate_section_values for server, engine,
      and each recipe.overrides ("model" with recipe.arch). Also flag api-key in any block.
    - gpu != "auto"; comma-separated multi-gpu string without gpu-mode (entry override
      falling back to profile.engine) -> error. gpu-mode given with a single numeric gpu
      -> error (obvious mismatch only); gpu-mode must be peer/split/tensor/pool when set.
    - max-loaded-models (profile.server.get("max-loaded-models", 1)): when > 1 verify that
      at least max-loaded-models recipes have pairwise disjoint card sets (card set from
      explicit gpu override or profile.engine["gpu"] (None when unset), plus numbered vision
      override card; "all"/unset/unparseable gpu -> colliding with any other set). Also error when
      max-loaded-models exceeds model count. Error names overlapping GPUs and suggests
      max-loaded-models=1 swap mode or separate GPUs.
    - model-cache-mib truthy: error on win32/nt; also error if len(models) < 2.
    - disk/KV streaming rules when an entry sets truthy "kv-disk" or effective "kv-resident" > 0:
      (a) for kv-disk, effective kv (entry override else profile.engine.get("kv")) must be
          exactly "int8" (case-insensitive), and flags.supports_arch("kv-disk", arch) True;
      (b) for kv-disk or kv-resident > 0, effective max-running (entry override else
          profile.engine.get("max-running", 1)) must equal 1;
      (c) when kv-disk is truthy, effective kv-resident (entry override else
          profile.engine.get("kv-resident") or 0) must be >= max(20480, spec * 2056) where
          spec is max(0, int(entry override "spec" if present else profile.engine.get("spec") or 0)).
    """
    errors: list[str] = []
    plat = platform_name if platform_name is not None else sys.platform
    is_windows = plat in ("win32", "nt") or (platform_name is None and os.name == "nt")
    engine_cfg = profile.engine or {}
    server_cfg = profile.server or {}
    recipes = list(profile.models or [])

    is_family_profile = bool((profile.family_id or "").strip())
    if not recipes and not is_family_profile:
        errors.append("models list must not be empty: configure at least one model")

    base_aliases = {
        (r.alias or "").strip() for r in recipes if not r.is_adapter and (r.alias or "").strip()
    }
    base_arch_by_alias = {
        (r.alias or "").strip(): (r.arch or "")
        for r in recipes
        if not r.is_adapter and (r.alias or "").strip()
    }
    seen_aliases: dict[str, int] = {}
    for i, recipe in enumerate(recipes):
        label = (recipe.alias or "").strip() or f"models[{i}]"
        model_path = str(recipe.model or "").strip()
        if recipe.is_adapter:
            if not (recipe.alias or "").strip():
                errors.append(f"{label}: an adapter entry requires an alias")
            bname = recipe.base.strip()
            if bname not in base_aliases:
                errors.append(f"{label}: base '{bname}' does not match the alias of any non-adapter model entry")
        elif not model_path and not is_family_profile:
            errors.append(f"{label}: model path must not be empty")
        eff_name = (recipe.alias or "").strip() or (Path(recipe.model).name if model_path else "")
        if not eff_name and not (is_family_profile and not model_path):
            errors.append(f"{label}: effective model name must not be empty")
        alias = (recipe.alias or "").strip()
        if alias:
            if alias in seen_aliases:
                errors.append(
                    f"duplicate alias '{alias}' on models[{seen_aliases[alias]}] and models[{i}]"
                )
            else:
                seen_aliases[alias] = i

    port = _to_int(profile.port)
    if port is None or not (1 <= port <= 65535):
        errors.append(f"port must be between 1 and 65535 (got {profile.port!r})")

    for msg in flags.validate_section_values("server", server_cfg):
        errors.append(_prefixed("server: ", msg))
    for msg in flags.validate_section_values("engine", engine_cfg):
        errors.append(_prefixed("engine: ", msg))
    for section_name, block in (("server", server_cfg), ("engine", engine_cfg)):
        for bad_key in sorted(_API_KEY_KEYS & set(block)):
            errors.append(
                f"{section_name}: '{bad_key}' is not allowed in config files; use --api-key on CLI"
            )

    for i, recipe in enumerate(recipes):
        label = (recipe.alias or "").strip() or f"models[{i}]"
        ov = recipe.overrides or {}
        if recipe.is_adapter:
            base_name = recipe.base.strip()
            eff_arch = recipe.arch or base_arch_by_alias.get(base_name, "")
            allowed_ov = {k: v for k, v in ov.items() if k in ADAPTER_ENTRY_OPTIONS}
            for k in ov:
                if k not in ADAPTER_ENTRY_OPTIONS:
                    errors.append(
                        f"model '{label}': '{k}' is not allowed on an adapter entry "
                        f"(only sampling/thinking settings; engine settings belong on base '{base_name}')"
                    )
            for bad_key in sorted(_API_KEY_KEYS & set(ov)):
                errors.append(
                    f"model '{label}': '{bad_key}' is not allowed in config files; use --api-key on CLI"
                )
            if recipe.adapter is None:
                errors.append(f"model '{label}': adapter entry requires an adapter (file path, object, or list)")
            else:
                aerr = validate_adapter_spec(recipe.adapter, f"model '{label}'.adapter")
                if aerr:
                    errors.append(aerr)
            for msg in flags.validate_section_values("model", allowed_ov, arch=eff_arch or None):
                errors.append(_prefixed(f"model '{label}': ", msg))
            continue
        recipe_arch = recipe.arch or (recipes[0].arch if recipes else "") if is_family_profile else recipe.arch
        for msg in flags.validate_section_values("model", ov, arch=recipe_arch or None):
            errors.append(_prefixed(f"model '{label}': ", msg))
        for bad_key in sorted(_API_KEY_KEYS & set(ov)):
            errors.append(
                f"model '{label}': '{bad_key}' is not allowed in config files; use --api-key on CLI"
            )

        gpu_val = ov.get("gpu", engine_cfg.get("gpu"))
        gpu_str = str(gpu_val if gpu_val is not None else "").strip()
        gm_val = ov.get("gpu-mode", engine_cfg.get("gpu-mode"))
        gm_str = str(gm_val).strip() if gm_val is not None else ""

        if gpu_str.lower() == "auto":
            errors.append(
                f"model '{label}': gpu 'auto' is not allowed; specify explicit card numbers"
            )
        if gm_str:
            if gm_str.lower() not in _GPU_MODES:
                errors.append(
                    f"model '{label}': gpu-mode '{gm_str}' invalid; expected one of "
                    "peer, split, tensor, pool"
                )
            if gpu_str.isdigit():
                errors.append(
                    f"gpu-mode requires two or more cards (model '{label}' has gpu '{gpu_str}')"
                )
        tokens = [t.strip() for t in gpu_str.split(",") if t.strip()]
        if len(tokens) >= 2 and not gm_str:
            errors.append(
                f"gpu-mode is required when gpu names two or more cards ({label})"
            )

    mlm = _to_int(server_cfg.get("max-loaded-models", 1), default=1)
    if mlm is not None and mlm > 1:
        if mlm > len(recipes):
            errors.append(
                f"max-loaded-models={mlm} exceeds total models ({len(recipes)})"
            )
        else:
            card_sets: list[frozenset[int] | None] = []
            gpu_descs: list[str] = []
            for recipe in recipes:
                ov = recipe.overrides or {}
                gv = ov.get("gpu", engine_cfg.get("gpu"))
                cs = _card_set(gv)
                vision = ov.get("vision")
                if cs is not None and vision is not None:
                    vs = str(vision).strip()
                    if vs.isdigit() and vs.lower() not in ("dynamic", "cpu", "off"):
                        cs = cs | frozenset({int(vs)})
                card_sets.append(cs)
                gpu_descs.append(str(gv))
            if not _has_disjoint_subset(card_sets, mlm):
                errors.append(
                    f"max-loaded-models={mlm} with {len(recipes)} models requires {mlm} models "
                    f"with pairwise disjoint GPUs, but GPUs overlap (gpu values: {', '.join(gpu_descs)}); "
                    "set max-loaded-models = 1 for router swap mode or assign separate GPUs"
                )

    cache_mib = server_cfg.get("model-cache-mib") or any(
        (r.overrides or {}).get("model-cache-mib") for r in recipes if not r.is_adapter
    )
    if cache_mib:
        if is_windows:
            errors.append(
                "RAM model parking (model-cache-mib) is refused on Windows; use Linux or disable it"
            )
        if len(recipes) < 2:
            errors.append("model-cache-mib requires at least two configured models")

    for i, recipe in enumerate(recipes):
        if recipe.is_adapter or (is_family_profile and not str(recipe.model or "").strip()):
            continue
        label = (recipe.alias or "").strip() or f"models[{i}]"
        ov = recipe.overrides or {}
        arch = recipe.arch or ""
        kv_disk = ov.get("kv-disk", engine_cfg.get("kv-disk"))
        kv_disk_on = bool(kv_disk)
        kv_res_raw = ov.get("kv-resident", engine_cfg.get("kv-resident") or 0)
        kv_res_str = kv_res_raw.strip() if isinstance(kv_res_raw, str) else None
        kv_res_host = kv_res_str in ("host", "auto")
        kv_res = _to_int(kv_res_raw, default=0) or 0

        if arch:
            if kv_res_str == "host" and arch not in ("mistral5", "museglimmer"):
                errors.append(
                    f"model '{label}': kv-resident='host' is only supported on mistral5/museglimmer (arch '{arch}')"
                )
            elif kv_res_str == "auto" and arch != "museglimmer":
                errors.append(
                    f"model '{label}': kv-resident='auto' is only supported on museglimmer (arch '{arch}')"
                )
            elif not kv_res_host and kv_res > 0 and arch in ("mistral5", "museglimmer"):
                errors.append(
                    f"model '{label}': numeric kv-resident is refused on {arch}; use 'host' or 'auto' (museglimmer)"
                )

        if not (kv_disk_on or kv_res > 0):
            continue

        if kv_disk_on:
            kv_eff = str(ov.get("kv", engine_cfg.get("kv", "")) or "").strip().lower()
            if kv_eff != "int8":
                errors.append(
                    f"model '{label}': kv-disk requires kv='int8' (effective kv is '{kv_eff or 'unset'}')"
                )
            if not flags.supports_arch("kv-disk", recipe.arch or None):
                errors.append(
                    f"model '{label}': kv-disk is not supported on arch '{recipe.arch or 'unknown'}'"
                )

        mr_raw = ov.get("max-running", engine_cfg.get("max-running", 1))
        mr_val = _to_int(mr_raw, default=None)
        if mr_val != 1:
            errors.append(
                f"model '{label}': disk/KV streaming (kv-disk / kv-resident) requires max-running = 1 "
                f"(got {mr_raw!r})"
            )

        if kv_disk_on:
            spec_raw = ov["spec"] if "spec" in ov else (engine_cfg.get("spec") or 0)
            spec = max(0, _to_int(spec_raw, default=0) or 0)
            minimum = max(20480, spec * 2056)
            if kv_res < minimum:
                shown = kv_res_raw if kv_res_host else kv_res
                errors.append(
                    f"model '{label}': kv-disk requires numeric kv-resident >= {minimum} (got {shown!r})"
                )

    return list(dict.fromkeys(errors))


def _norm_case_str(path_str: str) -> str:
    return os.path.normcase(os.path.normpath(str(path_str)))


def value_differs_from_default(flags: FlagCatalog | None, key: str, value: Any) -> bool:
    """Whether value is explicitly set and differs from the flag's known default.

    Keys with no known default (spec.default is None) or unknown specs are treated as
    explicitly set values (kept).
    """
    spec = None
    if flags is not None and hasattr(flags, "get"):
        try:
            spec = flags.get(key)
        except Exception:
            spec = None
    if spec is None or getattr(spec, "default", None) is None:
        return True
    default = spec.default
    if isinstance(value, bool) != isinstance(default, bool):
        return True
    return value != default


def changed_only_values(values: dict[str, Any], flags: FlagCatalog | None) -> dict[str, Any]:
    """Filter a parameter dict to entries that differ from defaults (or have no known default)."""
    return {
        k: v
        for k, v in (values or {}).items()
        if value_differs_from_default(flags, str(k), v)
    }


def prune_profile_defaults(prof: EnvironmentProfile, flags: FlagCatalog | None) -> EnvironmentProfile:
    """Remove parameter values equal to known defaults from prof's server/engine/recipe overrides.

    Mutates and returns prof (call on a cloned draft before saving). Structural recipe fields
    (model, base, adapter, alias) are preserved.
    """
    prof.server = changed_only_values(prof.server or {}, flags)
    prof.engine = changed_only_values(prof.engine or {}, flags)
    for rec in prof.models or []:
        rec.overrides = changed_only_values(rec.overrides or {}, flags)
    return prof


def profile_family_tags(prof: EnvironmentProfile) -> set[str]:
    """Family ids associated with a profile (explicit family_id, or uniform recipe families)."""
    fid = (prof.family_id or "").strip()
    if fid:
        return {fid}
    rec_fids = {str(r.family_id).strip() for r in (prof.models or []) if str(getattr(r, "family_id", "") or "").strip()}
    non_adapter = [r for r in (prof.models or []) if not r.is_adapter]
    if rec_fids and len(non_adapter) == len(prof.models) and len(rec_fids) == 1:
        return rec_fids
    return set()


def profile_belongs_to_family(prof: EnvironmentProfile, family_id: str) -> bool:
    fid = (family_id or "").strip()
    if not fid:
        return not (prof.family_id or "").strip()
    return fid in profile_family_tags(prof)


def build_family_profile(
    name: str,
    family_id: str,
    config_path: Path | str,
    catalog: Any = None,
    profile_id: str | None = None,
) -> EnvironmentProfile:
    """Create a family-scoped profile preset for family_id from entries in a v2 config.

    Defaults to only_changed=True. Contains recipes for matching family entries in the
    config (their current explicit overrides) and empty shared engine overrides so no
    hardcoded defaults are introduced.
    """
    cfg_path = Path(config_path).resolve()
    cfg_dir = cfg_path.parent
    raw = config_io.load_jsonc(cfg_path)
    server_raw = dict(raw.get("server") or {})
    port = int(server_raw.pop("port", 8080))

    if catalog is None:
        try:
            from basalt_launcher.model_family import ModelFamilyCatalog as _MFC

            cat_root = cfg_dir
            if not (cat_root / "docs" / "models" / "models.json").is_file():
                found = paths.resolve_basalt_root()
                if found is not None:
                    cat_root = found
            catalog = _MFC(cat_root)
        except Exception:
            catalog = None

    recipes: list[ModelRecipe] = []
    fam_arch = ""
    for e in raw.get("models") or []:
        if not isinstance(e, dict) or "base" in e:
            continue
        m_raw = str(e.get("model") or "")
        if not m_raw:
            continue
        abs_model = _abs_model_path(m_raw, cfg_dir)
        e_fid, e_arch = "", ""
        if catalog is not None:
            try:
                meta = catalog.inspect_model(abs_model)
                e_fid = str(getattr(meta, "family_id", "") or "")
                e_arch = str(getattr(meta, "arch", "") or "")
            except Exception:
                pass
        if e_fid and e_fid != family_id:
            continue
        if not e_fid:
            # Without catalog metadata, only include entries matching family_id hints in path.
            continue
        fam_arch = fam_arch or e_arch
        ov = {k: v for k, v in e.items() if k not in ("model", "alias")}
        recipes.append(
            ModelRecipe(
                model=abs_model,
                alias=str(e.get("alias") or ""),
                overrides=ov,
                family_id=family_id,
                arch=e_arch,
            )
        )

    if catalog is not None and not fam_arch:
        try:
            fam_obj = catalog.get_family(family_id)
            if fam_obj is not None:
                fam_arch = str(getattr(fam_obj, "arch", "") or "")
        except Exception:
            pass

    return EnvironmentProfile(
        id=profile_id or slugify(name),
        name=name,
        description=(
            f"Family parameter preset for {family_id}. Applies parameter overrides onto "
            f"matching family entries only; other model families and config port are left untouched."
        ),
        tags=[],
        builtin=False,
        basalt_root=str(cfg_dir),
        port=port,
        server={},
        engine={},
        models=recipes,
        lazy=None,
        mock_engine=False,
        family_id=family_id,
        only_changed=True,
    )


def _recipe_overrides_for_entry(
    prof: EnvironmentProfile,
    e_abs_model: str,
    e_alias: str,
    prof_base_dir: Path,
) -> dict[str, Any]:
    generic_ov: dict[str, Any] = {}
    alias_ov: dict[str, Any] = {}
    specific_ov: dict[str, Any] = {}
    target_p = _norm_case_str(e_abs_model)
    for rec in prof.models or []:
        if rec.is_adapter:
            continue
        r_model = str(rec.model or "").strip()
        if not r_model:
            if (rec.alias or "").strip() and (rec.alias or "").strip() == e_alias:
                alias_ov.update(rec.overrides or {})
            elif not (rec.alias or "").strip():
                generic_ov.update(rec.overrides or {})
        elif _norm_case_str(_abs_model_path(r_model, prof_base_dir)) == target_p:
            specific_ov.update(rec.overrides or {})
    return {**generic_ov, **alias_ov, **specific_ov}


def merge_profile_into_config(
    prof: EnvironmentProfile,
    base_cfg: dict[str, Any],
    config_dir: Path | str | None = None,
    flags: FlagCatalog | None = None,
    catalog: Any = None,
) -> dict[str, Any]:
    """Merge a family-scoped profile onto base_cfg without touching other families.

    - Global profiles (family_id empty) return build_config(prof) (legacy full replacement).
    - Family profiles merge explicit prof.server keys (except port) into server, leave top-level
      engine untouched, and write combined family overrides onto non-adapter model entries of
      matching family only (preserving their model paths and aliases). Port is preserved.
    """
    if not (prof.family_id or "").strip():
        base = Path(config_dir) if config_dir is not None else Path(prof.basalt_root or ".")
        return build_config(prof, base_dir=base)

    fam_id = prof.family_id.strip()
    out: dict[str, Any] = copy.deepcopy(base_cfg) if isinstance(base_cfg, dict) else {}
    out.setdefault("version", 2)

    orig_server = dict(out.get("server") or {})
    srv = dict(orig_server)
    for k, v in (prof.server or {}).items():
        if k in ("port", "model", "base", "adapter", "alias") or k in _API_KEY_KEYS:
            continue
        srv[k] = v
    if prof.lazy is not None:
        srv["lazy"] = prof.lazy
    if prof.mock_engine:
        srv["mock-engine"] = True
    srv["port"] = orig_server["port"] if "port" in orig_server else 8080
    if orig_server or srv:
        out["server"] = srv

    engine_shared = {
        k: v
        for k, v in (prof.engine or {}).items()
        if k not in _MODEL_RESERVED and k != "adapter" and k not in _API_KEY_KEYS
    }

    cfg_dir = Path(config_dir) if config_dir is not None else Path(prof.basalt_root or ".")
    prof_base_dir = Path(prof.basalt_root) if prof.basalt_root else cfg_dir
    fam_arch = next((str(r.arch) for r in (prof.models or []) if getattr(r, "arch", "")), "")

    entries = out.get("models")
    if not isinstance(entries, list):
        return out
    for e in entries:
        if not isinstance(e, dict) or "base" in e:
            continue
        raw_m = str(e.get("model") or "")
        if not raw_m:
            continue
        e_abs = _abs_model_path(raw_m, cfg_dir)
        e_fid, e_arch = "", ""
        if catalog is not None:
            try:
                meta = catalog.inspect_model(e_abs)
                e_fid = str(getattr(meta, "family_id", "") or "")
                e_arch = str(getattr(meta, "arch", "") or "")
            except Exception:
                pass
        target_p = _norm_case_str(e_abs)
        if e_fid:
            belongs = e_fid == fam_id
        else:
            belongs = any(
                _norm_case_str(_abs_model_path(str(r.model), prof_base_dir)) == target_p
                for r in (prof.models or [])
                if not r.is_adapter and str(r.model or "").strip()
            )
        if not belongs:
            continue

        arch_eff = e_arch or fam_arch
        if not arch_eff:
            for rec in prof.models or []:
                if rec.arch and rec.model and _norm_case_str(_abs_model_path(rec.model, prof_base_dir)) == target_p:
                    arch_eff = rec.arch
                    break
        recipe_ov = _recipe_overrides_for_entry(prof, e_abs, str(e.get("alias") or ""), prof_base_dir)
        combined = {**engine_shared, **recipe_ov}
        for bad in _API_KEY_KEYS | _MODEL_RESERVED:
            combined.pop(bad, None)
        has_flag_specs = True
        if flags is None or not hasattr(flags, "strip_unsupported"):
            has_flag_specs = False
        elif hasattr(flags, "all_specs"):
            try:
                has_flag_specs = bool(flags.all_specs())
            except Exception:
                has_flag_specs = False
        if has_flag_specs:
            combined, _removed = flags.strip_unsupported(combined, arch_eff)
        for k, v in combined.items():
            if k not in _MODEL_RESERVED and k not in _API_KEY_KEYS:
                e[k] = v

    if "engine" not in base_cfg:
        out.pop("engine", None)
    return out


def build_profile_launch_config(
    profile: EnvironmentProfile,
    root: Path | str,
    base_config_path: Path | str | None = None,
    flags: FlagCatalog | None = None,
    catalog: Any = None,
) -> dict[str, Any]:
    """Build the config dict used when launching a profile via supervision.

    Global profiles use build_config. Family-scoped profiles merge onto the root's
    basalt_config.json (or base_config_path) so all models in the base config remain
    available while the target family gets its preset parameters. Merging from the
    source config makes repeated starts idempotent.
    """
    if not (profile.family_id or "").strip():
        return build_config(profile, base_dir=profile.basalt_root or str(root))

    root_p = Path(root)
    if profile.basalt_root and Path(profile.basalt_root).is_dir():
        root_p = Path(profile.basalt_root)
    cfg_path = Path(base_config_path) if base_config_path else (root_p / "basalt_config.json")
    cfg_dir = cfg_path.resolve().parent if cfg_path.is_file() else cfg_path.parent

    if flags is None:
        try:
            from basalt_launcher.flags_catalog import FlagCatalog as _FC

            flags = _FC(root_p)
        except Exception:
            flags = None
    if catalog is None:
        try:
            from basalt_launcher.model_family import ModelFamilyCatalog as _MFC

            catalog = _MFC(root_p)
        except Exception:
            catalog = None

    base_cfg: dict[str, Any] = {}
    if cfg_path.is_file():
        try:
            loaded = config_io.load_jsonc(cfg_path)
            if isinstance(loaded, dict):
                base_cfg = loaded
        except Exception:
            base_cfg = {}
    if not base_cfg.get("models"):
        return build_config(profile, base_dir=cfg_dir)

    cfg = merge_profile_into_config(profile, base_cfg, config_dir=cfg_dir, flags=flags, catalog=catalog)
    for e in cfg.get("models") or []:
        if not isinstance(e, dict):
            continue
        mval = e.get("model")
        if isinstance(mval, str) and mval.strip():
            e["model"] = _abs_model_path(mval, cfg_dir)
        if "adapter" in e and e["adapter"] is not None:
            e["adapter"] = normalize_adapter_paths(e["adapter"], cfg_dir)
    return cfg


class ProfileStore:
    """Stores EnvironmentProfile JSON files in a directory (default paths.profiles_dir())."""

    def __init__(self, directory: Path | str | None = None) -> None:
        from basalt_launcher import paths

        self.directory = Path(directory) if directory is not None else paths.profiles_dir()
        self.directory.mkdir(parents=True, exist_ok=True)

    def list(self, seed: bool = True) -> list[EnvironmentProfile]:
        """Return profiles sorted by (not builtin, name.lower()). If seed and directory has
        no *.json files yet and seed=True, create one builtin profile mirroring current
        basalt_config.json as-is if available (otherwise a generic multi-model swap template),
        without inventing hardcoded gpu/kv/spec/resident-experts defaults."""
        if seed and not any(self.directory.glob("*.json")):
            self._seed_builtins()
        out: list[EnvironmentProfile] = []
        for f in sorted(self.directory.glob("*.json")):
            if not f.is_file():
                continue
            try:
                data = json.loads(f.read_text(encoding="utf-8-sig"))
                if not isinstance(data, dict):
                    continue
                p = EnvironmentProfile.from_dict(data)
            except Exception:
                continue
            if not p.id:
                p.id = f.stem
            out.append(p)
        out.sort(key=lambda p: (not p.builtin, p.name.lower()))
        return out

    def _seed_builtins(self) -> None:
        root = paths.resolve_basalt_root()
        imported: EnvironmentProfile | None = None
        if root is not None:
            cfg_file = Path(root) / "basalt_config.json"
            if cfg_file.is_file():
                try:
                    p = self.profile_from_config(
                        "Current basalt_config.json",
                        cfg_file,
                        profile_id="imported-current-config",
                    )
                    p.builtin = True
                    p.tags = ["builtin"]
                    imported = p
                except Exception:
                    imported = None
        if imported is not None:
            self.save(imported)
            return

        template = EnvironmentProfile(
            id="multi-model-swap-template",
            name="Multi-model Swap (same GPU)",
            description=(
                "Template: edit the model path to a real .basalt file before launching. "
                "Loads one model at a time on the same GPU (router swap mode)."
            ),
            tags=["builtin", "template"],
            builtin=True,
            server={"max-loaded-models": 1},
            models=[ModelRecipe(model="MODEL_PATH.basalt", alias="model-a")],
        )
        self.save(template)

    def get(self, profile_id_or_name: str) -> EnvironmentProfile | None:
        """Find by exact id, slugified id, or case-insensitive name."""
        raw_key = str(profile_id_or_name or "")
        key = raw_key.strip()
        if not key:
            return None
        profs = self.list(seed=False)
        for p in profs:
            if p.id == raw_key or p.id == key:
                return p
        skey = slugify(key)
        for p in profs:
            if slugify(p.id) == skey:
                return p
        for p in profs:
            if p.name.lower() == key.lower():
                return p
        return None

    def save(self, profile: EnvironmentProfile) -> Path:
        """Persist profile to <directory>/<profile.id>.json (assign slug id from name if empty)."""
        self.directory.mkdir(parents=True, exist_ok=True)
        if not profile.id:
            profile.id = slugify(profile.name)
        else:
            profile.id = slugify(profile.id)
        dest = self.directory / f"{profile.id}.json"
        text = json.dumps(profile.to_dict(), indent=2, ensure_ascii=True) + "\n"
        config_io.atomic_write_text(dest, text)
        return dest

    def delete(self, profile_id: str) -> bool:
        p = self.get(profile_id)
        if p is None:
            return False
        f = self.directory / f"{p.id}.json"
        if not f.is_file():
            return False
        try:
            f.unlink(missing_ok=True)
        except OSError:
            return False
        return True

    def duplicate(self, profile_id: str, new_name: str) -> EnvironmentProfile:
        src = self.get(profile_id)
        if src is None:
            raise ValueError(f"Profile not found: {profile_id}")
        dup = EnvironmentProfile.from_dict(src.to_dict())
        base_id = slugify(new_name)
        new_id = base_id
        counter = 2
        while (self.directory / f"{new_id}.json").exists():
            new_id = f"{base_id}-{counter}"
            counter += 1
        dup.id = new_id
        dup.name = new_name
        dup.builtin = False
        self.save(dup)
        return dup

    def import_file(self, path: Path | str) -> EnvironmentProfile:
        data = config_io.load_jsonc(path)
        prof = EnvironmentProfile.from_dict(data)
        base_id = slugify(prof.id or prof.name)
        candidate = base_id
        if self.get(candidate) is not None or (self.directory / f"{candidate}.json").exists():
            candidate = f"{base_id}-imported"
            counter = 2
            while (
                self.get(candidate) is not None
                or (self.directory / f"{candidate}.json").exists()
            ):
                candidate = f"{base_id}-imported-{counter}"
                counter += 1
        prof.id = candidate
        prof.builtin = False
        self.save(prof)
        return prof

    def export_file(self, profile_id: str, path: Path | str) -> Path:
        p = self.get(profile_id)
        if p is None:
            raise ValueError(f"Profile not found: {profile_id}")
        dest = Path(path)
        text = json.dumps(p.to_dict(), indent=2, ensure_ascii=True) + "\n"
        config_io.atomic_write_text(dest, text)
        return dest

    def profile_from_config(
        self,
        name: str,
        config_path: Path | str,
        profile_id: str | None = None,
        family_id: str | None = None,
    ) -> EnvironmentProfile:
        """Import an existing v2 JSONC config into an EnvironmentProfile (config_io.load_jsonc).

        When family_id is given, returns a family-scoped profile (only entries of that
        family in models, family_id set, only_changed=True default).
        relative model paths in config resolve against config_path.parent to absolute paths.
        Port taken from server.port (default 8080), server dict omits port. basalt_root = config parent if bin/ there."""
        if family_id:
            return build_family_profile(name, family_id, config_path, profile_id=profile_id)
        raw = config_io.load_jsonc(config_path)
        server_raw = dict(raw.get("server") or {})
        port = int(server_raw.pop("port", 8080))
        engine = dict(raw.get("engine") or {})
        cfg_parent = Path(config_path).resolve().parent

        models: list[ModelRecipe] = []
        for e in raw.get("models") or []:
            if not isinstance(e, dict):
                continue
            alias = str(e.get("alias") or "")
            if "base" in e:
                bname = str(e.get("base") or "")
                ad_val = e.get("adapter")
                ad_norm = normalize_adapter_paths(ad_val, cfg_parent) if ad_val is not None else None
                overrides = {k: v for k, v in e.items() if k not in ("model", "base", "adapter", "alias")}
                models.append(ModelRecipe(model="", base=bname, adapter=ad_norm, alias=alias, overrides=overrides))
            else:
                model_str = str(e.get("model") or "")
                abs_model = _abs_model_path(model_str, cfg_parent) if model_str else ""
                overrides = {k: v for k, v in e.items() if k not in ("model", "alias")}
                if "adapter" in overrides and overrides["adapter"] is not None:
                    overrides["adapter"] = normalize_adapter_paths(overrides["adapter"], cfg_parent)
                models.append(ModelRecipe(model=abs_model, alias=alias, overrides=overrides))

        basalt_root = str(cfg_parent) if (cfg_parent / "bin").is_dir() else str(cfg_parent)
        return EnvironmentProfile(
            id=profile_id or slugify(name),
            name=name,
            basalt_root=basalt_root,
            port=port,
            server=server_raw,
            engine=engine,
            models=models,
            builtin=False,
        )

    def write_environment_config(
        self, profile: EnvironmentProfile, dest_path: Path | str | None = None
    ) -> Path:
        """Write build_config(profile) JSON (indent=2, UTF-8) atomically and return path.
        Default destination: paths.environments_dir() / f"{profile.id}.json"."""
        dest = (
            Path(dest_path)
            if dest_path is not None
            else paths.environments_dir() / f"{profile.id}.json"
        )
        base_dir = Path(profile.basalt_root) if profile.basalt_root else dest.parent
        cfg = build_config(profile, base_dir=base_dir)
        text = json.dumps(cfg, indent=2, ensure_ascii=True) + "\n"
        config_io.atomic_write_text(dest, text)
        return Path(dest).resolve()
