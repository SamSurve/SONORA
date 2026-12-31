"""Tests for the 5-part commit and push orchestrator (`migration/push_part.py`).

Verifies manifest completeness, protected-file exclusions, zero duplicate assignments,
dry-run prepare output, sequential commit guardrails, and batch push gates without
performing real destructive Git operations or modifying protected repository assets.
"""

from __future__ import annotations

import json
from pathlib import Path
from unittest.mock import patch

import pytest

from migration.push_part import (
    DEFAULT_MANIFEST_PATH,
    audit_manifest_against_repo,
    build_prepare_commands,
    execute_part_commit,
    execute_push,
    get_working_tree_paths,
    load_manifest,
    stage_part,
    verify_part,
)

REPO_ROOT = Path(__file__).resolve().parent.parent


class TestPushPartManifest:
    """Verifies the real repository 5-part manifest covers all changes safely."""

    def test_manifest_has_five_sequential_parts_and_no_protected_files(self) -> None:
        manifest = load_manifest(DEFAULT_MANIFEST_PATH)
        assert [p.part for p in manifest.parts] == [1, 2, 3, 4, 5]

        all_files = [f for p in manifest.parts for f in p.files]
        assert len(all_files) == len(set(all_files))
        for forbidden in (
            "app.py",
            "music_fixer.py",
            "templates/index.html",
            "ffmpeg.exe",
            "test_probe.txt",
            "SONORA-backup",
            "t, hashlib, pathlib, re, subprocess, sys",
            "SONORA_MASTER_FORENSIC_AUDIT.md",
        ):
            assert forbidden not in all_files
        assert "SONORA_MASTER_FORENSIC_AUDIT.md" in manifest.excluded_paths
        assert "docker-entrypoint.sh" in manifest.local_only_paths
        assert "DEVELOPMENT_RULES.md" in manifest.local_only_paths

    def test_manifest_rejects_protected_file_and_duplicate(self, tmp_path: Path) -> None:
        raw = json.loads(DEFAULT_MANIFEST_PATH.read_text(encoding="utf-8"))
        raw["parts"][0]["files"].append("test_probe.txt")
        bad_manifest = tmp_path / "bad_parts.json"
        bad_manifest.write_text(json.dumps(raw), encoding="utf-8")

        with pytest.raises(ValueError, match="Protected path"):
            load_manifest(bad_manifest)

        raw = json.loads(DEFAULT_MANIFEST_PATH.read_text(encoding="utf-8"))
        raw["parts"][1]["files"].append(raw["parts"][0]["files"][0])
        dup_manifest = tmp_path / "dup_parts.json"
        dup_manifest.write_text(json.dumps(raw), encoding="utf-8")

        with pytest.raises(ValueError, match="Duplicate file"):
            load_manifest(dup_manifest)

    def test_manifest_accounts_for_every_working_tree_file_without_orphans(self) -> None:
        manifest = load_manifest(DEFAULT_MANIFEST_PATH)
        audit = audit_manifest_against_repo(manifest, REPO_ROOT)
        assert audit["missing_on_disk"] == []
        assert audit["unassigned_dirty"] == []
        assert audit["ok"] is True

    def test_manifest_rejects_excluded_path_and_prefix_in_part_files(self, tmp_path: Path) -> None:
        raw = json.loads(DEFAULT_MANIFEST_PATH.read_text(encoding="utf-8"))
        raw["parts"][4]["files"].append("SONORA_MASTER_FORENSIC_AUDIT.md")
        bad_manifest = tmp_path / "excluded_file_parts.json"
        bad_manifest.write_text(json.dumps(raw), encoding="utf-8")

        with pytest.raises(ValueError, match="Excluded path"):
            load_manifest(bad_manifest)

        raw = json.loads(DEFAULT_MANIFEST_PATH.read_text(encoding="utf-8"))
        raw["excluded_paths"].append("scratch")
        raw["parts"][4]["files"].append("scratch/temp.py")
        prefix_manifest = tmp_path / "excluded_prefix_parts.json"
        prefix_manifest.write_text(json.dumps(raw), encoding="utf-8")

        with pytest.raises(ValueError, match="Excluded path"):
            load_manifest(prefix_manifest)

    def test_audit_excludes_configured_paths_without_hiding_real_orphans(
        self, tmp_path: Path
    ) -> None:
        manifest = load_manifest(DEFAULT_MANIFEST_PATH)
        dirty_paths = {
            "SONORA_MASTER_FORENSIC_AUDIT.md",
            "test_probe.txt",
            "app/untracked_feature.py",
        }
        with patch("migration.push_part.get_working_tree_paths", return_value=dirty_paths):
            audit = audit_manifest_against_repo(manifest, REPO_ROOT)

        assert audit["ok"] is False
        assert audit["unassigned_dirty"] == ["app/untracked_feature.py"]
        expected_excluded = sorted(p for p in manifest.excluded_paths if (REPO_ROOT / p).exists())
        assert audit["excluded_present"] == expected_excluded

    def test_audit_checkout_safe_excluded_present_and_deferred_local_only_paths(
        self, tmp_path: Path
    ) -> None:
        """excluded_present/local_only_present reflect real disk presence in any checkout."""
        manifest = load_manifest(DEFAULT_MANIFEST_PATH)
        for p in manifest.parts:
            for f in (*p.files, *p.tests):
                target = tmp_path / f
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_text("ok\n", encoding="utf-8")

        # Only one excluded file and one local-only file exist on disk (like a clean checkout)
        (tmp_path / "test_probe.txt").write_text("probe\n", encoding="utf-8")
        (tmp_path / "docker-entrypoint.sh").write_text("#!/bin/sh\n", encoding="utf-8")

        simulated_dirty = {
            "test_probe.txt",
            "SONORA_MASTER_FORENSIC_AUDIT.md",
            "docker-entrypoint.sh",
            "DEVELOPMENT_RULES.md",
        }
        with patch("migration.push_part.get_working_tree_paths", return_value=simulated_dirty):
            clean_audit = audit_manifest_against_repo(manifest, tmp_path)

        assert clean_audit["ok"] is True
        assert clean_audit["missing_on_disk"] == []
        assert clean_audit["unassigned_dirty"] == []
        assert clean_audit["excluded_present"] == ["test_probe.txt"]
        assert clean_audit["local_only_present"] == ["docker-entrypoint.sh"]

        # Unlisted file in clean checkout still fails orphan detection
        with patch(
            "migration.push_part.get_working_tree_paths",
            return_value=simulated_dirty | {"app/orphan.py"},
        ):
            orphan_audit = audit_manifest_against_repo(manifest, tmp_path)

        assert orphan_audit["ok"] is False
        assert orphan_audit["unassigned_dirty"] == ["app/orphan.py"]

    def test_manifest_rejects_local_only_path_in_part_files(self, tmp_path: Path) -> None:
        """Deferred/local-only files cannot silently re-enter required part deliverables."""
        raw = json.loads(DEFAULT_MANIFEST_PATH.read_text(encoding="utf-8"))
        raw["parts"][3]["files"].append("docker-entrypoint.sh")
        bad_manifest = tmp_path / "local_only_in_part.json"
        bad_manifest.write_text(json.dumps(raw), encoding="utf-8")

        with pytest.raises(ValueError, match="Local-only/deferred path"):
            load_manifest(bad_manifest)

    def test_get_working_tree_paths_parses_renames_and_quoted_entries(
        self, tmp_path: Path
    ) -> None:
        porcelain = "\n".join(
            [
                " M migration/parts.json",
                '?? "t, hashlib, pathlib, re, subprocess, sys"',
                'R  "old name.txt" -> "new name.txt"',
                "R  docs/old.md -> docs/new.md",
            ]
        )

        class _Proc:
            returncode = 0
            stdout = porcelain
            stderr = ""

        with patch("migration.push_part._run_cmd", return_value=_Proc()):
            paths = get_working_tree_paths(tmp_path)

        assert paths == {
            "migration/parts.json",
            "t, hashlib, pathlib, re, subprocess, sys",
            "new name.txt",
            "docs/new.md",
        }


class TestPushPartExecutionGuardrails:
    """Verifies prepare, verify, commit, and push guardrails."""

    def test_build_prepare_commands_never_uses_git_add_all(self) -> None:
        manifest = load_manifest(DEFAULT_MANIFEST_PATH)
        for part in manifest.parts:
            cmds = build_prepare_commands(part)
            add_cmd, commit_cmd = cmds
            assert add_cmd[:3] == ["git", "add", "--"]
            assert "-A" not in add_cmd
            assert "." not in add_cmd
            assert commit_cmd[:2] == ["git", "commit"]
            assert "-a" not in commit_cmd

    def test_verify_part_metadata_mode_validates_all_five_parts(self) -> None:
        manifest = load_manifest(DEFAULT_MANIFEST_PATH)
        for part in manifest.parts:
            res = verify_part(manifest, part.part, REPO_ROOT, run_checks=False)
            assert res["ok"] is True
            assert res["file_count"] == len(part.files)
            assert res["test_count"] == len(part.tests)

    def test_commit_and_push_refuse_without_confirm_flag(self) -> None:
        manifest = load_manifest(DEFAULT_MANIFEST_PATH)
        with pytest.raises(PermissionError, match="--confirm"):
            execute_part_commit(manifest, 1, REPO_ROOT, confirm=False)
        with pytest.raises(PermissionError, match="--confirm"):
            execute_push(manifest, REPO_ROOT, confirm=False)

    def test_commit_blocks_out_of_order_part_execution(self) -> None:
        manifest = load_manifest(DEFAULT_MANIFEST_PATH)
        with (
            patch("migration.push_part.get_staged_paths", return_value=set()),
            patch(
                "migration.push_part.get_part_commit_status",
                return_value={1: "pending", 2: "pending", 3: "pending", 4: "pending", 5: "pending"},
            ),
        ):
            with pytest.raises(RuntimeError, match="before dependency Part 1"):
                execute_part_commit(manifest, 2, REPO_ROOT, confirm=True)

    def test_push_blocks_when_any_part_not_committed(self) -> None:
        manifest = load_manifest(DEFAULT_MANIFEST_PATH)
        with (
            patch("migration.push_part.get_staged_paths", return_value=set()),
            patch(
                "migration.push_part.audit_manifest_against_repo",
                return_value={"ok": True, "missing_on_disk": [], "unassigned_dirty": []},
            ),
            patch(
                "migration.push_part.get_part_commit_status",
                return_value={
                    1: "committed",
                    2: "committed",
                    3: "committed",
                    4: "committed",
                    5: "pending",
                },
            ),
        ):
            with pytest.raises(RuntimeError, match="all 5 parts must be committed"):
                execute_push(manifest, REPO_ROOT, confirm=True)

    def test_stage_part_refuses_without_confirm_and_rejects_unrelated_staged(self) -> None:
        manifest = load_manifest(DEFAULT_MANIFEST_PATH)
        with pytest.raises(PermissionError, match="--confirm"):
            stage_part(manifest, 1, REPO_ROOT, confirm=False)

        with patch("migration.push_part.get_staged_paths", return_value={"app/main.py"}):
            with pytest.raises(RuntimeError, match="unrelated staged files"):
                stage_part(manifest, 1, REPO_ROOT, confirm=True)

    def test_single_part_push_validates_target_part_and_blocks_if_uncommitted(self) -> None:
        manifest = load_manifest(DEFAULT_MANIFEST_PATH)
        with (
            patch("migration.push_part.get_staged_paths", return_value=set()),
            patch(
                "migration.push_part.audit_manifest_against_repo",
                return_value={"ok": True, "missing_on_disk": [], "unassigned_dirty": []},
            ),
            patch(
                "migration.push_part.get_part_commit_status",
                return_value={
                    1: "pending",
                    2: "pending",
                    3: "pending",
                    4: "pending",
                    5: "pending",
                },
            ),
        ):
            with pytest.raises(RuntimeError, match="prior/target parts incomplete"):
                execute_push(manifest, REPO_ROOT, confirm=True, part_num=1)
