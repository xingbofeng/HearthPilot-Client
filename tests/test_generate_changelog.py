"""Unit tests for scripts/generate_changelog.py (structured categorized Release Notes & CHANGELOG)."""

from __future__ import annotations

import importlib.util
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPT_PATH = ROOT / "scripts" / "generate_changelog.py"


def _load_module():
    spec = importlib.util.spec_from_file_location("generate_changelog", SCRIPT_PATH)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    import sys

    sys.modules[spec.name] = mod
    spec.loader.exec_module(mod)
    return mod


def test_classify_conventional_and_breaking_commits():
    gc = _load_module()

    c_feat = gc.CommitEntry("a" * 40, "aaaaaaa", "feat(ui): add force restart button (#51)", "", "2027-01-02")
    assert gc.classify_commit(c_feat) == ("added", "ui", "add force restart button (#51)", None)

    c_fix = gc.CommitEntry("b" * 40, "bbbbbbb", "fix(pilot): unblock ensemble startup", "", "2027-01-02")
    assert gc.classify_commit(c_fix) == ("fixed", "pilot", "unblock ensemble startup", None)

    c_bang = gc.CommitEntry("c" * 40, "ccccccc", "feat(rpc)!: drop legacy HTTP port", "", "2027-01-02")
    assert gc.classify_commit(c_bang) == ("breaking", "rpc", "drop legacy HTTP port", None)

    c_footer = gc.CommitEntry(
        "d" * 40,
        "ddddddd",
        "refactor(config): migrate schema",
        "Some body\n\nBREAKING CHANGE: old config key removed",
        "2027-01-02",
    )
    assert gc.classify_commit(c_footer) == (
        "breaking",
        "config",
        "migrate schema",
        "old config key removed",
    )

    c_other = gc.CommitEntry("e" * 40, "eeeeeee", "update docs and tests", "", "2027-01-02")
    assert gc.classify_commit(c_other) == ("changed", "", "update docs and tests", None)


def test_linkify_issues_and_render_categories():
    gc = _load_module()
    commits = [
        gc.CommitEntry("1" * 40, "1111111", "feat(pilot)!: require .NET 10 runtime", "", "2027-01-02"),
        gc.CommitEntry("2" * 40, "2222222", "feat(changelog): automate release notes (#50)", "", "2027-01-02"),
        gc.CommitEntry("3" * 40, "3333333", "fix(pilot): fix ensemble CPU stall (#51)", "", "2027-01-02"),
        gc.CommitEntry("4" * 40, "4444444", "docs(readme): refresh screenshots", "", "2027-01-02"),
    ]
    md = gc.render_changelog_section(
        commits,
        tag="v1.3.1",
        prev_tag="v1.3.0",
        repo="xingbofeng/HearthPilot-Client",
        release_date="2027-01-02",
        include_heading=True,
        heading_level=2,
    )
    assert "## v1.3.1（2027-01-02）" in md
    assert "### ⚠️ 破坏性变更" in md
    assert "### ✨ 新增功能" in md
    assert "### 🐛 问题修复" in md
    assert "### 🔧 变更与维护" in md
    assert "**推理引擎**：" in md
    assert "**更新日志**：" in md
    assert "[#50](https://github.com/xingbofeng/HearthPilot-Client/issues/50)" in md
    assert "[#51](https://github.com/xingbofeng/HearthPilot-Client/issues/51)" in md
    assert "[`3333333`](https://github.com/xingbofeng/HearthPilot-Client/commit/" + "3" * 40 + ")" in md
    assert "**完整对比**：[`v1.3.0...v1.3.1`](https://github.com/xingbofeng/HearthPilot-Client/compare/v1.3.0...v1.3.1)" in md

    # Does not double-link already linked references
    already = "See [#50](https://github.com/xingbofeng/HearthPilot-Client/issues/50) and color #ffffff"
    assert gc.linkify_issues(already, "xingbofeng/HearthPilot-Client") == already

    # Historical English commit summaries map to Chinese cleanly
    hist = gc.CommitEntry("00604e6" + "0" * 33, "00604e6", "fix(pilot,resident): unblock champion ensemble (#51)", "", "2027-01-02")
    hist_md = gc.render_changelog_section([hist], tag="v1.3.1", prev_tag="v1.3.0", include_heading=False)
    assert "**推理引擎、常驻守护**：解除官方冠军集成模型" in hist_md
    assert "[#51](https://github.com/xingbofeng/HearthPilot-Client/issues/51)" in hist_md


def test_lineage_tag_resolution_handles_rebrand_and_prereleases(tmp_path):
    gc = _load_module()

    def git(*args: str):
        subprocess.run(["git", *args], cwd=tmp_path, check=True, capture_output=True, text=True)

    git("init")
    git("config", "user.email", "ci@example.com")
    git("config", "user.name", "CI")

    def commit(msg: str, fname: str):
        (tmp_path / fname).write_text(msg, encoding="utf-8")
        git("add", fname)
        git("commit", "-m", msg)

    # Legacy higher semver tag before a v1.0.0 rebrand
    commit("feat: legacy feature", "a.txt")
    git("tag", "v1.4.0")

    commit("feat: rebrand launch", "b.txt")
    git("tag", "-a", "v1.0.0", "-m", "v1.0.0")

    commit("feat: sample library", "c.txt")
    git("tag", "-a", "v1.1.0", "-m", "v1.1.0")

    commit("feat: tracker beta", "d.txt")
    git("tag", "v1.2.0-beta.1")

    commit("fix: beta polish (#51)", "e.txt")

    # Stable target v1.2.0 should compare against nearest stable ancestor v1.1.0 (not legacy v1.4.0 or beta.1)
    assert gc.find_previous_tag_in_repo(tmp_path, "v1.2.0", "HEAD") == "v1.1.0"
    # Prerelease target v1.2.0-beta.2 should compare against nearest tag v1.2.0-beta.1
    assert gc.find_previous_tag_in_repo(tmp_path, "v1.2.0-beta.2", "HEAD") == "v1.2.0-beta.1"

    # Idempotent upsert into CHANGELOG.md
    changelog = tmp_path / "CHANGELOG.md"
    commits = gc.read_git_commits(tmp_path, from_ref="v1.1.0", to_ref="HEAD")
    sec1 = gc.render_changelog_section(commits, tag="v1.2.0", prev_tag="v1.1.0", release_date="2027-01-02")
    gc.upsert_changelog_file(changelog, tag="v1.2.0", section_md=sec1)
    first_content = changelog.read_text(encoding="utf-8")
    gc.upsert_changelog_file(changelog, tag="v1.2.0", section_md=sec1)
    assert changelog.read_text(encoding="utf-8") == first_content
    assert first_content.count("## v1.2.0") == 1
