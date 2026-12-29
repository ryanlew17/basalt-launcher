# Release policy and release manifest

Basalt Launcher's release conventions deliberately mirror Basalt's own release conventions
(`jesdga95/basalt`, adapted from Basalt's `docs/release-manifest.md`, `tools/package_release.py`,
`tools/release_manifest.py`, and `.github/workflows/release.yml`).

## 1. Versioning policy (tracks Basalt for every release)

- Every Basalt Launcher release version **matches a Basalt release version**. Future releases
  always follow Basalt's release tags.
- All three version locations and the git tag must agree for version `X.Y.Z` with tag `vX.Y.Z`:
  - `pyproject.toml` -> `[project].version = "X.Y.Z"`
  - `src/basalt_launcher/__init__.py` -> `__version__ = "X.Y.Z"`
  - Annotated git tag `vX.Y.Z` on the release commit, pushed to `origin`
  - GitHub Release tag `vX.Y.Z` and release title `Basalt Launcher X.Y.Z` (mirrors Basalt's
    `Basalt X.Y.Z` title style).
- Platform set also tracks Basalt's supported OS/GPU targets: Windows x64, Windows Arm64,
  Linux x64, and Linux Arm64 (NVIDIA Blackwell GPUs). macOS is not a target because Basalt
  itself does not support macOS - never add macOS release assets.
- Target commit of the tag is normally `main` (a single release commit that bumps the version).
  `tools/package_release.py` refuses to build if `--tag` disagrees with `pyproject.toml` or
  `__init__.py`, and `tests/test_release_tools.py` checks that the two version fields stay equal.

## 2. Release assets (mirrors Basalt's asset set)

Each GitHub Release carries **five assets**, matching Basalt's four-platform + manifest layout:

- `basalt-launcher-vX.Y.Z-linux-arm64.tar.gz` (`platform`: `linux-arm64`)
- `basalt-launcher-vX.Y.Z-linux-x64.tar.gz` (`platform`: `linux-x64`)
- `basalt-launcher-vX.Y.Z-windows-arm64.zip` (`platform`: `windows-arm64`)
- `basalt-launcher-vX.Y.Z-windows-x64.zip` (`platform`: `windows-x64`)
- `release.json` (JSON manifest listing the four archives)

Unlike Basalt, launcher archives hold **Basalt Launcher only** (a pure-Python TUI + CLI client),
not the Basalt engine. Users still need a Basalt installation (matching version `X.Y.Z` from
`https://github.com/jesdga95/basalt/releases/tag/vX.Y.Z`). Archive names start with
`basalt-launcher-` so they cannot be confused with Basalt's engine archives (`basalt-vX.Y.Z-...`).

### Archive contents

Like Basalt's archives (`tools/package_release.py`), each archive contains **one top-level
folder** named after the archive stem (`basalt-launcher-vX.Y.Z-<platform>/`) and packs source
plus `pyproject.toml` and `uv.lock`, **not** a Python environment:

- Root files: `pyproject.toml`, `uv.lock`, `LICENSE`, `THIRD_PARTY_LICENSES`, `README.md`,
  `basalt-launcher.bat`, `basalt-launcher.sh` (`.sh` mode `0755` in tarballs and executable in zip external attrs).
- Trees: `src/basalt_launcher/` (all package `.py` and `styles.tcss`) and `docs/`.
- Excluded: `.venv/`, `data/` (user runtime data/profiles), `.git/`, `tests/`, `AGENTS.md`,
  `__pycache__/`, `.pytest_cache/`, `*.pyc`, build directories.
- Tarballs set `uid=gid=0`, `uname=gname="root"`, mode `0755` for `.sh` scripts and `0644` for all
  other files (same settings as Basalt's `package_release.py`). Zip uses `ZIP_DEFLATED`.

User install flow from a release archive (same pattern as Basalt's `docs/platforms.md`):

```sh
# Linux: extract basalt-launcher-vX.Y.Z-linux-x64.tar.gz
cd basalt-launcher-vX.Y.Z-linux-x64
uv sync
./basalt-launcher.sh --root /path/to/basalt
# or: uv run basalt-launcher --root /path/to/basalt
```

On Windows unzip `basalt-launcher-vX.Y.Z-windows-x64.zip`, run `uv sync` inside the extracted
folder once (optional, since `uv run` also syncs on first run), then double-click
`basalt-launcher.bat` or run `uv run basalt-launcher`.

## 3. `release.json` format (schema 1 core)

```json
{
  "schema": 1,
  "version": "0.12.0",
  "tag": "v0.12.0",
  "commit": "<40 hex digits>",
  "assets": [
    {
      "name": "basalt-launcher-v0.12.0-linux-arm64.tar.gz",
      "platform": "linux-arm64",
      "size": 12345,
      "sha256": "<64 hex digits>"
    }
  ]
}
```

- `schema` is `1` (same integer as Basalt's manifest schema).
- `version`, `tag`, `commit` identify the release; `commit` is the full 40-hex commit SHA that
  tag `vX.Y.Z` points to (the release commit, not necessarily Basalt's commit).
- `assets` has one entry per platform archive, sorted alphabetically by `name` (`release.json`
  itself is never listed). `size` is in bytes, `sha256` is lowercase hex of the file content.
- Differences from Basalt's manifest, intentional and documented:
  - No `min_driver` or `cuda_version`: those describe Basalt's CUDA engine builds. The launcher
    is pure Python and GPU-driver/CUDA-independent (it talks to Basalt over HTTP/SSE).
  - No `release.json.minisig` asset is published. Basalt signs `release.json` with its private
    `BASALT_SIGN_KEY` minisign key; Basalt Launcher never forges or reuses Basalt's key. The
    `.minisig` name is reserved in `tools/release_manifest.py` exclusions in case launcher-owned
    minisign signing is added later with its own pinned public key.

### Integrity verification

Two independent integrity checks are available on every release:

1. Verify each downloaded archive's SHA-256 against `release.json` (`size` and `sha256`).
2. GitHub natively computes a `sha256:<hex>` `digest` field on every uploaded release asset.
   Compare `digest` from `gh api repos/<owner>/<repo>/releases/tags/<tag>` with the manifest.

```sh
# Compare manifest entries against GitHub's uploaded asset digests:
gh api repos/ryanlew17/basalt-launcher/releases/tags/v0.12.0 --jq '.assets[] | {name, digest}'
# And locally check archive hashes:
sha256sum basalt-launcher-v0.12.0-linux-x64.tar.gz   # Windows PowerShell: Get-FileHash <file> -Algorithm SHA256
```

### Scope reminder: routine `main` pushes

Pushing commits to `main` for review or everyday use (for example after bumping `pyproject.toml` to
track a new Basalt release) is separate from publishing a release. Do not create or push a tag `vX.Y.Z`,
and do not run `gh release create`, until a release is explicitly requested.

## 4. Repeatable release runbook

Follow this exact sequence for every release (`X.Y.Z` is the Basalt version being matched).
The draft-first publish order mirrors Basalt's workflow so nobody sees a release without assets.

### Step 0: Preconditions

- Working tree on `main` is clean and synced with `origin/main` (`git status --short`, `git fetch origin`).
- `gh auth status` succeeds and authenticated account has push rights to `ryanlew17/basalt-launcher`.
- The matching Basalt tag `vX.Y.Z` exists:
  `gh release view vX.Y.Z --repo jesdga95/basalt --json tagName`
  To auto-find the latest Basalt release tag:
  `gh release list --repo jesdga95/basalt --limit 1 --json tagName --jq '.[0].tagName'`

### Step 1: Align version and tests

1. Set `version = "X.Y.Z"` in `pyproject.toml` and `__version__ = "X.Y.Z"` in
   `src/basalt_launcher/__init__.py`, then refresh the lockfile's self-package entry with
   `uv lock` (use `uv lock --offline` on an offline machine) and verify `uv lock --check` passes.
   `tests/test_release_tools.py` checks `pyproject.toml`, `__init__.py`, and `uv.lock` all match.
2. Run tests (ASCII hygiene and release tool tests included):
   `UV_PYTHON_DOWNLOADS=never uv run --no-sync pytest -o addopts="" -q`
   (Optionally set `BASALT_TEST_ROOT`, `BASALT_TEST_QWEN_MODEL`, `BASALT_TEST_MUSE_MODEL` to run
   real-file integration tests too.)
3. Verify pure ASCII and clean diff: `git diff --check`.

### Step 2: Commit, push commit, and push tag

```sh
git add -A
git commit -m "chore(release): bump version to X.Y.Z aligned with Basalt vX.Y.Z"
git push origin main
git tag -a vX.Y.Z -m "Basalt Launcher vX.Y.Z"
git push origin vX.Y.Z
RELEASE_COMMIT=$(git rev-parse HEAD)
```

### Step 3: Build the four archives and manifest

Build into a clean `dist/` folder (wipe old `dist/` first so stale files never enter the manifest):

```sh
rm -rf dist
for p in linux-arm64 linux-x64 windows-arm64 windows-x64; do
    UV_PYTHON_DOWNLOADS=never uv run --no-sync python tools/package_release.py --tag "vX.Y.Z" --platform "$p" --out dist
done
UV_PYTHON_DOWNLOADS=never uv run --no-sync python tools/release_manifest.py --tag "vX.Y.Z" --commit "$RELEASE_COMMIT" --assets dist --out dist/release.json
cat dist/release.json
```

Also run `uv build` as a Python package build sanity check (`uv build --offline`); the wheel and
sdist in `dist/` are build checks only - **delete or move wheel/sdist out of `dist/` before
uploading**, or upload only the five explicit Basalt-style files listed below so the release
asset set stays identical to Basalt's convention. Simplest: run `uv build` before building the
four archives into `dist/`, then remove `dist/` and build the four archives fresh.

### Step 4: Write notes, create draft release, upload, publish

Release notes style mirrors Basalt's `vX.Y.Z` body structure: short summary paragraph, date and
`main`/tag info with links to Basalt's release and docs, launcher `## Highlights` section, and an
`## Aligned Basalt vX.Y.Z notes` summary section with link to Basalt's full release notes.
Write notes to a temporary Markdown file outside the repo (or `notes.md` deleted afterwards) and
keep it pure ASCII.

```sh
# Use explicit file list (never a wildcard that might pick up build files)
gh release create "vX.Y.Z" --repo ryanlew17/basalt-launcher --target "$RELEASE_COMMIT" --title "Basalt Launcher X.Y.Z" --notes-file notes.md --draft
gh release upload "vX.Y.Z" --repo ryanlew17/basalt-launcher \
    dist/basalt-launcher-vX.Y.Z-linux-arm64.tar.gz \
    dist/basalt-launcher-vX.Y.Z-linux-x64.tar.gz \
    dist/basalt-launcher-vX.Y.Z-windows-arm64.zip \
    dist/basalt-launcher-vX.Y.Z-windows-x64.zip \
    dist/release.json
gh release edit "vX.Y.Z" --repo ryanlew17/basalt-launcher --draft=false
```

### Step 5: Verify published release and clean up

- `gh release view vX.Y.Z --repo ryanlew17/basalt-launcher --json tagName,name,isDraft,assets` shows
  `isDraft: false`, `tagName: "vX.Y.Z"`, `name: "Basalt Launcher X.Y.Z"`, and exactly 5 assets
  all with `state == "uploaded"`.
- Download `release.json` to a temp folder and verify its `sha256` and `size` values match both
  local archives and GitHub's reported asset `digest` values.
- Remove temporary notes files, temp reference downloads, and `dist/` build artifacts so
  `git status --short --ignored` shows only `.venv/` and `data/` ignored.
