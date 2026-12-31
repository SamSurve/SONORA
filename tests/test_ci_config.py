"""Focused regression tests for Phase 1 CI preservation and dev dependency alignment."""

from __future__ import annotations

import shutil
import subprocess
import tomllib
from pathlib import Path

from tests.test_preservation import EXPECTED_HASHES, compute_sha256

REPO_ROOT = Path(__file__).resolve().parent.parent
LEGACY_EOL_PROTECTED_FILES = ("app.py", "music_fixer.py", "templates/index.html")


class TestCrossPlatformPreservationConfig:
    """Verifies .gitattributes preserves legacy CRLF hashes on both Linux and Windows."""

    def test_gitattributes_pins_crlf_for_protected_legacy_files(self) -> None:
        gitattributes = REPO_ROOT / ".gitattributes"
        assert gitattributes.exists(), ".gitattributes must exist for cross-platform CI checkouts"

        lines = [
            line.strip()
            for line in gitattributes.read_text(encoding="utf-8").splitlines()
            if line.strip() and not line.strip().startswith("#")
        ]

        git_exe = shutil.which("git")
        assert git_exe is not None, "git executable is required to verify gitattributes"

        for rel_path in LEGACY_EOL_PROTECTED_FILES:
            assert any(
                line.startswith(rel_path) and "eol=crlf" in line for line in lines
            ), f"Missing 'text eol=crlf' rule for {rel_path} in .gitattributes"

            proc = subprocess.run(  # noqa: S603
                [git_exe, "check-attr", "text", "eol", "--", rel_path],
                cwd=str(REPO_ROOT),
                capture_output=True,
                text=True,
                shell=False,
                check=True,
            )
            assert "text: set" in proc.stdout
            assert "eol: crlf" in proc.stdout

        sh_proc = subprocess.run(  # noqa: S603
            [git_exe, "check-attr", "text", "eol", "--", "docker-entrypoint.sh"],
            cwd=str(REPO_ROOT),
            capture_output=True,
            text=True,
            shell=False,
            check=True,
        )
        assert "text: set" in sh_proc.stdout
        assert "eol: lf" in sh_proc.stdout

    def test_fresh_checkout_with_crlf_rule_matches_expected_hashes(self, tmp_path: Path) -> None:
        """Simulates a clean Linux checkout respecting .gitattributes eol=crlf."""
        git_exe = shutil.which("git")
        assert git_exe is not None

        for rel_path in LEGACY_EOL_PROTECTED_FILES:
            blob = subprocess.run(  # noqa: S603
                [git_exe, "show", f"HEAD:{rel_path}"],
                cwd=str(REPO_ROOT),
                capture_output=True,
                shell=False,
                check=True,
            ).stdout
            # Git checks out `text eol=crlf` files by normalizing LF index blobs to CRLF
            checked_out_bytes = blob.replace(b"\r\n", b"\n").replace(b"\n", b"\r\n")
            tmp_file = tmp_path / Path(rel_path).name
            tmp_file.write_bytes(checked_out_bytes)
            assert compute_sha256(tmp_file) == EXPECTED_HASHES[rel_path]


class TestDevelopmentDependencyConfig:
    """Verifies Flask is declared in dev dependencies without polluting runtime deps."""

    @staticmethod
    def _parse_req_names(path: Path) -> list[str]:
        entries: list[str] = []
        for raw_line in path.read_text(encoding="utf-8").splitlines():
            line = raw_line.split("#", 1)[0].strip()
            if not line or line.startswith("-r "):
                continue
            entries.append(line)
        return entries

    def test_flask_present_in_requirements_dev_only(self) -> None:
        prod_reqs = self._parse_req_names(REPO_ROOT / "requirements.txt")
        dev_reqs = self._parse_req_names(REPO_ROOT / "requirements-dev.txt")

        assert not any(r.lower().startswith("flask") for r in prod_reqs)
        flask_dev = [r for r in dev_reqs if r.lower().startswith("flask")]
        assert len(flask_dev) == 1, "requirements-dev.txt must declare Flask once"

    def test_flask_present_in_pyproject_dev_optional_dependencies_only(self) -> None:
        pyproject = tomllib.loads((REPO_ROOT / "pyproject.toml").read_text(encoding="utf-8"))
        project = pyproject["project"]
        prod_deps = project["dependencies"]
        dev_deps = project["optional-dependencies"]["dev"]

        assert not any(dep.lower().startswith("flask") for dep in prod_deps)
        flask_pyproject = [dep for dep in dev_deps if dep.lower().startswith("flask")]
        assert len(flask_pyproject) == 1

        dev_reqs = self._parse_req_names(REPO_ROOT / "requirements-dev.txt")
        flask_req_txt = next(r for r in dev_reqs if r.lower().startswith("flask"))
        assert flask_pyproject[0].lower() == flask_req_txt.lower()
