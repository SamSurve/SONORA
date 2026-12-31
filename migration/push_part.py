"""SONORA 5-Part Verified Commit & Push Orchestrator (`migration/push_part.py`).

Implements strict, safety-first 5-part delivery orchestration per DEVELOPMENT_RULES.md §10
and docs/roadmap/ROADMAP.md §6:
- Never runs `git add -A`, `git commit -a`, `git reset --hard`, or `git clean`.
- Never stages protected files (`app.py`, `music_fixer.py`, `templates/index.html`,
  `ffmpeg.exe`, `test_probe.txt`) or accesses `SONORA-backup`.
- Read-only / dry-run by default (`plan`, `audit`, `verify`, `prepare`).
- Any mutating Git action (`commit`, `push`) requires explicit `--confirm`, sequential
  order (`1 -> 2 -> 3 -> 4 -> 5`), and passing pytest + Ruff verification.
"""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any

DEFAULT_MANIFEST_PATH = Path(__file__).with_name("parts.json")

FORBIDDEN_PATHS = frozenset(
    {
        "app.py",
        "music_fixer.py",
        "templates/index.html",
        "ffmpeg.exe",
        "test_probe.txt",
        "SONORA-backup",
    }
)


@dataclass(frozen=True)
class PartSpec:
    """Definition of one deliverable part in the 5-part workflow."""

    part: int
    name: str
    commit_message: str
    depends_on: tuple[int, ...]
    files: tuple[str, ...]
    tests: tuple[str, ...]


@dataclass(frozen=True)
class Manifest:
    """Validated 5-part manifest."""

    batch_name: str
    excluded_paths: frozenset[str]
    protected_paths: frozenset[str]
    parts: tuple[PartSpec, ...]
    local_only_paths: frozenset[str] = frozenset()

    def get_part(self, part_num: int) -> PartSpec:
        for p in self.parts:
            if p.part == part_num:
                return p
        raise ValueError(f"Unknown part number {part_num}. Valid parts: 1..{len(self.parts)}.")


def _norm_rel(path_str: str) -> str:
    norm = path_str.replace("\\", "/").strip()
    while norm.startswith("./"):
        norm = norm[2:]
    return norm.lstrip("/")


def _matches_path_or_prefix(path_str: str, candidates: frozenset[str]) -> bool:
    """Returns True if path_str matches any candidate exactly or resides under it."""
    norm = _norm_rel(path_str)
    for candidate in candidates:
        base = candidate.rstrip("/")
        if base and (norm == base or norm.startswith(f"{base}/")):
            return True
    return False


def _unquote_porcelain_path(segment: str) -> str:
    trimmed = segment.strip()
    if len(trimmed) >= 2 and trimmed.startswith('"') and trimmed.endswith('"'):
        trimmed = trimmed[1:-1]
    return _norm_rel(trimmed)


def load_manifest(manifest_path: Path = DEFAULT_MANIFEST_PATH) -> Manifest:
    """Loads and validates the 5-part manifest against protected-file and uniqueness rules."""
    raw: dict[str, Any] = json.loads(manifest_path.read_text(encoding="utf-8"))
    excluded = frozenset(_norm_rel(p) for p in raw.get("excluded_paths", []))
    local_only = frozenset(_norm_rel(p) for p in raw.get("local_only_paths", []))
    protected = frozenset(_norm_rel(p) for p in raw.get("protected_paths", [])) | FORBIDDEN_PATHS

    raw_parts = raw.get("parts")
    if not isinstance(raw_parts, list) or len(raw_parts) != 5:
        raise ValueError("Manifest must define exactly 5 ordered parts.")

    seen_files: dict[str, int] = {}
    parsed_parts: list[PartSpec] = []

    for idx, entry in enumerate(raw_parts, start=1):
        part_num = int(entry["part"])
        if part_num != idx:
            raise ValueError(f"Part numbering must be sequential 1..5 (got {part_num} at {idx}).")

        files = tuple(_norm_rel(f) for f in entry.get("files", []))
        tests = tuple(_norm_rel(t) for t in entry.get("tests", []))
        depends_on = tuple(int(d) for d in entry.get("depends_on", []))
        if not files:
            raise ValueError(f"Part {part_num} must list at least one file.")
        if not tests:
            raise ValueError(f"Part {part_num} must list at least one verification test.")

        for dep in depends_on:
            if dep >= part_num or dep < 1:
                raise ValueError(f"Part {part_num} has invalid dependency {dep}.")

        for f in files:
            if _matches_path_or_prefix(f, protected):
                raise ValueError(f"Protected path '{f}' cannot be included in Part {part_num}.")
            if _matches_path_or_prefix(f, excluded):
                raise ValueError(f"Excluded path '{f}' cannot be included in Part {part_num}.")
            if _matches_path_or_prefix(f, local_only):
                raise ValueError(
                    f"Local-only/deferred path '{f}' cannot be included in Part {part_num}."
                )
            if f in seen_files:
                raise ValueError(
                    f"Duplicate file '{f}' in Part {seen_files[f]} and Part {part_num}."
                )
            seen_files[f] = part_num

        parsed_parts.append(
            PartSpec(
                part=part_num,
                name=str(entry["name"]).strip(),
                commit_message=str(entry["commit_message"]).strip(),
                depends_on=depends_on,
                files=files,
                tests=tests,
            )
        )

    return Manifest(
        batch_name=str(raw.get("batch_name", "SONORA 5-Part Batch")),
        excluded_paths=excluded,
        protected_paths=protected,
        parts=tuple(parsed_parts),
        local_only_paths=local_only,
    )


def _run_cmd(
    args: list[str],
    repo_root: Path,
    check: bool = True,
) -> subprocess.CompletedProcess[str]:
    """Executes a subprocess strictly with shell=False inside repo_root."""
    return subprocess.run(  # noqa: S603
        args,
        cwd=str(repo_root),
        capture_output=True,
        text=True,
        shell=False,
        check=check,
    )


def get_working_tree_paths(repo_root: Path) -> set[str]:
    """Returns normalized paths currently modified or untracked in git status."""
    res = _run_cmd(["git", "status", "--porcelain", "-uall"], repo_root)
    paths: set[str] = set()
    for line in res.stdout.splitlines():
        if not line.strip() or len(line) < 4:
            continue
        raw_path = line[3:].rstrip("\r\n")
        if " -> " in raw_path:
            raw_path = raw_path.split(" -> ", 1)[1]
        paths.add(_unquote_porcelain_path(raw_path))
    return paths


def get_staged_paths(repo_root: Path) -> set[str]:
    """Returns currently staged paths in the Git index."""
    res = _run_cmd(["git", "diff", "--cached", "--name-only"], repo_root)
    return {_norm_rel(line) for line in res.stdout.splitlines() if line.strip()}


def get_part_commit_status(manifest: Manifest, repo_root: Path) -> dict[int, str]:
    """Determines whether each part is committed, partial, or pending based on git status."""
    dirty = get_working_tree_paths(repo_root)
    res = _run_cmd(["git", "log", "-n", "20", "--format=%s"], repo_root, check=False)
    recent_subjects = set(res.stdout.splitlines()) if res.returncode == 0 else set()

    statuses: dict[int, str] = {}
    for p in manifest.parts:
        part_dirty = [f for f in p.files if f in dirty]
        if not part_dirty and p.commit_message in recent_subjects:
            statuses[p.part] = "committed"
        elif len(part_dirty) == len(p.files):
            statuses[p.part] = "pending"
        elif not part_dirty:
            statuses[p.part] = "clean_unrecorded"
        else:
            statuses[p.part] = "partial"
    return statuses


def audit_manifest_against_repo(manifest: Manifest, repo_root: Path) -> dict[str, Any]:
    """Verifies all manifest files exist and all working-tree changes are accounted for."""
    all_assigned = {f for p in manifest.parts for f in p.files}
    missing_on_disk = sorted(f for f in all_assigned if not (repo_root / f).exists())

    dirty = get_working_tree_paths(repo_root)
    ignored = manifest.excluded_paths | manifest.local_only_paths
    unassigned_dirty = sorted(
        f for f in dirty if f not in all_assigned and not _matches_path_or_prefix(f, ignored)
    )
    excluded_present = sorted(f for f in manifest.excluded_paths if (repo_root / f).exists())
    local_only_present = sorted(f for f in manifest.local_only_paths if (repo_root / f).exists())

    return {
        "ok": not missing_on_disk and not unassigned_dirty,
        "assigned_count": len(all_assigned),
        "missing_on_disk": missing_on_disk,
        "unassigned_dirty": unassigned_dirty,
        "excluded_present": excluded_present,
        "local_only_present": local_only_present,
    }


def resolve_python_executable(repo_root: Path) -> str:
    """Prefers repo .venv Python interpreter when available."""
    win_venv = repo_root / ".venv" / "Scripts" / "python.exe"
    if win_venv.exists():
        return str(win_venv)
    posix_venv = repo_root / ".venv" / "bin" / "python"
    if posix_venv.exists():
        return str(posix_venv)
    return sys.executable


def resolve_ruff_executable(repo_root: Path) -> list[str]:
    """Resolves Ruff CLI invocation via .venv or python -m ruff."""
    win_ruff = repo_root / ".venv" / "Scripts" / "ruff.exe"
    if win_ruff.exists():
        return [str(win_ruff)]
    posix_ruff = repo_root / ".venv" / "bin" / "ruff"
    if posix_ruff.exists():
        return [str(posix_ruff)]
    return [resolve_python_executable(repo_root), "-m", "ruff"]


def verify_part(
    manifest: Manifest,
    part_num: int,
    repo_root: Path,
    run_checks: bool = True,
) -> dict[str, Any]:
    """Verifies a single part's files, protected-file safety, Ruff lint, and pytest tests."""
    spec = manifest.get_part(part_num)
    missing_files = [f for f in spec.files if not (repo_root / f).exists()]
    missing_tests = [t for t in spec.tests if not (repo_root / t).exists()]
    if missing_files:
        raise FileNotFoundError(f"Part {part_num} files missing on disk: {missing_files}")
    if missing_tests:
        raise FileNotFoundError(f"Part {part_num} tests missing on disk: {missing_tests}")

    py_files = [f for f in spec.files if f.endswith(".py")]
    python_exe = resolve_python_executable(repo_root)
    ruff_cmd = resolve_ruff_executable(repo_root)

    ruff_ok = True
    ruff_output = "skipped (no Python files in part)"
    pytest_ok = True
    pytest_output = "skipped (dry metadata check)"

    if run_checks:
        if py_files:
            ruff_res = _run_cmd(
                [*ruff_cmd, "check", "--no-cache", *py_files], repo_root, check=False
            )
            ruff_ok = ruff_res.returncode == 0
            ruff_output = (ruff_res.stdout + ruff_res.stderr).strip()

        pytest_res = _run_cmd(
            [python_exe, "-m", "pytest", *spec.tests, "-q", "--tb=short"],
            repo_root,
            check=False,
        )
        pytest_ok = pytest_res.returncode == 0
        pytest_output = (pytest_res.stdout + pytest_res.stderr).strip()

    return {
        "part": spec.part,
        "name": spec.name,
        "ok": ruff_ok and pytest_ok,
        "file_count": len(spec.files),
        "test_count": len(spec.tests),
        "ruff_ok": ruff_ok,
        "ruff_output": ruff_output,
        "pytest_ok": pytest_ok,
        "pytest_output": pytest_output,
    }


def build_prepare_commands(spec: PartSpec) -> list[list[str]]:
    """Constructs explicit, non-wildcard git add and commit commands for a part."""
    return [
        ["git", "add", "--", *spec.files],
        ["git", "commit", "-m", spec.commit_message],
    ]


def stage_part(
    manifest: Manifest,
    part_num: int,
    repo_root: Path,
    confirm: bool = False,
) -> dict[str, Any]:
    """Stages only the explicit files for a verified part without committing."""
    if not confirm:
        raise PermissionError("Refusing mutating git add without explicit --confirm flag.")

    spec = manifest.get_part(part_num)
    expected = set(spec.files)
    pre_staged = get_staged_paths(repo_root)
    unexpected_pre = pre_staged - expected
    if unexpected_pre:
        raise RuntimeError(
            f"Git index already has unrelated staged files: {sorted(unexpected_pre)}"
        )

    statuses = get_part_commit_status(manifest, repo_root)
    for dep in spec.depends_on:
        if statuses.get(dep) != "committed":
            raise RuntimeError(
                f"Part {part_num} cannot be staged before dependency Part {dep} "
                f"(status: {statuses.get(dep)})."
            )

    verification = verify_part(manifest, part_num, repo_root, run_checks=True)
    if not verification["ok"]:
        raise RuntimeError(f"Part {part_num} failed verification checks; aborting stage.")

    _run_cmd(["git", "add", "--", *spec.files], repo_root)
    actual_staged = get_staged_paths(repo_root)
    unexpected = actual_staged - expected
    if unexpected:
        _run_cmd(["git", "reset", "HEAD", "--", *unexpected], repo_root, check=False)
        raise RuntimeError(f"Unexpected staged files detected and unstaged: {sorted(unexpected)}")

    if not actual_staged:
        raise RuntimeError(f"No changes staged for Part {part_num}; nothing to stage.")

    return {
        "staged": True,
        "part": part_num,
        "staged_files": sorted(actual_staged),
    }


def execute_part_commit(
    manifest: Manifest,
    part_num: int,
    repo_root: Path,
    confirm: bool = False,
) -> dict[str, Any]:
    """Commits a single part strictly sequentially when explicitly confirmed and verified."""
    if not confirm:
        raise PermissionError("Refusing mutating git commit without explicit --confirm flag.")

    spec = manifest.get_part(part_num)
    expected = set(spec.files)
    pre_staged = get_staged_paths(repo_root)
    unexpected_pre = pre_staged - expected
    if unexpected_pre:
        raise RuntimeError(
            f"Git index has unexpected staged files; refusing commit: {sorted(unexpected_pre)}"
        )

    statuses = get_part_commit_status(manifest, repo_root)
    for dep in spec.depends_on:
        if statuses.get(dep) != "committed":
            raise RuntimeError(
                f"Part {part_num} cannot be committed before dependency Part {dep} "
                f"(status: {statuses.get(dep)})."
            )

    verification = verify_part(manifest, part_num, repo_root, run_checks=True)
    if not verification["ok"]:
        raise RuntimeError(f"Part {part_num} failed verification checks; aborting commit.")

    _run_cmd(["git", "add", "--", *spec.files], repo_root)
    actual_staged = get_staged_paths(repo_root)
    unexpected = actual_staged - expected
    if unexpected:
        _run_cmd(["git", "reset", "HEAD", "--", *unexpected], repo_root, check=False)
        raise RuntimeError(f"Unexpected staged files detected and unstaged: {sorted(unexpected)}")

    if not actual_staged:
        raise RuntimeError(f"No changes staged for Part {part_num}; nothing to commit.")

    commit_res = _run_cmd(["git", "commit", "-m", spec.commit_message], repo_root)
    return {
        "committed": True,
        "part": part_num,
        "staged_count": len(actual_staged),
        "stdout": commit_res.stdout.strip(),
    }


def execute_push(
    manifest: Manifest,
    repo_root: Path,
    remote: str = "origin",
    branch: str = "master",
    confirm: bool = False,
    part_num: int | None = None,
) -> dict[str, Any]:
    """Pushes committed batch (or explicitly approved single part 1..N) to remote."""
    if not confirm:
        raise PermissionError("Refusing git push without explicit --confirm flag.")

    if get_staged_paths(repo_root):
        raise RuntimeError("Refusing push while Git index has staged uncommitted changes.")

    audit = audit_manifest_against_repo(manifest, repo_root)
    if not audit["ok"]:
        raise RuntimeError(f"Manifest audit failed before push: {audit}")

    statuses = get_part_commit_status(manifest, repo_root)
    if part_num is not None:
        manifest.get_part(part_num)
        missing_prior = {
            p: statuses[p] for p in range(1, part_num + 1) if statuses.get(p) != "committed"
        }
        if missing_prior:
            raise RuntimeError(
                f"Refusing single-part push for Part {part_num}; prior/target parts incomplete: "
                f"{missing_prior}"
            )
        ver = verify_part(manifest, part_num, repo_root, run_checks=True)
        if not ver["ok"]:
            raise RuntimeError(f"Part {part_num} verification failed before push.")
    else:
        incomplete = {p: st for p, st in statuses.items() if st != "committed"}
        if incomplete:
            raise RuntimeError(
                f"Refusing push: all 5 parts must be committed first (incomplete: {incomplete})."
            )

        python_exe = resolve_python_executable(repo_root)
        ruff_cmd = resolve_ruff_executable(repo_root)

        ruff_res = _run_cmd(
            [*ruff_cmd, "check", "--no-cache", "app/", "tests/", "migration/"],
            repo_root,
            check=False,
        )
        if ruff_res.returncode != 0:
            raise RuntimeError(
                f"Ruff check failed before push:\n{ruff_res.stdout}{ruff_res.stderr}"
            )

        pytest_res = _run_cmd(
            [python_exe, "-m", "pytest", "-q", "--tb=short"], repo_root, check=False
        )
        if pytest_res.returncode != 0:
            raise RuntimeError(f"Full pytest suite failed before push:\n{pytest_res.stdout}")

    push_res = _run_cmd(["git", "push", remote, branch], repo_root)
    return {
        "pushed": True,
        "part": part_num,
        "remote": remote,
        "branch": branch,
        "stdout": (push_res.stdout + push_res.stderr).strip(),
    }


def _parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="SONORA 5-part commit and push orchestrator.")
    parser.add_argument(
        "--manifest",
        type=Path,
        default=DEFAULT_MANIFEST_PATH,
        help="Path to 5-part JSON manifest.",
    )
    parser.add_argument(
        "--repo-root",
        type=Path,
        default=Path.cwd(),
        help="Repository root directory.",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    sub.add_parser("plan", help="Show the 5-part breakdown and audit manifest coverage.")

    verify_p = sub.add_parser("verify", help="Verify one part or all 5 parts (pytest + Ruff).")
    verify_grp = verify_p.add_mutually_exclusive_group(required=True)
    verify_grp.add_argument("--part", type=int, choices=range(1, 6))
    verify_grp.add_argument("--all", action="store_true")

    prep_p = sub.add_parser(
        "prepare", help="Verify and print exact dry-run git commands for a part."
    )
    prep_p.add_argument("--part", type=int, choices=range(1, 6), required=True)
    prep_p.add_argument("--skip-checks", action="store_true")

    stage_p = sub.add_parser("stage", help="Stage only one part's explicit files for review.")
    stage_p.add_argument("--part", type=int, choices=range(1, 6), required=True)
    stage_p.add_argument("--confirm", action="store_true")

    commit_p = sub.add_parser("commit", help="Stage and commit one part sequentially.")
    commit_p.add_argument("--part", type=int, choices=range(1, 6), required=True)
    commit_p.add_argument("--confirm", action="store_true")

    push_p = sub.add_parser("push", help="Push verified 5-part batch (or --part N) to remote.")
    push_p.add_argument("--part", type=int, choices=range(1, 6), default=None)
    push_p.add_argument("--remote", default="origin")
    push_p.add_argument("--branch", default="master")
    push_p.add_argument("--confirm", action="store_true")

    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = _parse_args(argv)
    repo_root = args.repo_root.resolve()
    manifest = load_manifest(args.manifest.resolve())

    if args.command == "plan":
        audit = audit_manifest_against_repo(manifest, repo_root)
        statuses = get_part_commit_status(manifest, repo_root)
        summary = {"batch": manifest.batch_name, "audit": audit, "statuses": statuses}
        print(json.dumps(summary, indent=2))
        return 0 if audit["ok"] else 1

    if args.command == "verify":
        targets = [p.part for p in manifest.parts] if args.all else [args.part]
        results = [verify_part(manifest, p, repo_root, run_checks=True) for p in targets]
        print(json.dumps(results, indent=2))
        return 0 if all(r["ok"] for r in results) else 1

    if args.command == "prepare":
        spec = manifest.get_part(args.part)
        statuses = get_part_commit_status(manifest, repo_root)
        ver = verify_part(manifest, args.part, repo_root, run_checks=not args.skip_checks)
        cmds = [" ".join(c) for c in build_prepare_commands(spec)]
        print(
            json.dumps(
                {
                    "part": spec.part,
                    "name": spec.name,
                    "status": statuses[spec.part],
                    "depends_on": list(spec.depends_on),
                    "verification": ver,
                    "dry_run_commands": cmds,
                },
                indent=2,
            )
        )
        return 0 if ver["ok"] else 1

    if args.command == "stage":
        res = stage_part(manifest, args.part, repo_root, confirm=args.confirm)
        print(json.dumps(res, indent=2))
        return 0

    if args.command == "commit":
        res = execute_part_commit(manifest, args.part, repo_root, confirm=args.confirm)
        print(json.dumps(res, indent=2))
        return 0

    if args.command == "push":
        res = execute_push(
            manifest,
            repo_root,
            remote=args.remote,
            branch=args.branch,
            confirm=args.confirm,
            part_num=args.part,
        )
        print(json.dumps(res, indent=2))
        return 0

    return 2


if __name__ == "__main__":
    raise SystemExit(main())
