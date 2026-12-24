"""Official Basalt model catalog and .basalt metadata inspection. Implemented by Agent A1."""

from __future__ import annotations

import json
import os
import re
import struct
from dataclasses import asdict, fields, replace
from pathlib import Path
from typing import Any

from basalt_launcher.types import FamilyInfo, ModelMeta

MAGIC = b"BASALTMF"
VERSION = 3
LEGACY_VERSION = 2
HEADER = struct.Struct("<8sIIQBB6s32s")
HEADER_BYTES = 65536
ENTRY = struct.Struct("<64sQQ32sB15s")
_MAX_HEADER_SECTIONS = (HEADER_BYTES - HEADER.size) // ENTRY.size
_SKIP_DIR_NAMES = {"node_modules", "$recycle.bin"}
_PART_FILE_RE = re.compile(r"-\d{2,}\.basalt$", re.IGNORECASE)
_PROF_RE = re.compile(r"^(?P<arch>.+)-(?P<layers>\d+)x(?P<experts>\d+)\.prof$")


def _norm_text(value: str) -> str:
    return re.sub(r"[^a-z0-9]", "", str(value or "").lower())


def _optional_int(value: Any) -> int | None:
    if isinstance(value, int) and not isinstance(value, bool):
        return value
    return None


def _table_cells(line: str) -> list[str]:
    return [cell.strip() for cell in line.strip().strip("|").split("|")]


def _parse_layer_experts(text: str) -> tuple[int | None, int | None]:
    clean = str(text or "")
    m = re.match(r"^\s*(?:\d+B\s+\S+:\s*)?(\d+)", clean)
    if not m:
        return None, None
    layers = int(m.group(1))
    em = re.search(r"(\d+)\s+per layer", clean)
    experts = int(em.group(1)) if em else None
    return layers, experts


def read_model_meta(path: Path | str) -> ModelMeta:
    """Read .basalt header and meta section without importing tools/ or reading weights.

    Format (tools/model_file.py):
      HEADER = struct.Struct("<8sIIQBB6s32s")  # 64 bytes; magic == b"BASALTMF"
      HEADER_BYTES = 65536
      ENTRY = struct.Struct("<64sQQ32sB15s")    # 128 bytes: name, off, size, digest, part, pad
    Header layout: [0:64] header, then n_sections ENTRY records at 64 + i*128
    (part table for multi-part files follows entries; only read section with part == 0,
    otherwise report error). Section offsets are absolute byte offsets in part 0 file.
    From meta JSON use meta["gguf_kv"]["general.architecture"] (fallback meta.get("arch")),
    "{arch}.block_count", "{arch}.expert_count", "{arch}.context_length", meta.get("name").
    Never raise on missing/invalid files: return ModelMeta with exists/error populated.
    family_id is left empty here (ModelFamilyCatalog.inspect_model fills it).
    """
    try:
        abs_path = str(Path(path).resolve())
    except Exception:
        abs_path = os.path.abspath(str(path))

    def fail(message: str, size_bytes: int = 0) -> ModelMeta:
        return ModelMeta(path=abs_path, exists=True, size_bytes=size_bytes, error=message)

    if not os.path.exists(abs_path):
        return ModelMeta(path=abs_path, exists=False)
    try:
        size_bytes = os.path.getsize(abs_path)
        with open(abs_path, "rb") as fh:
            if size_bytes < HEADER.size:
                return fail("file too small for .basalt header", size_bytes)
            head = fh.read(HEADER_BYTES)
            if len(head) < HEADER.size:
                return fail("could not read .basalt header", size_bytes)
            magic, version, n_sections, _file_bytes, part, _extra, _pad, pack_id = HEADER.unpack_from(head, 0)
            if magic != MAGIC:
                return fail("not a .basalt model file (bad magic)", size_bytes)
            if version not in (LEGACY_VERSION, VERSION):
                return fail(f"unsupported .basalt version {version}", size_bytes)
            if part != 0:
                return fail("part != 0: not part 1", size_bytes)
            if n_sections > _MAX_HEADER_SECTIONS or HEADER.size + n_sections * ENTRY.size > len(head):
                return fail("invalid .basalt section table", size_bytes)
            meta_entry: tuple[int, int, int] | None = None
            meta_in_other_part = False
            for i in range(n_sections):
                raw_name, off, size, _digest, pt, _epad = ENTRY.unpack_from(head, HEADER.size + i * ENTRY.size)
                name = raw_name.rstrip(b"\0").decode("utf-8", errors="replace")
                if name == "meta":
                    if pt == 0 and meta_entry is None:
                        meta_entry = (off, size, pt)
                    elif meta_entry is None:
                        meta_in_other_part = True
            if meta_entry is None:
                msg = "meta section is not in part 0" if meta_in_other_part else "no meta section found"
                return fail(msg, size_bytes)
            off, size, _pt = meta_entry
            if size <= 0 or size > 512 * 1024 * 1024 or off < HEADER_BYTES or off + size > size_bytes:
                return fail("meta section has invalid bounds", size_bytes)
            fh.seek(off)
            payload = fh.read(size)
        try:
            meta = json.loads(payload.decode("utf-8"))
        except (UnicodeDecodeError, ValueError) as exc:
            return fail(f"invalid meta JSON: {exc.__class__.__name__}", size_bytes)
        if not isinstance(meta, dict):
            return fail("meta section is not a JSON object", size_bytes)
        kv = meta.get("gguf_kv")
        if not isinstance(kv, dict):
            kv = {}
        arch = str(kv.get("general.architecture") or meta.get("arch") or "")
        layers = _optional_int(kv.get(f"{arch}.block_count")) if arch else None
        experts = _optional_int(kv.get(f"{arch}.expert_count")) if arch else None
        context_length = _optional_int(kv.get(f"{arch}.context_length")) if arch else None
        meta_name = str(meta.get("name") or kv.get("general.name") or "")
        return ModelMeta(
            path=abs_path,
            exists=True,
            size_bytes=size_bytes,
            arch=arch,
            layers=layers,
            experts=experts,
            context_length=context_length,
            meta_name=meta_name,
            family_id="",
            pack_id=pack_id.hex() if any(pack_id) else "",
            error="",
        )
    except Exception as exc:
        return fail(f"failed to read model file: {exc.__class__.__name__}")


class ModelFamilyCatalog:
    """Loads <root>/docs/models/models.json and <root>/docs/models/index.md."""

    def __init__(self, basalt_root: Path | str, cache_path: Path | None = None) -> None:
        self.root = Path(basalt_root)
        self.cache_path = Path(cache_path) if cache_path is not None else None
        self._families: list[FamilyInfo] = []
        self._by_id: dict[str, FamilyInfo] = {}
        self._family_sigs: dict[str, tuple[int | None, int | None]] = {}
        self._family_col: dict[str, int] = {}
        self._arch_labels: dict[str, str] = {}
        self._mem_cache: dict[str, tuple[int, int, ModelMeta]] = {}
        self._disk_cache: dict[str, dict[str, Any]] | None = None
        self._load_catalog()

    def _load_catalog(self) -> None:
        docs_dir = self.root / "docs" / "models"
        raw_models: list[dict[str, Any]] = []
        try:
            data = json.loads((docs_dir / "models.json").read_text(encoding="utf-8"))
            if isinstance(data, dict) and isinstance(data.get("models"), list):
                raw_models = [m for m in data["models"] if isinstance(m, dict) and m.get("id")]
        except (OSError, ValueError):
            raw_models = []

        labels: list[str] = []
        arch_cells: list[str] = []
        layer_cells: list[str] = []
        try:
            lines = (docs_dir / "index.md").read_text(encoding="utf-8").splitlines()
        except OSError:
            lines = []
        for line in lines:
            if not line.strip().startswith("|"):
                continue
            cs = _table_cells(line)
            if len(cs) < 3:
                continue
            if cs[0] == "" and not labels:
                labels = cs[1:]
            elif cs[0] == "Architecture id":
                arch_cells = cs[1:]
            elif cs[0] == "Layers, experts":
                layer_cells = cs[1:]

        col_norms = [_norm_text(lbl.replace("`", "")) for lbl in labels]
        col_arches = [re.sub(r"[`*]", "", c).strip() for c in arch_cells]
        col_sigs = [_parse_layer_experts(c) for c in layer_cells]

        for raw in raw_models:
            fid = str(raw.get("id"))
            fname = str(raw.get("name") or fid)
            id_norm = _norm_text(fid)
            name_norm = _norm_text(fname)
            target_norms = {n for n in (id_norm, name_norm) if n}

            best_col: int | None = None
            best_score = 0
            for idx, cn in enumerate(col_norms):
                if not cn:
                    continue
                if cn in target_norms:
                    score = 100
                elif any(t.startswith(cn) for t in target_norms):
                    score = 50 + len(cn)
                else:
                    score = 0
                if score > best_score:
                    best_score = score
                    best_col = idx

            arch = ""
            sig: tuple[int | None, int | None] = (None, None)
            if best_col is not None:
                if best_col < len(col_arches):
                    arch = col_arches[best_col]
                if best_col < len(col_sigs):
                    sig = col_sigs[best_col]
                if best_col < len(labels):
                    self._arch_labels.setdefault(arch, labels[best_col].replace("`", "").strip())
            if not arch:
                arch = str(raw.get("arch") or "")

            rec = raw.get("recommend")
            if not isinstance(rec, dict):
                rec = {}
            kv_raw = rec.get("kv")
            if isinstance(kv_raw, str):
                recommend_kv = (kv_raw,) if kv_raw else ()
            elif isinstance(kv_raw, (list, tuple)):
                recommend_kv = tuple(str(k) for k in kv_raw if k)
            else:
                recommend_kv = ()
            rec_ctx = rec.get("context")
            recommend_context = int(rec_ctx) if isinstance(rec_ctx, (int, float)) and not isinstance(rec_ctx, bool) else 0

            cat = str(raw.get("type") or "")
            inputs_raw = raw.get("input")
            inputs = tuple(str(x) for x in inputs_raw) if isinstance(inputs_raw, list) and inputs_raw else ("text",)
            max_gpus_raw = raw.get("maxGpus")
            max_gpus = int(max_gpus_raw) if isinstance(max_gpus_raw, int) and not isinstance(max_gpus_raw, bool) else 1
            packs_raw = raw.get("packs")
            packs = tuple(str(p) for p in packs_raw) if isinstance(packs_raw, list) else ()
            successor = raw.get("successor")

            info = FamilyInfo(
                id=fid,
                name=fname,
                category=cat,
                arch=arch,
                max_context=int(raw.get("maxContext") or 0),
                inputs=inputs,
                max_gpus=max_gpus,
                experts_in_ram=bool(raw.get("expertsInRam", False)),
                packs=packs,
                pack_url=str(raw.get("pack") or ""),
                guide=str(raw.get("guide") or ""),
                recommend_kv=recommend_kv,
                recommend_context=max(0, recommend_context),
                successor=str(successor) if successor else None,
            )
            self._families.append(info)
            self._by_id[info.id] = info
            self._family_sigs[info.id] = sig
            if best_col is not None:
                self._family_col[info.id] = best_col

        self._profile_sigs: set[tuple[str, int, int]] = set()
        prof_dir = self.root / "data" / "profiles"
        try:
            for p in prof_dir.glob("*.prof"):
                m = _PROF_RE.match(p.name)
                if m:
                    self._profile_sigs.add((m.group("arch"), int(m.group("layers")), int(m.group("experts"))))
        except OSError:
            pass

    def families(self) -> list[FamilyInfo]:
        return list(self._families)

    def get_family(self, family_id: str) -> FamilyInfo | None:
        return self._by_id.get(family_id)

    def families_by_category(self) -> dict[str, list[FamilyInfo]]:
        """Return {"moe": [...], "dense": [...]} preserving catalog order."""
        return {
            "moe": [f for f in self._families if f.category == "moe"],
            "dense": [f for f in self._families if f.category == "dense"],
        }

    def guide_path(self, family_id: str) -> Path | None:
        """Return <root>/docs/models/<guide> if that file exists, else None."""
        fam = self.get_family(family_id)
        if fam is None or not fam.guide:
            return None
        p = self.root / "docs" / "models" / fam.guide
        try:
            return p if p.is_file() else None
        except OSError:
            return None

    def _filename_pack_score(self, fam: FamilyInfo, fname_norm: str, fname_stem_norm: str) -> int:
        if not fname_norm or not fam.packs:
            return 0
        for pack in fam.packs:
            pn = _norm_text(pack)
            stem_n = _norm_text(re.sub(r"\.basalt$", "", pack, flags=re.IGNORECASE))
            if not pn:
                continue
            if fname_norm == pn:
                return 10000
            if stem_n and fname_stem_norm == stem_n:
                return 9500
        return 0

    def match_family(self, meta: ModelMeta, filename: str = "") -> str:
        """Return best official family id, else arch string, else "".

        Scoring hints (highest wins):
        - filename in family.packs (strongest)
        - family.arch == meta.arch and layers/experts match known signature from data/profiles
          (e.g. qwen4exp-40x256.prof -> Qwen4-35B-A3B vs qwen4exp-48x512.prof -> Flash-Next)
        - family.arch == meta.arch and meta.meta_name matches family.id/name tokens
        - fallback to family.arch == meta.arch when unambiguous, else meta.arch itself.
        index.md header row + "Architecture id" row gives display label -> arch mapping.
        """
        fname_base = os.path.basename(str(filename or "")) or os.path.basename(str(meta.path or ""))
        fname_norm = _norm_text(fname_base)
        fname_stem_norm = _norm_text(re.sub(r"\.basalt$", "", fname_base, flags=re.IGNORECASE))
        meta_name_norm = _norm_text(meta.meta_name)

        candidates = [f for f in self._families if not meta.arch or f.arch == meta.arch]
        if not candidates:
            return meta.arch or ""

        scored: list[tuple[int, str, FamilyInfo]] = []
        for fam in candidates:
            score = self._filename_pack_score(fam, fname_norm, fname_stem_norm)
            id_norm = _norm_text(fam.id)
            name_norm = _norm_text(fam.name)

            if meta_name_norm:
                if meta_name_norm in {id_norm, name_norm}:
                    score += 5000
                elif (id_norm and meta_name_norm.startswith(id_norm)) or (name_norm and meta_name_norm.startswith(name_norm)):
                    score += 4000
            if fname_stem_norm and id_norm and id_norm in fname_stem_norm:
                score += 800

            f_layers, f_experts = self._family_sigs.get(fam.id, (None, None))
            has_meta_sig = meta.layers is not None
            sig_matches = False
            sig_contradicts = False
            if has_meta_sig and f_layers is not None:
                if meta.layers == f_layers:
                    if f_experts is not None and meta.experts is not None:
                        if meta.experts == f_experts:
                            sig_matches = True
                        else:
                            sig_contradicts = True
                    elif f_experts is None and meta.experts in (None, 0):
                        sig_matches = True
                    else:
                        score += 300
                else:
                    sig_contradicts = True
            if sig_matches:
                score += 1500
            elif (fam.arch, meta.layers, meta.experts) in self._profile_sigs and meta.layers is not None and meta.experts is not None:
                if f_layers is None or (meta.layers == f_layers and (f_experts is None or f_experts == meta.experts)):
                    score += 1200

            if sig_contradicts:
                score = 0 if score < 10000 else score
            scored.append((score, fam.id, fam))

        scored.sort(key=lambda item: (-item[0], item[1]))
        best_score, _best_id, best_fam = scored[0]
        second_score = scored[1][0] if len(scored) > 1 else -1

        exact_pack = [item for item in scored if self._filename_pack_score(item[2], fname_norm, fname_stem_norm) >= 9000]
        if exact_pack:
            exact_pack.sort(key=lambda item: (-item[0], item[1]))
            return exact_pack[0][1]

        if len(candidates) == 1 and best_score >= 300:
            return best_fam.id
        if best_score >= 800 and best_score > second_score:
            return best_fam.id
        if len(candidates) == 1 and meta.layers is None:
            return candidates[0].id
        return meta.arch or ""

    def _load_disk_cache(self) -> dict[str, dict[str, Any]]:
        if self._disk_cache is not None:
            return self._disk_cache
        self._disk_cache = {}
        if self.cache_path is not None:
            try:
                raw = json.loads(self.cache_path.read_text(encoding="utf-8"))
                if isinstance(raw, dict):
                    entries = raw.get("entries", raw)
                    if isinstance(entries, dict):
                        self._disk_cache = {
                            str(k): v for k, v in entries.items() if isinstance(v, dict)
                        }
            except (OSError, ValueError):
                self._disk_cache = {}
        return self._disk_cache

    def _save_disk_cache(self, entries: dict[str, dict[str, Any]]) -> None:
        if self.cache_path is None:
            return
        try:
            self.cache_path.parent.mkdir(parents=True, exist_ok=True)
            payload = json.dumps({"version": 1, "entries": entries}, indent=2, sort_keys=True)
            self.cache_path.write_text(payload, encoding="utf-8")
        except (OSError, TypeError, ValueError):
            pass

    @staticmethod
    def _meta_from_dict(data: Any) -> ModelMeta | None:
        if not isinstance(data, dict):
            return None
        allowed = {f.name for f in fields(ModelMeta)}
        kwargs = {k: v for k, v in data.items() if k in allowed}
        if not isinstance(kwargs.get("path"), str):
            return None
        try:
            return ModelMeta(**kwargs)
        except TypeError:
            return None

    def inspect_model(self, path: Path | str) -> ModelMeta:
        """read_model_meta + match_family, using optional persistent cache at cache_path.

        Cache key includes resolved path, size_bytes and st_mtime_ns so modified files
        are re-read. Cache file format is arbitrary JSON; tolerate corrupt cache files.
        """
        key = str(Path(path).resolve())
        try:
            st = os.stat(key)
            size_bytes = int(st.st_size)
            mtime_ns = int(st.st_mtime_ns)
        except OSError:
            size_bytes = -1
            mtime_ns = -1

        mem_hit = self._mem_cache.get(key)
        if mem_hit is not None and mem_hit[0] == size_bytes and mem_hit[1] == mtime_ns and size_bytes >= 0:
            return mem_hit[2]

        if mtime_ns >= 0:
            entry = self._load_disk_cache().get(key)
            if entry is not None and entry.get("size_bytes") == size_bytes and entry.get("mtime_ns") == mtime_ns:
                cached = self._meta_from_dict(entry.get("meta"))
                if cached is not None:
                    self._mem_cache[key] = (size_bytes, mtime_ns, cached)
                    return cached

        meta = read_model_meta(key)
        family_id = self.match_family(meta, filename=os.path.basename(key)) if meta.exists and not meta.error else ""
        result = replace(meta, family_id=family_id)
        if size_bytes >= 0:
            self._mem_cache[key] = (size_bytes, mtime_ns, result)
            entries = dict(self._load_disk_cache())
            entries[key] = {
                "size_bytes": size_bytes,
                "mtime_ns": mtime_ns,
                "meta": asdict(result),
            }
            self._disk_cache = entries
            self._save_disk_cache(entries)
        return result

    def default_recipe_overrides(self, family_id: str, arch: str = "") -> dict[str, Any]:
        """Return default per-model overrides: recommend.kv[0] as kv (if any) and max-context
        (recommend.context clamped to >0 and <= max_context when max_context > 0)."""
        fam = self.get_family(family_id)
        if fam is None:
            return {}
        out: dict[str, Any] = {}
        if fam.recommend_kv and fam.recommend_kv[0]:
            out["kv"] = fam.recommend_kv[0]
        ctx = fam.recommend_context
        if ctx > 0:
            if fam.max_context > 0:
                ctx = min(ctx, fam.max_context)
            if ctx > 0:
                out["max-context"] = ctx
        return out

    def expert_profiles(self, arch: str, layers: int | None = None, experts: int | None = None) -> list[Path]:
        """List <root>/data/profiles/<arch>-*.prof files, exact <arch>-<layers>x<experts>.prof first."""
        if not arch:
            return []
        prof_dir = self.root / "data" / "profiles"
        try:
            paths = [p for p in prof_dir.glob(f"{arch}-*.prof") if p.is_file()]
        except OSError:
            return []
        paths.sort(key=lambda p: p.name.lower())
        if layers is not None and experts is not None:
            exact_name = f"{arch}-{layers}x{experts}.prof".lower()
            paths.sort(key=lambda p: (0 if p.name.lower() == exact_name else 1, p.name.lower()))
        return paths

    def scan_model_files(
        self,
        directories: list[Path | str] | tuple[Path | str, ...],
        max_depth: int = 3,
        max_files: int = 500,
    ) -> list[ModelMeta]:
        r"""Recursively find *.basalt files up to max_depth directory levels below roots.

        Skip continuation parts matching r"-\d{2,}\.basalt$" except "-01.basalt".
        Deduplicate resolved paths and sort deterministically (family_id, then path).
        """
        candidates: list[str] = []
        seen: set[str] = set()
        limit = max(0, int(max_files))

        def walk(directory: Path, depth: int) -> None:
            if len(candidates) >= limit:
                return
            try:
                entries = sorted(directory.iterdir(), key=lambda p: p.name.lower())
            except OSError:
                return
            for entry in entries:
                if len(candidates) >= limit:
                    return
                try:
                    is_dir = entry.is_dir()
                except OSError:
                    continue
                if is_dir:
                    name_l = entry.name.lower()
                    if name_l.startswith(".") or name_l in _SKIP_DIR_NAMES:
                        continue
                    if depth < max_depth:
                        walk(entry, depth + 1)
                    continue
                name = entry.name
                if not name.lower().endswith(".basalt"):
                    continue
                if _PART_FILE_RE.search(name) and not name.lower().endswith("-01.basalt"):
                    continue
                try:
                    resolved = str(entry.resolve())
                except OSError:
                    continue
                if resolved in seen:
                    continue
                seen.add(resolved)
                candidates.append(resolved)

        for raw_dir in directories or ():
            if len(candidates) >= limit:
                break
            root_dir = Path(raw_dir)
            try:
                if root_dir.is_dir():
                    walk(root_dir, 0)
            except OSError:
                continue

        results = [self.inspect_model(p) for p in candidates[:limit]]
        results.sort(key=lambda m: (m.family_id, m.path.lower()))
        return results
