"""ztxexp CLI 的技能集成辅助函数。

负责内置技能 ``ztx-exp-manager`` 的安装、更新与卸载：写入 ``SKILL.md`` 与
``agents/openai.yaml``，并用标记文件记录"这份目录由 ztxexp 管理"，
从而避免误删或覆盖用户自建目录。整个模块不依赖 argparse，便于单元测试。
"""

from __future__ import annotations

import json
import shutil
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Literal

from ztxexp import __version__, utils

SKILL_NAME = "ztx-exp-manager"
SKILL_MARKER_FILENAME = ".ztxexp-managed-skill.json"

SUPPORTED_SKILL_LANGUAGES = ("bilingual", "zh", "en")
SUPPORTED_SKILL_TARGETS = ("skills", "codex", "both")

SkillLanguage = Literal["bilingual", "zh", "en"]
SkillTargetMode = Literal["skills", "codex", "both"]


@dataclass(slots=True)
class SkillTargetResult:
    """Single target operation result."""

    target_dir: Path
    action: str
    changed: bool
    message: str = ""


@dataclass(slots=True)
class SkillOperationResult:
    """Aggregated multi-target skill operation result."""

    project_root: Path
    target_mode: SkillTargetMode
    dry_run: bool
    results: list[SkillTargetResult] = field(default_factory=list)

    @property
    def changed(self) -> bool:
        """返回是否有任一目标目录发生了实际变化。

        Returns:
            所有子结果 ``changed`` 的逻辑或；``--dry-run`` 时"将会变化"也算 ``True``。
        """
        return any(item.changed for item in self.results)

    def summary_lines(self) -> list[str]:
        """把各目标目录的处理结果整理成逐行输出。

        Returns:
            每个目标一行，格式为
            ``target=<目录>, action=<动作>, changed=<bool>[, note=<说明>]``。
        """
        lines = []
        for item in self.results:
            suffix = f", note={item.message}" if item.message else ""
            lines.append(
                f"target={item.target_dir}, action={item.action}, changed={item.changed}{suffix}"
            )
        return lines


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


def resolve_skill_targets(project_root: Path, target_mode: SkillTargetMode) -> list[Path]:
    """把目标模式展开为具体的技能安装目录列表。

    Args:
        project_root: 已校验的项目根目录。
        target_mode: ``"skills"`` -> ``skills/ztx-exp-manager``；
            ``"codex"`` -> ``.codex/skills/ztx-exp-manager``；``"both"`` -> 两者。

    Returns:
        待处理的目录列表（可能尚未创建）。

    Raises:
        ValueError: ``target_mode`` 不受支持。
    """
    if target_mode not in SUPPORTED_SKILL_TARGETS:
        raise ValueError(f"unsupported target mode: {target_mode}")

    skills_target = project_root / "skills" / SKILL_NAME
    codex_target = project_root / ".codex" / "skills" / SKILL_NAME

    if target_mode == "skills":
        return [skills_target]
    if target_mode == "codex":
        return [codex_target]
    return [skills_target, codex_target]


def choose_target_mode_interactive(max_attempts: int = 3) -> SkillTargetMode:
    """交互式询问用户要把技能安装到哪个目录。

    Args:
        max_attempts: 允许输入无效的最大次数。

    Returns:
        用户选定的 ``"skills"``/``"codex"``/``"both"``。

    Raises:
        ValueError: 连续 ``max_attempts`` 次输入无效。

    Args:
        max_attempts: Maximum invalid retries.

    Returns:
        SkillTargetMode: Selected mode.

    Raises:
        ValueError: If input remains invalid after max retries.
    """
    print("请选择 skill 安装位置：")
    print("  1) 只写入 skills/")
    print("  2) 只写入 .codex/skills/")
    print("  3) 同时写入两处")

    choices = {"1": "skills", "2": "codex", "3": "both"}
    for _ in range(max_attempts):
        raw = input("请输入选项 [1/2/3]: ").strip()
        if raw in choices:
            return choices[raw]  # type: ignore[return-value]
        print("输入无效，请输入 1、2 或 3。")

    raise ValueError("Invalid selection after 3 attempts.")


def render_skill_markdown(language: SkillLanguage = "bilingual") -> str:
    """渲染内置 ``ztx-exp-manager`` 技能的 SKILL.md 全文。

    Args:
        language: ``"zh"``/``"en"``/``"bilingual"``；双语时中英正文以 ``---`` 分隔。

    Returns:
        含 YAML frontmatter（name/description）与正文的完整 Markdown。

    Raises:
        ValueError: ``language`` 不受支持。
    """
    if language not in SUPPORTED_SKILL_LANGUAGES:
        raise ValueError(f"unsupported language: {language}")

    frontmatter = (
        "---\n"
        "name: ztx-exp-manager\n"
        "description: Manage ML/LLM experiment workflows with ztxexp. "
        "Use when the agent needs to build parameter configurations, run experiments, "
        "validate run artifacts, analyze results, or troubleshoot failed runs.\n"
        "---\n\n"
    )

    zh_body = """# ztx-exp-manager Skill（中文）

## 核心规则

1. 优先使用 `ExperimentPipeline` 组织实验，不手写零散调度脚本。
2. 实验函数契约固定为：`exp_fn(ctx: RunContext) -> dict | None`。
3. 成功判定必须使用：`run.json.status == "succeeded"`。
4. 产物分工：
   - 最终指标：`return dict` -> `metrics.json`
   - 过程指标：`ctx.log_metric(...)` -> `metrics.jsonl`
   - 业务文件：写入 `artifacts/`

## 常用流程

1. 先用 `grid/variants/random_search` 构建配置。
2. 再执行 `pipeline.run(exp_fn, mode=...)`。
3. 用 `ResultAnalyzer` 聚合、导出和清理。

## 常用命令

- `pip install -U ztxexp`
- `ztxexp init-vibe`
- `python -m pytest`

## 排障清单

1. 先看 `run.json.status`。
2. 失败时查看 `error.log`。
3. 曲线缺失时检查 `ctx.log_metric(...)` 是否调用。
"""

    en_body = """# ztx-exp-manager Skill (English)

## Core Rules

1. Prefer `ExperimentPipeline` for workflow orchestration.
2. Keep experiment contract: `exp_fn(ctx: RunContext) -> dict | None`.
3. Determine success strictly by `run.json.status == "succeeded"`.
4. Artifact responsibilities:
   - Final metrics: `return dict` -> `metrics.json`
   - Step metrics: `ctx.log_metric(...)` -> `metrics.jsonl`
   - Business outputs: write into `artifacts/`

## Typical Workflow

1. Build configs via `grid/variants/random_search`.
2. Execute with `pipeline.run(exp_fn, mode=...)`.
3. Aggregate and clean results using `ResultAnalyzer`.

## Common Commands

- `pip install -U ztxexp`
- `ztxexp init-vibe`
- `python -m pytest`

## Troubleshooting

1. Check `run.json.status` first.
2. Read `error.log` on failure.
3. Verify `ctx.log_metric(...)` for missing curves.
"""

    if language == "zh":
        body = zh_body.strip()
    elif language == "en":
        body = en_body.strip()
    else:
        body = f"{zh_body.strip()}\n\n---\n\n{en_body.strip()}"

    return frontmatter + body + "\n"


def render_openai_yaml() -> str:
    """渲染 ``agents/openai.yaml`` 适配元数据。

    Returns:
        固定内容的 YAML 文本（display_name / short_description / default_prompt），
        不随语言变化。
    """
    return (
        "display_name: ztx-exp-manager\n"
        "short_description: Build and govern ML/LLM experiment workflows with ztxexp.\n"
        "default_prompt: >-\n"
        "  Use ExperimentPipeline and RunContext to build reproducible experiments,\n"
        "  enforce run artifact protocol, and analyze failures by run status and logs.\n"
    )


def show_skill(language: SkillLanguage = "bilingual") -> str:
    """预览技能 Markdown 内容，不读写文件。

    Args:
        language: 目标语言。

    Returns:
        与 ``init_skill`` 将要写入的 SKILL.md 完全一致的文本。

    Raises:
        ValueError: ``language`` 不受支持。
    """
    return render_skill_markdown(language=language)


def is_interactive_terminal() -> bool:
    """判断当前是否运行在可交互终端中。

    Returns:
        标准输入与标准输出均为 TTY 时为 ``True``；CI、重定向或管道下为 ``False``，
        调用方据此决定是询问用户还是退回默认值。
    """
    return bool(sys.stdin.isatty() and sys.stdout.isatty())


def _marker_path(target_dir: Path) -> Path:
    """返回技能目标目录下的受管标记文件路径。

    Args:
        target_dir: 技能安装目录。

    Returns:
        ``<target_dir>/.ztxexp-skill.json`` 一类固定名称的路径（不保证存在）。
    """
    return target_dir / SKILL_MARKER_FILENAME


def _load_json(path: Path) -> dict[str, object] | None:
    """读取 JSON 文件，任何读取或解析失败都视为"没有标记"。

    Args:
        path: 待读取的文件路径。

    Returns:
        解析出的字典；文件不存在、内容非 UTF-8、不是合法 JSON 或顶层不是对象时
        返回 ``None``，让调用方走"未受管"分支，而不是让 CLI 直接崩掉。
    """
    try:
        data = utils.load_json(path)
    except Exception:
        return None
    return data if isinstance(data, dict) else None


def _is_managed_target(target_dir: Path) -> bool:
    """判断目标目录是否由 ``ztxexp init-skill`` 安装。

    Args:
        target_dir: 技能安装目录。

    Returns:
        标记文件中 ``skill_name`` 与 ``installed_by`` 同时匹配内置技能时为 ``True``；
        标记缺失或字段不匹配时为 ``False``（调用方据此拒绝覆盖/删除用户自建目录）。
    """
    marker = _load_json(_marker_path(target_dir))
    if marker is None:
        return False
    return (
        marker.get("skill_name") == SKILL_NAME
        and marker.get("installed_by") == "ztxexp init-skill"
    )


def _read_text(path: Path) -> str:
    """读取文本文件，不存在时返回空串。

    Args:
        path: 待读取的文件路径。

    Returns:
        UTF-8 解码后的内容；文件不存在时返回 ``""``，使"新建"与"更新"可以共用
        diff 逻辑。
    """
    if not path.exists():
        return ""
    return path.read_text(encoding="utf-8")


def _dump_marker(language: SkillLanguage, installed_at: str) -> str:
    """生成受管标记文件内容。

    Args:
        language: 本次安装使用的语言，后续 ``init-skill`` 据此判断是否需要重写。
        installed_at: UTC 时间戳字符串，由调用方生成以便同批目标共用同一时刻。

    Returns:
        带缩进、含中文原样字符、以换行结尾的 JSON 文本。
    """
    payload = {
        "skill_name": SKILL_NAME,
        "installed_by": "ztxexp init-skill",
        "version": __version__,
        "language": language,
        "installed_at": installed_at,
    }
    return json.dumps(payload, ensure_ascii=False, indent=2) + "\n"


def init_skill(
    project_root: str | Path | None = None,
    target_mode: SkillTargetMode = "skills",
    language: SkillLanguage = "bilingual",
    dry_run: bool = False,
    force: bool = False,
) -> SkillOperationResult:
    """在目标目录中安装或更新内置技能文件。

    Args:
        project_root: 项目根目录，``None`` 表示当前工作目录。
        target_mode: 安装位置，见 ``resolve_skill_targets``。
        language: SKILL.md 语言。
        dry_run: 为 ``True`` 时不写盘，``action`` 前缀变成 ``would_``。
        force: 为 ``True`` 时允许覆盖没有受管标记的已有目录。

    Returns:
        ``SkillOperationResult``，每个目标目录一条子结果，``action`` 取
        create/update/unchanged/skipped_unmanaged（dry-run 时加 ``would_`` 前缀）。

    Raises:
        ValueError: 项目根目录非法、``target_mode`` 或 ``language`` 不受支持。
    """
    root = resolve_project_root(project_root)
    targets = resolve_skill_targets(root, target_mode)

    expected_skill_md = render_skill_markdown(language=language)
    expected_openai_yaml = render_openai_yaml()

    op = SkillOperationResult(
        project_root=root,
        target_mode=target_mode,
        dry_run=dry_run,
        results=[],
    )

    for target in targets:
        marker_path = _marker_path(target)
        existed = target.exists()
        managed = _is_managed_target(target) if existed else False

        if existed and not managed and not force:
            op.results.append(
                SkillTargetResult(
                    target_dir=target,
                    action="skipped_unmanaged",
                    changed=False,
                    message="target exists without ztxexp managed marker",
                )
            )
            continue

        old_skill_md = _read_text(target / "SKILL.md")
        old_openai_yaml = _read_text(target / "agents" / "openai.yaml")
        old_marker = _load_json(marker_path) or {}

        old_marker_base = {
            "skill_name": old_marker.get("skill_name"),
            "installed_by": old_marker.get("installed_by"),
            "version": old_marker.get("version"),
            "language": old_marker.get("language"),
        }
        expected_marker_base = {
            "skill_name": SKILL_NAME,
            "installed_by": "ztxexp init-skill",
            "version": __version__,
            "language": language,
        }

        files_changed = (
            old_skill_md != expected_skill_md
            or old_openai_yaml != expected_openai_yaml
            or old_marker_base != expected_marker_base
        )
        changed = (not existed) or files_changed

        if not changed:
            op.results.append(
                SkillTargetResult(
                    target_dir=target,
                    action="unchanged",
                    changed=False,
                )
            )
            continue

        installed_at = utils.utc_now_iso()
        marker_text = _dump_marker(language=language, installed_at=installed_at)
        action = "create" if not existed else "update"

        if not dry_run:
            (target / "agents").mkdir(parents=True, exist_ok=True)
            (target / "SKILL.md").write_text(expected_skill_md, encoding="utf-8")
            (target / "agents" / "openai.yaml").write_text(
                expected_openai_yaml,
                encoding="utf-8",
            )
            marker_path.write_text(marker_text, encoding="utf-8")

        if dry_run:
            action = f"would_{action}"

        op.results.append(
            SkillTargetResult(
                target_dir=target,
                action=action,
                changed=True,
            )
        )

    return op


def remove_skill(
    project_root: str | Path | None = None,
    target_mode: SkillTargetMode = "both",
    dry_run: bool = False,
    force: bool = False,
) -> SkillOperationResult:
    """从目标目录中删除已安装的内置技能。

    Args:
        project_root: 项目根目录，``None`` 表示当前工作目录。
        target_mode: 待删除的位置，缺省为 ``"both"``。
        dry_run: 为 ``True`` 时只返回将执行的动作，不真正删除。
        force: 为 ``True`` 时即使目录没有受管标记也删除。

    Returns:
        ``SkillOperationResult``，每个目标一条子结果，``action`` 取
        removed/not_found/skipped_unmanaged（dry-run 时加 ``would_`` 前缀）。

    Raises:
        ValueError: 项目根目录非法或 ``target_mode`` 不受支持。

    副作用:
        非 dry-run 时用 ``shutil.rmtree`` 整目录删除 ``<target>``，只应作用于受管目录。
    """
    root = resolve_project_root(project_root)
    targets = resolve_skill_targets(root, target_mode)

    op = SkillOperationResult(
        project_root=root,
        target_mode=target_mode,
        dry_run=dry_run,
        results=[],
    )

    for target in targets:
        if not target.exists():
            op.results.append(
                SkillTargetResult(
                    target_dir=target,
                    action="not_found",
                    changed=False,
                )
            )
            continue

        managed = _is_managed_target(target)
        if not managed and not force:
            op.results.append(
                SkillTargetResult(
                    target_dir=target,
                    action="skipped_unmanaged",
                    changed=False,
                    message="target exists without ztxexp managed marker",
                )
            )
            continue

        action = "removed"
        if dry_run:
            action = "would_remove"
        else:
            shutil.rmtree(target)

        op.results.append(
            SkillTargetResult(
                target_dir=target,
                action=action,
                changed=True,
            )
        )

    return op
