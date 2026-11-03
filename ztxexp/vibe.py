"""ztxexp CLI 的 Agent 集成辅助函数。

为 ``ztxexp init-vibe`` 一类命令提供可复用实现：在目标项目的 AGENTS 文件中
维护一段由 ``<!-- ztxexp:vibe:start -->`` / ``<!-- ztxexp:vibe:end -->`` 包裹的
受管区块。本模块刻意不依赖 argparse，便于直接单元测试。
"""

from __future__ import annotations

import difflib
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

START_MARKER = "<!-- ztxexp:vibe:start -->"
END_MARKER = "<!-- ztxexp:vibe:end -->"

SUPPORTED_PROFILES = ("webcoding", "codex", "cursor", "cline", "copilot")
SUPPORTED_LANGUAGES = ("bilingual", "zh", "en")
DEFAULT_AGENTS_FILES = ("AGENTS.md", "agents.md", "agents.MD")

ProfileType = Literal["webcoding", "codex", "cursor", "cline", "copilot"]
LanguageType = Literal["bilingual", "zh", "en"]

_BLOCK_PATTERN = re.compile(
    rf"{re.escape(START_MARKER)}.*?{re.escape(END_MARKER)}\n?",
    flags=re.DOTALL,
)

_PROFILE_HINTS = {
    "webcoding": {
        "zh": "适用于通用 Web Coding Agent（Codex/Cursor/Cline/Copilot）。",
        "en": "Applies to general Web coding agents (Codex/Cursor/Cline/Copilot).",
    },
    "codex": {
        "zh": "针对 Codex 工作流优化。",
        "en": "Optimized for Codex workflows.",
    },
    "cursor": {
        "zh": "针对 Cursor Agent 工作流优化。",
        "en": "Optimized for Cursor Agent workflows.",
    },
    "cline": {
        "zh": "针对 Cline 工作流优化。",
        "en": "Optimized for Cline workflows.",
    },
    "copilot": {
        "zh": "针对 GitHub Copilot Agent 工作流优化。",
        "en": "Optimized for GitHub Copilot Agent workflows.",
    },
}


@dataclass(slots=True)
class VibeOperationResult:
    """Result of a managed block operation."""

    target_file: Path
    action: str
    changed: bool
    old_content: str
    new_content: str

    def diff_text(self) -> str:
        """生成用于预览的统一 diff 文本。

        Returns:
            ``difflib.unified_diff`` 的输出；新旧内容一致时返回空字符串。
        """
        before = self.old_content.splitlines(keepends=True)
        after = self.new_content.splitlines(keepends=True)
        if before == after:
            return ""
        diff = difflib.unified_diff(
            before,
            after,
            fromfile=f"{self.target_file} (before)",
            tofile=f"{self.target_file} (after)",
        )
        return "".join(diff)


def resolve_project_root(project_root: str | Path | None) -> Path:
    """把用户传入的项目根目录解析为绝对路径并校验其存在。

    Args:
        project_root: 相对或绝对路径；``None`` 表示当前工作目录。

    Returns:
        展开 ``~`` 并解析符号链接后的绝对路径。

    Raises:
        ValueError: 路径存在但不是目录，或路径不存在。
    """
    root = Path.cwd() if project_root is None else Path(project_root)
    root = root.expanduser().resolve()
    if root.exists() and not root.is_dir():
        raise ValueError(f"project root is not a directory: {root}")
    if not root.exists():
        raise ValueError(f"project root does not exist: {root}")
    return root


def resolve_agents_file(project_root: Path, agents_file: str | Path | None = None) -> Path:
    """按既定优先级确定要写的 AGENTS 文件。

    Args:
        project_root: 已校验的项目根目录。
        agents_file: 显式指定的文件；相对路径按 ``project_root`` 解析。

    Returns:
        显式路径；否则按 ``DEFAULT_AGENTS_FILES`` 顺序返回第一个已存在的文件，
        都不存在时返回默认文件名（此时文件尚不存在，由调用方决定是否创建）。
    """
    if agents_file is not None:
        explicit_path = Path(agents_file).expanduser()
        if not explicit_path.is_absolute():
            explicit_path = project_root / explicit_path
        return explicit_path.resolve()

    for filename in DEFAULT_AGENTS_FILES:
        candidate = project_root / filename
        if candidate.exists():
            return candidate.resolve()
    return (project_root / DEFAULT_AGENTS_FILES[0]).resolve()


def render_vibe_block(
    profile: ProfileType = "webcoding",
    language: LanguageType = "bilingual",
) -> str:
    """渲染受管区块内容（不含写入逻辑）。

    Args:
        profile: 目标 Agent 类型，决定区块里的提示语。
        language: ``"zh"``/``"en"`` 只输出对应语言；``"bilingual"`` 两者以 ``---`` 分隔。

    Returns:
        带起止标记、以换行结尾的完整区块文本。

    Raises:
        ValueError: ``profile`` 或 ``language`` 不在支持范围内。
    """
    if profile not in SUPPORTED_PROFILES:
        raise ValueError(f"unsupported profile: {profile}")
    if language not in SUPPORTED_LANGUAGES:
        raise ValueError(f"unsupported language: {language}")

    hints = _PROFILE_HINTS[profile]

    zh_section = f"""## ztxexp Agent 使用约定（受管区块）

- Profile: `{profile}`
- 说明：{hints["zh"]}
- 本项目已启用 `ztxexp`，请优先基于以下抽象完成实验代码：
  - `ExperimentPipeline`
  - `RunContext`
  - `ResultAnalyzer`
- 实验函数契约：`exp_fn(ctx: RunContext) -> dict | None`
- 成功判定：`run.json.status == "succeeded"`
- 常用命令：
  - `pip install -U ztxexp`
  - `python -m pytest`
  - `python -m ztxexp show-vibe`

最小代码示例：

```python
from ztxexp import ExperimentPipeline, RunContext

def exp_fn(ctx: RunContext):
    return {{"score": 1.0}}

summary = (
    ExperimentPipeline("./results")
    .grid({{"seed": [42]}})
    .run(exp_fn, mode="sequential")
)
print(summary)
```
"""

    en_section = f"""## ztxexp Agent Guidelines (Managed Block)

- Profile: `{profile}`
- Note: {hints["en"]}
- This project uses `ztxexp`. Prefer these abstractions in generated code:
  - `ExperimentPipeline`
  - `RunContext`
  - `ResultAnalyzer`
- Experiment contract: `exp_fn(ctx: RunContext) -> dict | None`
- Success criteria: `run.json.status == "succeeded"`
- Common commands:
  - `pip install -U ztxexp`
  - `python -m pytest`
  - `python -m ztxexp show-vibe`

Minimal example:

```python
from ztxexp import ExperimentPipeline, RunContext

def exp_fn(ctx: RunContext):
    return {{"score": 1.0}}

summary = (
    ExperimentPipeline("./results")
    .grid({{"seed": [42]}})
    .run(exp_fn, mode="sequential")
)
print(summary)
```
"""

    if language == "zh":
        payload = zh_section.strip()
    elif language == "en":
        payload = en_section.strip()
    else:
        payload = f"{zh_section.strip()}\n\n---\n\n{en_section.strip()}"

    return f"{START_MARKER}\n{payload}\n{END_MARKER}\n"


def _upsert_managed_block(
    existing_content: str,
    block_content: str,
    file_exists: bool,
) -> tuple[str, str]:
    """插入或替换受管区块，纯函数，不触碰文件。

    Args:
        existing_content: 文件当前内容；文件不存在时传空串。
        block_content: 由 ``render_vibe_block`` 生成的区块文本。
        file_exists: 目标文件是否存在，仅用于决定 ``action`` 取 "create" 还是 "update"。

    Returns:
        ``(新内容, action)``；action 为 ``"create"`` 或 ``"update"``。
    """
    match = _BLOCK_PATTERN.search(existing_content)
    if match:
        next_content = (
            existing_content[: match.start()] + block_content + existing_content[match.end() :]
        )
        action = "update"
    else:
        prefix = existing_content.rstrip("\n")
        if prefix:
            next_content = f"{prefix}\n\n{block_content}"
            action = "update"
        else:
            next_content = block_content
            action = "create" if not file_exists else "update"
    return next_content, action


def _remove_managed_block(existing_content: str) -> tuple[str, bool]:
    """删除受管区块，纯函数，不触碰文件。

    Args:
        existing_content: 文件当前内容。

    Returns:
        ``(新内容, 是否删除)``。未找到区块时原样返回并置 ``False``；删除后
        会把连续空行压成一个空行，内容为空时返回空字符串而非 ``"\\n"``。
    """
    updated, removed_count = _BLOCK_PATTERN.subn("", existing_content, count=1)
    if removed_count == 0:
        return existing_content, False
    updated = re.sub(r"\n{3,}", "\n\n", updated).strip() + "\n"
    if updated == "\n":
        updated = ""
    return updated, True


def init_vibe(
    project_root: str | Path | None = None,
    agents_file: str | Path | None = None,
    profile: ProfileType = "webcoding",
    language: LanguageType = "bilingual",
    dry_run: bool = False,
) -> VibeOperationResult:
    """在目标项目中创建或更新受管 vibe 区块。

    Args:
        project_root: 项目根目录，``None`` 表示当前工作目录。
        agents_file: 显式指定的 AGENTS 文件，相对路径按项目根目录解析。
        profile: 目标 Agent 类型。
        language: 区块语言。
        dry_run: 为 ``True`` 时只计算结果、不写文件，但仍如实反映"是否会改动"。

    Returns:
        ``VibeOperationResult``；``action`` 取 create/update/unchanged，
        ``changed`` 表示内容是否发生实际变化。

    Raises:
        ValueError: 项目根目录非法，或 profile/language 不受支持。
    """
    root = resolve_project_root(project_root)
    target = resolve_agents_file(root, agents_file)
    file_exists = target.exists()
    old_content = target.read_text(encoding="utf-8") if file_exists else ""
    block = render_vibe_block(profile=profile, language=language)
    new_content, action = _upsert_managed_block(old_content, block, file_exists=file_exists)
    changed = old_content != new_content

    if changed and not dry_run:
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(new_content, encoding="utf-8")
    if not changed:
        action = "unchanged"

    return VibeOperationResult(
        target_file=target,
        action=action,
        changed=changed,
        old_content=old_content,
        new_content=new_content,
    )


def remove_vibe(
    project_root: str | Path | None = None,
    agents_file: str | Path | None = None,
    dry_run: bool = False,
) -> VibeOperationResult:
    """从目标项目中删除受管 vibe 区块。

    Args:
        project_root: 项目根目录，``None`` 表示当前工作目录。
        agents_file: 显式指定的 AGENTS 文件。
        dry_run: 为 ``True`` 时不写文件，仅返回会得到的删除结果。

    Returns:
        ``VibeOperationResult``；``action`` 取 not_found/no_block/removed，
        文件不存在时不报错，直接返回 ``not_found``。

    Raises:
        ValueError: 项目根目录非法。
    """
    root = resolve_project_root(project_root)
    target = resolve_agents_file(root, agents_file)
    if not target.exists():
        return VibeOperationResult(
            target_file=target,
            action="not_found",
            changed=False,
            old_content="",
            new_content="",
        )

    old_content = target.read_text(encoding="utf-8")
    new_content, removed = _remove_managed_block(old_content)
    changed = removed and new_content != old_content

    if changed and not dry_run:
        target.write_text(new_content, encoding="utf-8")

    action = "removed" if removed else "no_block"
    return VibeOperationResult(
        target_file=target,
        action=action,
        changed=changed,
        old_content=old_content,
        new_content=new_content,
    )


def show_vibe(profile: ProfileType = "webcoding", language: LanguageType = "bilingual") -> str:
    """预览受管区块内容，不读写任何文件。

    Args:
        profile: 目标 Agent 类型。
        language: 区块语言。

    Returns:
        与 ``init_vibe`` 将要写入的内容完全一致的文本。

    Raises:
        ValueError: profile/language 不受支持。
    """
    return render_vibe_block(profile=profile, language=language)
