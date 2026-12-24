"""Official Basalt model catalog and .basalt metadata inspection. Implemented by Agent A1."""

from __future__ import annotations

from pathlib import Path

from basalt_launcher.types import FamilyInfo, ModelMeta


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
    raise NotImplementedError


class ModelFamilyCatalog:
    """Loads <root>/docs/models/models.json and <root>/docs/models/index.md."""

    def __init__(self, basalt_root: Path | str, cache_path: Path | None = None) -> None:
        self.root = Path(basalt_root)

    def families(self) -> list[FamilyInfo]:
        raise NotImplementedError

    def get_family(self, family_id: str) -> FamilyInfo | None:
        raise NotImplementedError

    def families_by_category(self) -> dict[str, list[FamilyInfo]]:
        """Return {"moe": [...], "dense": [...]} preserving catalog order."""
        raise NotImplementedError

    def guide_path(self, family_id: str) -> Path | None:
        """Return <root>/docs/models/<guide> if that file exists, else None."""
        raise NotImplementedError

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
        raise NotImplementedError

    def inspect_model(self, path: Path | str) -> ModelMeta:
        """read_model_meta + match_family, using optional persistent cache at cache_path.

        Cache key includes resolved path, size_bytes and st_mtime_ns so modified files
        are re-read. Cache file format is arbitrary JSON; tolerate corrupt cache files.
        """
        raise NotImplementedError

    def default_recipe_overrides(self, family_id: str, arch: str = "") -> dict[str, Any]:
        """Return default per-model overrides: recommend.kv[0] as kv (if any) and max-context
        (recommend.context clamped to >0 and <= max_context when max_context > 0)."""
        raise NotImplementedError

    def expert_profiles(self, arch: str, layers: int | None = None, experts: int | None = None) -> list[Path]:
        """List <root>/data/profiles/<arch>-*.prof files, exact <arch>-<layers>x<experts>.prof first."""
        raise NotImplementedError

    def scan_model_files(
        self,
        directories: list[Path | str] | tuple[Path | str, ...],
        max_depth: int = 3,
        max_files: int = 500,
    ) -> list[ModelMeta]:
        """Recursively find *.basalt files up to max_depth directory levels below roots.

        Skip continuation parts matching r"-\\d{2,}\\.basalt$" except "-01.basalt".
        Deduplicate resolved paths and sort deterministically (family_id, then path).
        """
        raise NotImplementedError
