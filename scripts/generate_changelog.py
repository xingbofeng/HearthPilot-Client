#!/usr/bin/env python3
"""Generate categorized Chinese/bilingual Release Notes and CHANGELOG.md from git history.

Designed for HearthPilot-Client's Conventional Commit workflow:
- Categories:
  1. Breaking Changes (`!` after type/scope or `BREAKING CHANGE:` in commit body)
  2. Added (`feat`)
  3. Fixed (`fix`)
  4. Changed & Maintenance (`perf`, `refactor`, `docs`, `test`, `ci`, `build`, `chore`, `style`, `revert`, other)
- Automatically links commit SHAs (`[<short>](https://github.com/<repo>/commit/<sha>)`) and
  issue / PR references (`#<num>` -> `https://github.com/<repo>/issues/<num>`).
- Smart previous-tag selection:
  - Stable releases (`v1.4.0`) compare against the previous stable release (`v1.3.2`)
    so release notes include all changes accumulated across betas.
  - Pre-releases (`v1.4.1-beta.2`) compare against the immediately preceding tag
    (stable or pre-release).
"""

from __future__ import annotations

import argparse
import re
import subprocess
import sys
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from typing import Iterable, Optional

DEFAULT_REPO = "xingbofeng/HearthPilot-Client"

_SEMVER_TAG_RE = re.compile(
    r"^v(?P<major>\d+)\.(?P<minor>\d+)\.(?P<patch>\d+)(?:-(?P<pre>[0-9A-Za-z.-]+))?$"
)
_CONVENTIONAL_RE = re.compile(
    r"^(?P<type>[a-zA-Z]+)(?:\((?P<scope>[^)]+)\))?(?P<bang>!)?:\s*(?P<desc>.+)$"
)
_ISSUE_REF_RE = re.compile(r"(?<![A-Za-z0-9_\[/#])#(?P<num>\d+)\b(?!\])")
_BREAKING_BODY_RE = re.compile(r"(?im)^BREAKING[ -]CHANGE:\s*(?P<note>.+)$")

_CATEGORY_ORDER = (
    ("breaking", "⚠️ 破坏性变更"),
    ("added", "✨ 新增功能"),
    ("fixed", "🐛 问题修复"),
    ("changed", "🔧 变更与维护"),
)

_SCOPE_ZH_MAP = {
    "input": "交互控制",
    "hud": "浮窗",
    "pilot": "推理引擎",
    "resident": "常驻守护",
    "ui": "界面",
    "hsbox": "炉石盒子",
    "release": "发布流程",
    "tests": "测试",
    "test": "测试",
    "windows": "Windows",
    "win": "Windows",
    "macos": "macOS",
    "mac": "macOS",
    "replay": "牌桌回放",
    "llm": "大模型",
    "llm-config": "大模型配置",
    "tracker": "记牌器",
    "desktop": "桌面端",
    "sdk": "SDK",
    "mcp": "MCP",
    "decks": "套牌",
    "training": "模型训练",
    "arena": "竞技场",
    "operator": "操作层",
    "samples": "复盘库",
    "copy": "文案",
    "ci": "CI",
    "dev": "开发模式",
    "docs": "文档",
    "changelog": "更新日志",
    "config": "配置",
    "rpc": "RPC",
    "readme": "文档",
    "v1.1.0": "核心功能",
}

# Historical English commit summaries mapped to Chinese for pure-Chinese CHANGELOG & Release Notes
# without rewriting git commit history.
_COMMIT_DESC_ZH_MAP = {
    "4769849": "更新 v1.3.1 版本的更新日志",
    "b6c73e1": "校准 PyTorch 线程恢复单测，改用生效前实际线程数断言",
    "b472672": "新增 V622 卡牌特征表二级共享缓存，加固 PyTorch 探测、Decks.log 预检与炉石盒子强制重启",
    "dc13f5c": "在顶部悬浮控制胶囊与对局 HUD 新增常驻一键「锁定 / 解锁」持久手动模式",
    "34be3e9": "新增自动分类更新日志生成器并接入发版工作流 (#50)",
    "f0e7603": "将用户优先模式启停生命周期收口至自动化工作线程 try/finally，修复单测状态泄漏",
    "c38c458": "在天梯与竞技场面板恢复 Windows「强制重启盒子」入口",
    "00604e6": "解除官方冠军集成模型 CPU 单核硬限并拆分冷启动锁，修复进局无反应与守护误杀 (#51)",
    "3ab1180": "精简用户优先礼让为纯空闲倒计时自动恢复，修复胶囊点击弹回主界面并统一文案",
    "cd617b5": "新增用户优先防抢鼠礼让模式、全局悬浮控制胶囊与快捷交回控制权",
    "f01ddec": "修复 CI 环境下通过 desktop sys.path 导入 engine.agent 的路径问题",
    "742bd96": "统一 Windows 与 macOS 浮窗布局，新增对手回合牌桌回放动画、HUD 换牌提示与一键冷启战网",
    "5b17cc6": "重构大模型 API 配置为单列形态，支持自动拉取模型列表与连通性探测",
    "276fb64": "macOS 改为通过战网 --exec=launch WTCG 直接启动炉石传说客户端",
    "464365f": "支持洗入双方牌库的炸弹/疫病实时追踪，修复竞技场卡组绑定，新增 macOS 菜单栏状态栏与 SDK 宿主更新",
    "40bfb00": "新增纯日志双侧记牌器 HUD、俯视牌桌实战回放与 MCP 单选独占接管，并更新双语说明文档",
    "c8658f6": "新增实盘套牌预检、卡组代码模型绑定、训练完成自动绑定与工作台套牌预览",
    "eb400c4": "修复竞技场 AI 选入宇宙牌后仍会拿重复单卡的问题",
    "bb29b91": "优化回溯选项优先级并限制动作重试次数",
    "b937bde": "修复断线重拉起、炉石盒子自愈与准备阶段选项覆盖问题，复盘库新增一键清理全部功能",
    "d3cf80b": "将按 Issue 编号命名的测试文件与用例重命名为语义化名称",
    "e7ecc89": "修复 #41-#45 问题及 Windows CI 下 Path(None) 异常",
    "f3ef31f": "统一竞技场与操作层界面文案为评测术语",
    "3011228": "修复 smoke_runtime 模拟器键名与 macOS 盒子假死单测",
    "f99c65c": "统一启动预检弹窗，新增炉石盒子假死自愈、本地开发模式与 CI/桥接修复",
    "f5a99f5": "升级 HearthPilot 推理引擎为官方冠军集成模型，并加入 MPS 安全传输桥接",
    "b64325d": "固定 HearthPilot V6 权重下载链接，避免受上游 V7 发布影响",
    "3c51fce": "新增全通道样本与复盘库、首次启动合规承诺弹窗及竞技场选牌稳定性修复",
    "e57ae6b": "优化 Windows 准备阶段单次拖拽与退回卡组，补充 zone_pos 执行日志与竞技场延迟预热 OCR",
    "ca2a243": "放宽竞技场浮窗停留断言容差以适配 CI CPU 抖动",
    "240dad4": "macOS CI 切换至 macos-latest arm64 运行器以规避 macos-15 队列积压",
    "c040ad2": "新增 Firestone + HSReplay 多源加权竞技场融合评分、低延迟浮窗、审计日志与容错修复",
    "6c338e8": "修复盒子 DOM 模式下连续发现死锁问题并对齐评测客户端定位说明",
}

_TYPE_TO_CATEGORY = {
    "feat": "added",
    "fix": "fixed",
    "perf": "changed",
    "refactor": "changed",
    "docs": "changed",
    "test": "changed",
    "ci": "changed",
    "build": "changed",
    "chore": "changed",
    "style": "changed",
    "revert": "changed",
}

CHANGELOG_HEADER = """# 更新日志

本文件记录 **HearthPilot-Client** 各版本的功能新增、问题修复、变更维护与破坏性变更。

> **生成方式与维护规范**
> - 提交信息遵循约定式提交规范（`feat:` / `fix:` / `perf:` / `refactor:` / `docs:` / `test:` / `ci:` / `chore:`；破坏性变更使用 `!:` 或在提交正文中注明 `BREAKING CHANGE:`），描述建议直接使用中文。
> - 每次推送 `v*` 标签触发 [`.github/workflows/release.yml`](.github/workflows/release.yml) 时，CI 会自动运行 `python3 scripts/generate_changelog.py` 从上一个基准标签到当前版本生成纯中文分类发布说明，并附带提交 / Issue 链接与完整对比链接。
> - 本地预览或更新本文件可执行：
>   ```bash
>   # 预览即将发布的版本变更
>   python3 scripts/generate_changelog.py --tag v1.3.1 --to-ref HEAD
>   # 将指定版本写入 CHANGELOG.md（幂等更新）
>   python3 scripts/generate_changelog.py --tag v1.3.1 --to-ref HEAD --update-changelog CHANGELOG.md
>   # 从现有 Git 标签回填历史版本
>   python3 scripts/generate_changelog.py --backfill CHANGELOG.md --since-tag v1.0.0
>   ```
"""


@dataclass(frozen=True)
class CommitEntry:
    sha: str
    short_sha: str
    subject: str
    body: str
    date: str


def parse_semver_tag(tag: str) -> Optional[tuple[int, int, int, int, tuple[tuple[int, int | str], ...]]]:
    """Parse `vX.Y.Z[-pre]` into a sortable key where stable > prerelease of same X.Y.Z."""
    m = _SEMVER_TAG_RE.match(tag.strip())
    if not m:
        return None
    major, minor, patch = int(m.group("major")), int(m.group("minor")), int(m.group("patch"))
    pre = m.group("pre")
    if not pre:
        return (major, minor, patch, 1, ())
    tokens: list[tuple[int, int | str]] = []
    for part in pre.split("."):
        if part.isdigit():
            tokens.append((0, int(part)))
        else:
            tokens.append((1, part.lower()))
    return (major, minor, patch, 0, tuple(tokens))


def is_prerelease_tag(tag: str) -> bool:
    parsed = parse_semver_tag(tag)
    return bool(parsed is not None and parsed[3] == 0)


def find_previous_tag(target_tag: str, all_tags: Iterable[str]) -> Optional[str]:
    """Choose the comparison base tag for `target_tag`.

    - Stable target (`v1.4.0`): highest preceding stable tag (`v1.3.2`), falling back
      to the highest preceding tag if no earlier stable tag exists.
    - Prerelease target (`v1.4.1-beta.2`): highest preceding tag of any kind.
    """
    target_key = parse_semver_tag(target_tag)
    target_is_pre = is_prerelease_tag(target_tag)
    candidates: list[tuple[tuple, str, bool]] = []
    for t in all_tags:
        if t == target_tag:
            continue
        key = parse_semver_tag(t)
        if key is None:
            continue
        if target_key is not None and key >= target_key:
            continue
        candidates.append((key, t, key[3] == 0))
    if not candidates:
        return None
    candidates.sort(key=lambda item: item[0], reverse=True)
    if not target_is_pre:
        for _key, tag, is_pre in candidates:
            if not is_pre:
                return tag
    return candidates[0][1]


def linkify_issues(text: str, repo: str) -> str:
    """Turn bare `#123` tokens into clickable GitHub issue/PR links without double-linking."""
    base = f"https://github.com/{repo}/issues/"
    return _ISSUE_REF_RE.sub(lambda m: f"[#{m.group('num')}]({base}{m.group('num')})", text)


def classify_commit(entry: CommitEntry) -> tuple[str, str, str, Optional[str]]:
    """Return `(category, scope, description, breaking_note)` for one commit."""
    subj = entry.subject.strip()
    m = _CONVENTIONAL_RE.match(subj)
    breaking_match = _BREAKING_BODY_RE.search(entry.body or "")
    breaking_note = breaking_match.group("note").strip() if breaking_match else None

    if m:
        ctype = m.group("type").lower()
        scope = (m.group("scope") or "").strip()
        bang = bool(m.group("bang"))
        desc = m.group("desc").strip()
        is_breaking = bang or breaking_note is not None
        if is_breaking:
            return ("breaking", scope, desc, breaking_note)
        return (_TYPE_TO_CATEGORY.get(ctype, "changed"), scope, desc, None)

    if breaking_note is not None:
        return ("breaking", "", subj, breaking_note)
    return ("changed", "", subj, None)


def format_scope_zh(scope: str) -> str:
    """Translate comma-separated Conventional Commit scope tokens into concise Chinese labels."""
    raw = (scope or "").strip()
    if not raw:
        return ""
    parts: list[str] = []
    seen: set[str] = set()
    for token in raw.split(","):
        t = token.strip()
        if not t:
            continue
        mapped = _SCOPE_ZH_MAP.get(t.lower(), t)
        if mapped not in seen:
            seen.add(mapped)
            parts.append(mapped)
    return "、".join(parts)


def localize_commit_desc(entry: CommitEntry, desc: str) -> str:
    """Return Chinese display summary for historical English commits, otherwise keep `desc`."""
    short = (entry.short_sha or entry.sha[:7]).strip().lower()
    if short in _COMMIT_DESC_ZH_MAP:
        return _COMMIT_DESC_ZH_MAP[short]
    return desc


def render_changelog_section(
    commits: list[CommitEntry],
    *,
    tag: str,
    prev_tag: Optional[str] = None,
    repo: str = DEFAULT_REPO,
    release_date: Optional[str] = None,
    include_heading: bool = True,
    heading_level: int = 2,
) -> str:
    """Render categorized pure-Chinese markdown changelog for a list of commits."""
    buckets: dict[str, list[str]] = {key: [] for key, _ in _CATEGORY_ORDER}
    seen_lines: set[tuple[str, str]] = set()

    for entry in commits:
        category, scope, desc, breaking_note = classify_commit(entry)
        zh_desc = localize_commit_desc(entry, desc)
        zh_scope = format_scope_zh(scope)
        linked_desc = linkify_issues(zh_desc, repo)
        scope_prefix = f"**{zh_scope}**：" if zh_scope else ""
        commit_link = f"[`{entry.short_sha}`](https://github.com/{repo}/commit/{entry.sha})"
        line = f"- {scope_prefix}{linked_desc}（{commit_link}）"
        if breaking_note and breaking_note.lower() != desc.lower():
            line += f" — {linkify_issues(breaking_note, repo)}"
        dedupe_key = (category, f"{zh_scope}:{zh_desc}".lower())
        if dedupe_key in seen_lines:
            continue
        seen_lines.add(dedupe_key)
        buckets[category].append(line)

    lines: list[str] = []
    if include_heading:
        hashes = "#" * max(1, heading_level)
        heading_label = "待发布" if tag in ("Unreleased", "待发布") else tag
        date_suffix = f"（{release_date}）" if release_date and heading_label != "待发布" else ""
        lines.append(f"{hashes} {heading_label}{date_suffix}")
        lines.append("")

    has_any = any(buckets.values())
    if not has_any:
        lines.append("- 本版本无新增代码提交记录（仅重新打包或元数据更新）。")
        lines.append("")
    else:
        sub_hashes = "#" * max(2, heading_level + 1)
        for key, title in _CATEGORY_ORDER:
            items = buckets[key]
            if not items:
                continue
            lines.append(f"{sub_hashes} {title}")
            lines.extend(items)
            lines.append("")

    if prev_tag and tag and tag not in ("Unreleased", "待发布"):
        compare_url = f"https://github.com/{repo}/compare/{prev_tag}...{tag}"
        lines.append(f"**完整对比**：[`{prev_tag}...{tag}`]({compare_url})")
        lines.append("")
    elif prev_tag and tag in ("Unreleased", "待发布"):
        compare_url = f"https://github.com/{repo}/compare/{prev_tag}...HEAD"
        lines.append(f"**完整对比**：[`{prev_tag}...HEAD`]({compare_url})")
        lines.append("")

    return "\n".join(lines).rstrip() + "\n"


def _run_git(args: list[str], cwd: Path) -> str:
    proc = subprocess.run(
        ["git", *args],
        cwd=str(cwd),
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=False,
    )
    if proc.returncode != 0:
        raise RuntimeError(f"git {' '.join(args)} failed: {proc.stderr.strip()}")
    return proc.stdout


def list_tag_commit_map(cwd: Path) -> dict[str, list[str]]:
    """Map peeled commit SHA -> sorted list of semver tags pointing at that commit."""
    out = _run_git(
        ["for-each-ref", "--format=%(objectname)\t%(*objectname)\t%(refname:short)", "refs/tags"],
        cwd,
    )
    by_commit: dict[str, list[str]] = {}
    for line in out.splitlines():
        parts = line.split("\t")
        if len(parts) < 3:
            continue
        obj, peeled, tag = parts[0].strip(), parts[1].strip(), parts[2].strip()
        if parse_semver_tag(tag) is None:
            continue
        commit_sha = peeled or obj
        if commit_sha:
            by_commit.setdefault(commit_sha, []).append(tag)
    for sha, tags in by_commit.items():
        tags.sort(key=lambda t: parse_semver_tag(t), reverse=True)  # type: ignore[arg-type,return-value]
    return by_commit


def ordered_ancestor_tags(cwd: Path, to_ref: str) -> list[str]:
    """Return semver tags reachable from `to_ref` in reverse topological (newest-commit-first) order."""
    tag_map = list_tag_commit_map(cwd)
    if not tag_map:
        return []
    revs = _run_git(["rev-list", to_ref], cwd).splitlines()
    ordered: list[str] = []
    seen: set[str] = set()
    for sha in revs:
        sha = sha.strip()
        if sha not in tag_map:
            continue
        for tag in tag_map[sha]:
            if tag not in seen:
                seen.add(tag)
                ordered.append(tag)
    return ordered


def find_previous_tag_in_repo(cwd: Path, target_tag: str, to_ref: str) -> Optional[str]:
    """Find the nearest preceding ancestor tag in git commit lineage.

    Uses actual git ancestry order (`rev-list`) rather than pure semver sorting so
    version resets (e.g. rebranding to `v1.0.0` after legacy `v1.4.x` tags) always
    resolve to the true previous release on the current lineage.
    """
    ancestors = ordered_ancestor_tags(cwd, to_ref)
    target_is_pre = is_prerelease_tag(target_tag)
    fallback: Optional[str] = None
    for tag in ancestors:
        if tag == target_tag:
            continue
        if fallback is None:
            fallback = tag
        if target_is_pre or not is_prerelease_tag(tag):
            return tag
    return fallback


def list_git_tags(cwd: Path) -> list[str]:
    out = _run_git(["tag", "--list"], cwd)
    return [line.strip() for line in out.splitlines() if line.strip()]


def tag_commit_date(ref: str, cwd: Path) -> str:
    try:
        out = _run_git(["log", "-1", "--format=%cs", ref], cwd).strip()
        if out:
            return out
    except RuntimeError:
        pass
    return date.today().isoformat()


def read_git_commits(cwd: Path, *, from_ref: Optional[str], to_ref: str) -> list[CommitEntry]:
    rev_range = f"{from_ref}..{to_ref}" if from_ref else to_ref
    sep_field = "\x1f"
    sep_record = "\x1e"
    fmt = f"%H{sep_field}%h{sep_field}%s{sep_field}%b{sep_field}%cs{sep_record}"
    out = _run_git(["log", "--no-merges", f"--format={fmt}", rev_range], cwd)
    entries: list[CommitEntry] = []
    for raw in out.split(sep_record):
        raw = raw.strip()
        if not raw:
            continue
        parts = raw.split(sep_field)
        if len(parts) < 5:
            continue
        sha, short_sha, subject, body, cdate = (p.strip() for p in parts[:5])
        if not sha or not subject:
            continue
        entries.append(CommitEntry(sha=sha, short_sha=short_sha, subject=subject, body=body, date=cdate))
    return entries


def upsert_changelog_file(changelog_path: Path, *, tag: str, section_md: str) -> str:
    """Insert or replace a `## <tag> (...)` section inside `CHANGELOG.md` idempotently."""
    section_clean = section_md.strip() + "\n"
    if not changelog_path.is_file():
        content = CHANGELOG_HEADER.rstrip() + "\n\n" + section_clean
        changelog_path.write_text(content, encoding="utf-8")
        return content

    existing = changelog_path.read_text(encoding="utf-8")
    heading_label = "待发布" if tag in ("Unreleased", "待发布") else tag
    heading_pat = re.compile(rf"(?m)^## {re.escape(heading_label)}(?:[\s（(][^)\n）]*[)）])?\s*$")
    m = heading_pat.search(existing)
    if m:
        next_h2 = re.search(r"(?m)^## ", existing[m.end():])
        end_idx = m.end() + next_h2.start() if next_h2 else len(existing)
        prefix = existing[: m.start()].rstrip()
        suffix = existing[end_idx:].lstrip("\n")
        updated = prefix + "\n\n" + section_clean + ("\n" + suffix if suffix else "")
    else:
        first_h2 = re.search(r"(?m)^## ", existing)
        if first_h2:
            prefix = existing[: first_h2.start()].rstrip()
            suffix = existing[first_h2.start():].lstrip("\n")
            updated = prefix + "\n\n" + section_clean + "\n" + suffix
        else:
            updated = existing.rstrip() + "\n\n" + section_clean

    changelog_path.write_text(updated, encoding="utf-8")
    return updated


def backfill_changelog(
    cwd: Path,
    changelog_path: Path,
    *,
    repo: str = DEFAULT_REPO,
    limit: int = 12,
    since_tag: str = "",
    include_unreleased: bool = True,
) -> str:
    """Build `CHANGELOG.md` from recent git tags along HEAD's commit lineage (newest first)."""
    lineage_tags = ordered_ancestor_tags(cwd, "HEAD")
    if since_tag and since_tag in lineage_tags:
        lineage_tags = lineage_tags[: lineage_tags.index(since_tag) + 1]

    sections: list[str] = [CHANGELOG_HEADER.rstrip()]

    if include_unreleased and lineage_tags:
        latest_tag = lineage_tags[0]
        unreleased_commits = read_git_commits(cwd, from_ref=latest_tag, to_ref="HEAD")
        if unreleased_commits:
            sections.append(
                render_changelog_section(
                    unreleased_commits,
                    tag="Unreleased",
                    prev_tag=latest_tag,
                    repo=repo,
                    include_heading=True,
                    heading_level=2,
                ).rstrip()
            )

    selected = lineage_tags[: max(1, limit)]
    for idx, tag in enumerate(selected):
        if since_tag and tag == since_tag:
            prev_tag = None
            commits = read_git_commits(cwd, from_ref=f"{tag}~1", to_ref=tag)
        else:
            prev_tag = find_previous_tag_in_repo(cwd, tag, tag)
            if since_tag and prev_tag not in lineage_tags:
                prev_tag = None
            commits = read_git_commits(cwd, from_ref=prev_tag, to_ref=tag)
        rdate = tag_commit_date(tag, cwd)
        sections.append(
            render_changelog_section(
                commits,
                tag=tag,
                prev_tag=prev_tag,
                repo=repo,
                release_date=rdate,
                include_heading=True,
                heading_level=2,
            ).rstrip()
        )

    content = "\n\n".join(sections) + "\n"
    changelog_path.write_text(content, encoding="utf-8")
    return content


def main(argv: Optional[list[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Generate categorized changelog / release notes from git commits.")
    parser.add_argument("--repo-dir", type=Path, default=Path(__file__).resolve().parents[1])
    parser.add_argument("--repo", default=DEFAULT_REPO, help="GitHub owner/name for commit and issue links.")
    parser.add_argument("--tag", default="", help="Target release tag (e.g. v1.4.1).")
    parser.add_argument("--from-tag", default="", help="Explicit base tag/ref (auto-detected if omitted).")
    parser.add_argument("--to-ref", default="HEAD", help="Target git ref (default: HEAD).")
    parser.add_argument("--date", default="", help="Override release date (YYYY-MM-DD).")
    parser.add_argument("--no-heading", action="store_true", help="Omit top `## <tag>` heading (useful for Release body embedding).")
    parser.add_argument("--heading-level", type=int, default=2, help="Heading level for section title (default: 2).")
    parser.add_argument("--output", type=Path, default=None, help="Write generated markdown to this file instead of stdout.")
    parser.add_argument("--update-changelog", type=Path, default=None, help="Idempotently upsert this version into CHANGELOG.md.")
    parser.add_argument("--backfill", type=Path, default=None, help="Backfill CHANGELOG.md from existing git tags.")
    parser.add_argument("--since-tag", default="", help="Stop backfill at this earliest milestone tag (inclusive).")
    parser.add_argument("--limit", type=int, default=12, help="Maximum tags to include when using --backfill.")
    args = parser.parse_args(argv)

    repo_dir = args.repo_dir.resolve()

    if args.backfill is not None:
        out_path = args.backfill if args.backfill.is_absolute() else (repo_dir / args.backfill)
        backfill_changelog(
            repo_dir,
            out_path,
            repo=args.repo,
            limit=args.limit,
            since_tag=args.since_tag.strip(),
        )
        print(f"Updated {out_path}")
        return 0

    tag = args.tag.strip() or "Unreleased"
    all_tags = list_git_tags(repo_dir)
    to_ref = args.to_ref.strip() or (tag if tag in all_tags else "HEAD")
    prev_tag = args.from_tag.strip() or find_previous_tag_in_repo(repo_dir, tag, to_ref)
    commits = read_git_commits(repo_dir, from_ref=prev_tag, to_ref=to_ref)
    rdate = args.date.strip() or tag_commit_date(to_ref, repo_dir)

    if args.update_changelog is not None:
        section_for_file = render_changelog_section(
            commits,
            tag=tag,
            prev_tag=prev_tag,
            repo=args.repo,
            release_date=rdate,
            include_heading=True,
            heading_level=2,
        )
        out_path = args.update_changelog if args.update_changelog.is_absolute() else (repo_dir / args.update_changelog)
        upsert_changelog_file(out_path, tag=tag, section_md=section_for_file)
        print(f"Upserted {tag} into {out_path}")
        return 0

    rendered = render_changelog_section(
        commits,
        tag=tag,
        prev_tag=prev_tag,
        repo=args.repo,
        release_date=rdate,
        include_heading=not args.no_heading,
        heading_level=args.heading_level,
    )
    if args.output is not None:
        args.output.write_text(rendered, encoding="utf-8")
    else:
        sys.stdout.write(rendered)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
