"""ztxexp 命令行入口。

本模块只负责参数解析、输出排版与退出码，业务实现全部下沉到
``ztxexp.vibe`` / ``ztxexp.skill`` / ``ztxexp.template_wizard``，
便于这些逻辑被测试直接调用而不经过命令行。
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from ztxexp.skill import (
    SUPPORTED_SKILL_LANGUAGES,
    SUPPORTED_SKILL_TARGETS,
    choose_target_mode_interactive,
    init_skill,
    is_interactive_terminal,
    remove_skill,
    render_openai_yaml,
    show_skill,
)
from ztxexp.template_wizard import (
    ask_template_questions,
    build_template_plan,
    check_init_prerequisites,
    create_template_scaffold,
)
from ztxexp.template_wizard import (
    is_interactive_terminal as is_template_interactive_terminal,
)
from ztxexp.template_wizard import (
    resolve_project_root as resolve_template_project_root,
)
from ztxexp.vibe import (
    SUPPORTED_LANGUAGES,
    SUPPORTED_PROFILES,
    init_vibe,
    remove_vibe,
    show_vibe,
)


def build_parser() -> argparse.ArgumentParser:
    """构建 CLI 参数解析器。

    Returns:
        已注册全部子命令（init-vibe/show-vibe/remove-vibe/init-skill/
        show-skill/remove-skill/init-template）的解析器；``command``
        为必填位置参数。
    """
    parser = argparse.ArgumentParser(prog="ztxexp", description="ztxexp command line tools")
    subparsers = parser.add_subparsers(dest="command", required=True)

    common_rw = argparse.ArgumentParser(add_help=False)
    common_rw.add_argument(
        "--project-root",
        type=str,
        default=None,
        help="Target project root directory. Default: current working directory.",
    )
    common_rw.add_argument(
        "--agents-file",
        type=str,
        default=None,
        help="Explicit AGENTS file path. Relative paths are resolved from project root.",
    )
    common_rw.add_argument(
        "--dry-run",
        action="store_true",
        help="Preview changes only and do not write files.",
    )

    init_parser = subparsers.add_parser(
        "init-vibe",
        parents=[common_rw],
        help="Initialize or update ztxexp managed agent block.",
    )
    init_parser.add_argument(
        "--profile",
        choices=SUPPORTED_PROFILES,
        default="webcoding",
        help="Agent profile. Default: webcoding.",
    )
    init_parser.add_argument(
        "--language",
        choices=SUPPORTED_LANGUAGES,
        default="bilingual",
        help="Rendered block language. Default: bilingual.",
    )

    show_parser = subparsers.add_parser(
        "show-vibe",
        help="Show the managed agent block content.",
    )
    show_parser.add_argument(
        "--profile",
        choices=SUPPORTED_PROFILES,
        default="webcoding",
        help="Agent profile. Default: webcoding.",
    )
    show_parser.add_argument(
        "--language",
        choices=SUPPORTED_LANGUAGES,
        default="bilingual",
        help="Rendered block language. Default: bilingual.",
    )

    subparsers.add_parser(
        "remove-vibe",
        parents=[common_rw],
        help="Remove ztxexp managed agent block from AGENTS file.",
    )

    skill_common = argparse.ArgumentParser(add_help=False)
    skill_common.add_argument(
        "--project-root",
        type=str,
        default=None,
        help="Target project root directory. Default: current working directory.",
    )
    skill_common.add_argument(
        "--target",
        choices=SUPPORTED_SKILL_TARGETS,
        default=None,
        help="Skill install target: skills/codex/both.",
    )
    skill_common.add_argument(
        "--dry-run",
        action="store_true",
        help="Preview changes only and do not write files.",
    )
    skill_common.add_argument(
        "--force",
        action="store_true",
        help="Allow overwrite/remove unmanaged target directories.",
    )

    init_skill_parser = subparsers.add_parser(
        "init-skill",
        parents=[skill_common],
        help="Install or update built-in ztx-exp-manager skill in target project.",
    )
    init_skill_parser.add_argument(
        "--language",
        choices=SUPPORTED_SKILL_LANGUAGES,
        default="bilingual",
        help="Skill markdown language. Default: bilingual.",
    )
    init_skill_parser.add_argument(
        "--no-interactive",
        action="store_true",
        help="Disable interactive target selection and fall back to default target.",
    )

    show_skill_parser = subparsers.add_parser(
        "show-skill",
        help="Show built-in ztx-exp-manager skill content.",
    )
    show_skill_parser.add_argument(
        "--language",
        choices=SUPPORTED_SKILL_LANGUAGES,
        default="bilingual",
        help="Skill markdown language. Default: bilingual.",
    )
    show_skill_parser.add_argument(
        "--with-openai",
        action="store_true",
        help="Also print agents/openai.yaml preview.",
    )

    subparsers.add_parser(
        "remove-skill",
        parents=[skill_common],
        help="Remove installed ztx-exp-manager skill from target project.",
    )

    init_template_parser = subparsers.add_parser(
        "init-template",
        help="Interactive command-line template wizard for experiment scaffold generation.",
    )
    init_template_parser.add_argument(
        "--project-root",
        type=str,
        default=None,
        help="Target project root directory. Default: current working directory.",
    )
    init_template_parser.add_argument(
        "--name",
        type=str,
        default=None,
        help="Experiment template name. If omitted, interactive mode asks for it.",
    )
    init_template_parser.add_argument(
        "--output-dir",
        type=str,
        default=None,
        help="Output root directory. Default: <project-root>/experiments.",
    )
    init_template_parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Preview generated scaffold without writing files.",
    )
    init_template_parser.add_argument(
        "--no-interactive",
        action="store_true",
        help="Disable questionnaire prompts. Requires --name.",
    )
    init_template_parser.add_argument(
        "--force",
        action="store_true",
        help="Allow overwrite when target template directory exists and is unmanaged.",
    )
    init_template_parser.add_argument(
        "--yes",
        action="store_true",
        help="Use recommended defaults for all wizard questions.",
    )

    return parser


def _print_result_summary(command: str, target: Path, action: str, changed: bool) -> None:
    """按 ``[command] key=value`` 格式打印一次文件操作的摘要。

    Args:
        command: 子命令名，作为每行日志的前缀。
        target: 实际被读写的文件路径。
        action: 操作类型（create/update/unchanged/remove 等），由调用方决定。
        changed: 内容是否真的发生变化；``--dry-run`` 下同样会反映"将会变化"。
    """
    print(f"[{command}] target={target}")
    print(f"[{command}] action={action}, changed={changed}")


def _print_skill_results(command: str, result) -> None:
    """打印 skill 类命令的汇总行。

    Args:
        command: 子命令名，用于给每行加前缀。
        result: ``SkillOperationResult``，提供 ``project_root``/``target_mode``/
            ``dry_run`` 字段与 ``summary_lines()``。
    """
    print(
        f"[{command}] project_root={result.project_root}, "
        f"target_mode={result.target_mode}, dry_run={result.dry_run}"
    )
    for line in result.summary_lines():
        print(f"[{command}] {line}")


def _print_template_result(command: str, result) -> None:
    """打印模板脚手架命令的汇总行。

    Args:
        command: 子命令名，用于给每行加前缀。
        result: 提供 ``summary_lines()`` 的模板创建结果对象。
    """
    for line in result.summary_lines():
        print(f"[{command}] {line}")


def _handle_init_vibe(args: argparse.Namespace) -> int:
    """执行 ``init-vibe``：在目标项目的 AGENTS 文件中写入或更新受管区块。

    Args:
        args: 已解析的命令行命名空间，需要 ``project_root``/``agents_file``/
            ``profile``/``language``/``dry_run`` 字段。

    Returns:
        始终为 0；``--dry-run`` 时只打印 diff，不落盘。
    """
    result = init_vibe(
        project_root=args.project_root,
        agents_file=args.agents_file,
        profile=args.profile,
        language=args.language,
        dry_run=args.dry_run,
    )
    _print_result_summary("init-vibe", result.target_file, result.action, result.changed)
    print(f"[init-vibe] profile={args.profile}, language={args.language}, dry_run={args.dry_run}")
    if args.dry_run:
        diff = result.diff_text()
        print(diff if diff else "[init-vibe] no changes")
    return 0


def _handle_show_vibe(args: argparse.Namespace) -> int:
    """执行 ``show-vibe``：把受管区块内容打印到标准输出，不触碰文件。

    Args:
        args: 需要 ``profile``/``language`` 字段。

    Returns:
        始终为 0。
    """
    print(show_vibe(profile=args.profile, language=args.language))
    return 0


def _handle_remove_vibe(args: argparse.Namespace) -> int:
    """执行 ``remove-vibe``：从目标 AGENTS 文件中删除受管区块。

    Args:
        args: 需要 ``project_root``/``agents_file``/``dry_run`` 字段。

    Returns:
        始终为 0；``--dry-run`` 时只打印 diff。
    """
    result = remove_vibe(
        project_root=args.project_root,
        agents_file=args.agents_file,
        dry_run=args.dry_run,
    )
    _print_result_summary("remove-vibe", result.target_file, result.action, result.changed)
    if args.dry_run:
        diff = result.diff_text()
        print(diff if diff else "[remove-vibe] no changes")
    return 0


def _resolve_init_skill_target(args: argparse.Namespace) -> str:
    """决定 ``init-skill`` 的写入目标模式。

    Args:
        args: 需要 ``target`` 与 ``no_interactive`` 字段。

    Returns:
        ``"skills"``/``"agents"``/``"both"`` 之一。显式传入优先；否则在可交互
        终端里询问用户，非交互环境退化为 ``"skills"`` 并打印提示。
    """
    if args.target:
        return args.target
    if args.no_interactive or not is_interactive_terminal():
        print("[init-skill] interactive prompt disabled, defaulting target to 'skills'.")
        return "skills"
    return choose_target_mode_interactive()


def _handle_init_skill(args: argparse.Namespace) -> int:
    """执行 ``init-skill``：按目标模式生成技能说明文件。

    Args:
        args: 需要 ``project_root``/``target``/``language``/``dry_run``/``force``
            字段。

    Returns:
        始终为 0。
    """
    target_mode = _resolve_init_skill_target(args)
    result = init_skill(
        project_root=args.project_root,
        target_mode=target_mode,
        language=args.language,
        dry_run=args.dry_run,
        force=args.force,
    )
    _print_skill_results("init-skill", result)
    return 0


def _handle_show_skill(args: argparse.Namespace) -> int:
    """执行 ``show-skill``：打印技能说明；``--with-openai`` 时附带 OpenAI 适配 YAML。

    Args:
        args: 需要 ``language``/``with_openai`` 字段。

    Returns:
        始终为 0。
    """
    print(show_skill(language=args.language).rstrip())
    if args.with_openai:
        print("\n# agents/openai.yaml\n")
        print(render_openai_yaml().rstrip())
    return 0


def _handle_remove_skill(args: argparse.Namespace) -> int:
    """执行 ``remove-skill``：删除已生成的技能说明文件。

    Args:
        args: 需要 ``project_root``/``target``/``dry_run``/``force`` 字段；
            ``target`` 缺省时按 ``"both"`` 处理。

    Returns:
        始终为 0。
    """
    target_mode = args.target or "both"
    result = remove_skill(
        project_root=args.project_root,
        target_mode=target_mode,
        dry_run=args.dry_run,
        force=args.force,
    )
    _print_skill_results("remove-skill", result)
    return 0


def _handle_init_template(args: argparse.Namespace) -> int:
    """执行 ``init-template``：交互或按默认值收集答案后创建实验模板脚手架。

    Args:
        args: 需要 ``project_root``/``name``/``output_dir``/``no_interactive``/
            ``yes``/``dry_run``/``force`` 字段。

    Returns:
        始终为 0。

    Raises:
        ValueError: ``--no-interactive`` 缺少 ``--name``，或非交互环境既无
            ``--name`` 也无法询问用户时抛出，由 ``main`` 转成退出码 1。
    """
    project_root = resolve_template_project_root(args.project_root)

    if args.no_interactive and not args.name:
        raise ValueError("`--no-interactive` requires `--name`.")

    if args.no_interactive:
        answers = ask_template_questions(name=args.name, yes=True)
    elif args.yes:
        answers = ask_template_questions(name=args.name, yes=True)
    elif is_template_interactive_terminal():
        answers = ask_template_questions(name=args.name, yes=False)
    else:
        if not args.name:
            raise ValueError(
                "interactive terminal unavailable; provide `--name` with `--no-interactive`."
            )
        print(
            "[init-template] interactive terminal unavailable, "
            "using recommended defaults with provided --name."
        )
        answers = ask_template_questions(name=args.name, yes=True)

    warnings = check_init_prerequisites(project_root)
    for warning in warnings:
        print(f"[init-template] warning={warning}")

    plan = build_template_plan(
        answers=answers,
        project_root=project_root,
        output_dir=args.output_dir,
    )
    result = create_template_scaffold(
        plan=plan,
        answers=answers,
        dry_run=args.dry_run,
        force=args.force,
        warnings=warnings,
    )
    _print_template_result("init-template", result)
    return 0


def main(argv: list[str] | None = None) -> int:
    """CLI 入口：解析参数、分发到子命令处理器并转换为进程退出码。

    Args:
        argv: 参数列表，``None`` 表示取 ``sys.argv[1:]``（便于测试注入）。

    Returns:
        成功为 0；业务层 ``ValueError`` 统一打印到 stderr 并返回 1；
        argparse 自身错误仍走其默认的退出码 2。
    """
    parser = build_parser()
    args = parser.parse_args(argv)

    try:
        if args.command == "init-vibe":
            return _handle_init_vibe(args)
        if args.command == "show-vibe":
            return _handle_show_vibe(args)
        if args.command == "remove-vibe":
            return _handle_remove_vibe(args)
        if args.command == "init-skill":
            return _handle_init_skill(args)
        if args.command == "show-skill":
            return _handle_show_skill(args)
        if args.command == "remove-skill":
            return _handle_remove_skill(args)
        if args.command == "init-template":
            return _handle_init_template(args)
        parser.error(f"Unknown command: {args.command}")
        return 2
    except ValueError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
