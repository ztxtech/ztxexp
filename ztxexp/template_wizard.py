"""``ztxexp init-template`` 的交互式模板向导。

提供命令行问卷与脚手架生成：先收集项目名、模块划分、tracker 等答案，
再由 ``build_template_plan`` 规划出文件清单、``create_template_scaffold`` 落盘。
生成结果是可直接运行 ``python main.py`` 的实验模板工程。
"""

from __future__ import annotations

import json
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Literal

from ztxexp import __version__, utils
from ztxexp.skill import SKILL_NAME
from ztxexp.vibe import END_MARKER, START_MARKER

SUPPORTED_RUN_MODES = ("sequential", "process_pool", "joblib", "dynamic")
SUPPORTED_METRIC_MODES = ("final_only", "final_plus_stream")
SUPPORTED_TRACKERS = ("none", "jsonl", "mlflow", "wandb")

PRESET_MODULES = ("data", "model", "train", "eval", "infer", "deploy")

TEMPLATE_MARKER_FILENAME = ".ztxexp-managed-template.json"

RunMode = Literal["sequential", "process_pool", "joblib", "dynamic"]
MetricMode = Literal["final_only", "final_plus_stream"]
TrackerMode = Literal["none", "jsonl", "mlflow", "wandb"]


@dataclass(slots=True)
class TemplateAnswers:
    """模板向导收集到的答案集合。

    该对象是问卷与脚手架生成之间的唯一数据契约：``ask_template_questions``
    产出它，``render_template_script`` / ``render_base_config`` / ``create_template_scaffold``
    消费它。字段均为已归一化的值（实验名经 ``_sanitize_identifier`` 清洗，
    枚举字段取自 ``SUPPORTED_*`` 常量）。

    Attributes:
        experiment_name: 实验名，同时作为生成目录名与默认 results 根目录后缀。
        ablation: 是否追加消融分支（``pipeline.variants``）。
        with_models_dir: 是否生成 ``models/`` 目录（带 ``.gitkeep``）。
        modules: 需要生成的模块名列表，至少包含一个元素。
        mode: 执行模式，取自 ``SUPPORTED_RUN_MODES``。
        metric_mode: 指标记录方式，``final_plus_stream`` 会额外生成流式打点代码。
        tracker: 追踪器类型，``none`` 表示不生成 track 调用。
    """

    experiment_name: str
    ablation: bool
    with_models_dir: bool
    modules: list[str]
    mode: RunMode
    metric_mode: MetricMode
    tracker: TrackerMode


@dataclass(slots=True)
class TemplateRenderResult:
    """模板脚手架生成结果。

    ``action`` 是给 CLI 直接打印的机器可读状态，取值：
    ``create`` / ``update`` / ``unchanged``，以及 ``dry_run=True`` 时的
    ``would_create`` / ``would_update``。调用方可据此判断是否真正写盘。

    Attributes:
        template_dir: 模板目录的绝对路径。
        action: 本次操作的动作标签，见上。
        changed: 是否存在需要写入的差异（内容相同则视为未变化）。
        dry_run: 是否只是预演、未真正写盘。
        warnings: 前置检查提示信息，仅作建议，不阻断生成。
        files: 计划写入的文件路径列表（dry run 下同样列出）。
    """

    template_dir: Path
    action: str
    changed: bool
    dry_run: bool
    warnings: list[str] = field(default_factory=list)
    files: list[Path] = field(default_factory=list)

    def summary_lines(self) -> list[str]:
        """把渲染结果展开成 CLI 逐行输出的文本。

        首行是 ``key=value`` 形式的概要，其后按需追加 ``warning=`` 与
        ``file=`` 行；文件名含空格或非 ASCII 字符时保持原样，不做转义。

        Returns:
            list[str]: 可直接逐行打印的文本列表，首行必定存在。
        """
        lines = [
            (
                f"template_dir={self.template_dir}, action={self.action}, "
                f"changed={self.changed}, dry_run={self.dry_run}"
            )
        ]
        if self.warnings:
            for warning in self.warnings:
                lines.append(f"warning={warning}")
        if self.files:
            lines.append(f"files={len(self.files)}")
            for file_path in self.files:
                lines.append(f"file={file_path}")
        return lines


def is_interactive_terminal() -> bool:
    """判断当前进程的 stdin 与 stdout 是否都连着交互式终端。

    仅供 CLI 决定是否进入提问流程。两者必须同时是 TTY：重定向了标准输入
    （例如管道喂答案）或输出被重定向到文件时都返回 False，避免问卷把提示
    写进日志。

    Returns:
        bool: stdin 与 stdout 均为 TTY 时为 True。
    """
    return bool(sys.stdin.isatty() and sys.stdout.isatty())


def resolve_project_root(project_root: str | Path | None) -> Path:
    """解析并校验模板工程的根目录。

    未提供路径时回退到当前工作目录；返回值一定是已展开 ``~``、已解析符号
    链接与 ``..`` 的绝对路径，方便后续拼接 ``experiments/`` 时口径一致。

    Args:
        project_root: 用户传入的根目录；None 表示使用 ``Path.cwd()``。

    Returns:
        Path: 已解析的绝对目录路径。

    Raises:
        ValueError: 路径存在但不是目录，或路径不存在。这里刻意不自动创建
            目录，避免敲错路径时在磁盘上留下一堆空目录。
    """
    root = Path.cwd() if project_root is None else Path(project_root)
    root = root.expanduser().resolve()
    if root.exists() and not root.is_dir():
        raise ValueError(f"project root is not a directory: {root}")
    if not root.exists():
        raise ValueError(f"project root does not exist: {root}")
    return root


def _sanitize_identifier(value: str, default: str) -> str:
    """把用户输入清洗成可安全用作模块名、目录名与函数名后缀的标识符。

    规则：去首尾空白 → 空串回退 default → ``-`` 与空格转下划线 → 丢弃
    非字母数字下划线字符 → 去首尾下划线 → 仍为空回退 default → 数字开头
    补 ``m_`` 前缀 → 整体转小写。清洗结果直接参与 ``modules/<name>/`` 与
    ``def module_<name>`` 的生成，因此必须保证是合法 Python 标识符。

    Args:
        value: 原始输入文本。
        default: 清洗后为空时使用的兜底标识符，由调用方保证本身合法。

    Returns:
        str: 全小写、仅含 ``[a-z0-9_]``、不以数字开头的标识符。
    """
    text = value.strip()
    if not text:
        text = default
    text = text.replace("-", "_").replace(" ", "_")
    cleaned = "".join(ch for ch in text if ch.isalnum() or ch == "_")
    cleaned = cleaned.strip("_")
    if not cleaned:
        return default
    if cleaned[0].isdigit():
        cleaned = f"m_{cleaned}"
    return cleaned.lower()


def _ask_text(
    prompt: str,
    default: str,
    input_fn: Callable[[str], str],
) -> str:
    """读取一行文本输入，空输入时返回默认值。

    Args:
        prompt: 展示给用户的提示语，不带方括号部分。
        default: 用户直接回车时采用的默认值。
        input_fn: 注入的输入函数，测试时替换成脚本化应答。

    Returns:
        str: 去除首尾空白的输入内容，或 default。
    """
    raw = input_fn(f"{prompt} [默认: {default}] ").strip()
    return raw if raw else default


def _ask_yes_no(
    prompt: str,
    default: bool,
    input_fn: Callable[[str], str],
) -> bool:
    """读取一个是/否回答。

    提示语中的 ``Y/n`` / ``y/N`` 由默认值决定大小写。可识别的肯定回答为
    ``y`` / ``yes`` / ``1`` / ``true``（大小写不敏感），空输入返回 default，
    其余任何输入都视为否定，不做二次追问。

    Args:
        prompt: 展示给用户的提示语。
        default: 直接回车时采用的默认值。
        input_fn: 注入的输入函数，测试时替换成脚本化应答。

    Returns:
        bool: 归一化后的布尔回答。
    """
    hint = "Y/n" if default else "y/N"
    raw = input_fn(f"{prompt} ({hint}) ").strip().lower()
    if not raw:
        return default
    return raw in {"y", "yes", "1", "true"}


def _ask_choice(
    title: str,
    options: tuple[str, ...],
    default_index: int,
    input_fn: Callable[[str], str],
) -> str:
    """让用户从固定选项列表中单选一项。

    依次打印标题与带序号的选项（默认项标注"（默认）"），接受三种输入：
    序号、选项原文、空输入。非法输入不会重问，而是打印提示并回退默认项，
    保证脚本化运行不会卡住。副作用：直接向 stdout 打印标题与选项。

    Args:
        title: 选项组的标题文本。
        options: 候选值，顺序即展示顺序，不允许为空。
        default_index: 默认项的 1 基序号，须落在 ``1..len(options)`` 内。
        input_fn: 注入的输入函数，测试时替换成脚本化应答。

    Returns:
        str: 选中的选项原文（一定属于 options）。
    """
    print(title)
    for idx, option in enumerate(options, start=1):
        marker = " (默认)" if idx == default_index else ""
        print(f"  {idx}) {option}{marker}")
    raw = input_fn(f"请输入选项 [1-{len(options)}]: ").strip()
    if not raw:
        return options[default_index - 1]
    if raw.isdigit():
        pos = int(raw)
        if 1 <= pos <= len(options):
            return options[pos - 1]
    if raw in options:
        return raw
    print("输入无效，已回退到默认值。")
    return options[default_index - 1]


def _collect_modules_interactive(input_fn: Callable[[str], str]) -> list[str]:
    """交互式收集模块列表：预置模块多选 + 可选自定义模块。

    预置模块按 ``PRESET_MODULES`` 编号展示，默认选中前 4 个。用户既可填
    编号也可填模块名；自定义模块同样支持两种写法。结果按首次出现顺序去重
    并逐个清洗，因此重复输入不会产生重复目录。追加自定义模块一步允许留空。
    副作用：直接向 stdout 打印提示与预置模块清单。

    Args:
        input_fn: 注入的输入函数，测试时替换成脚本化应答。

    Returns:
        list[str]: 去重后的模块标识符列表；一个都没解析出来时返回
            ``["data", "model", "train", "eval"]``。
    """
    print("4) 需要哪些模块？可多选（逗号分隔）")
    for idx, module in enumerate(PRESET_MODULES, start=1):
        default_mark = " (默认)" if idx <= 4 else ""
        print(f"  {idx}) {module}{default_mark}")

    raw = input_fn("请输入预置模块编号（默认 1,2,3,4）: ").strip()
    if not raw:
        picked = ["data", "model", "train", "eval"]
    else:
        picked = []
        for token in raw.split(","):
            item = token.strip()
            if not item:
                continue
            if item.isdigit():
                pos = int(item)
                if 1 <= pos <= len(PRESET_MODULES):
                    picked.append(PRESET_MODULES[pos - 1])
            elif item in PRESET_MODULES:
                picked.append(item)

    custom_raw = input_fn("可选：追加自定义模块（逗号分隔，留空跳过）: ").strip()
    custom = []
    if custom_raw:
        custom = [_sanitize_identifier(token, default="module") for token in custom_raw.split(",")]

    ordered = []
    for module in [*picked, *custom]:
        name = _sanitize_identifier(module, default="module")
        if name not in ordered:
            ordered.append(name)
    return ordered or ["data", "model", "train", "eval"]


def ask_template_questions(
    name: str | None = None,
    yes: bool = False,
    input_fn: Callable[[str], str] | None = None,
) -> TemplateAnswers:
    """交互式提问并返回归一化后的答案。

    ``yes=True`` 时完全跳过提问（非交互场景、CI、``--yes``），直接返回推荐
    默认组合；否则依次询问实验名、消融、models 目录、模块、执行模式、指标
    方式与追踪器共 7 项。所有文本输入都会经过 ``_sanitize_identifier`` 清洗。

    Args:
        name: 预设实验名；None 或清洗后为空时回退 ``my_experiment``。
        yes: 为 True 时使用推荐默认值，不读取任何输入。
        input_fn: 注入的输入函数；None 时使用内置 ``input``。

    Returns:
        TemplateAnswers: 字段全部已归一化的答案对象。
    """
    if input_fn is None:
        input_fn = input

    default_name = _sanitize_identifier(name or "my_experiment", default="my_experiment")
    if yes:
        return TemplateAnswers(
            experiment_name=default_name,
            ablation=False,
            with_models_dir=True,
            modules=["data", "model", "train", "eval"],
            mode="sequential",
            metric_mode="final_plus_stream",
            tracker="jsonl",
        )

    experiment_name = _sanitize_identifier(
        _ask_text("1) 实验名称", default_name, input_fn=input_fn),
        default="my_experiment",
    )
    ablation = _ask_yes_no("2) 是否进行消融实验？", default=False, input_fn=input_fn)
    with_models_dir = _ask_yes_no("3) 是否生成 models 目录？", default=True, input_fn=input_fn)
    modules = _collect_modules_interactive(input_fn=input_fn)
    mode = _ask_choice(
        "5) 执行模式：",
        options=SUPPORTED_RUN_MODES,
        default_index=1,
        input_fn=input_fn,
    )
    metric_mode = _ask_choice(
        "6) 指标记录方式：",
        options=SUPPORTED_METRIC_MODES,
        default_index=2,
        input_fn=input_fn,
    )
    tracker = _ask_choice(
        "7) 追踪器：",
        options=SUPPORTED_TRACKERS,
        default_index=2,
        input_fn=input_fn,
    )

    return TemplateAnswers(
        experiment_name=experiment_name,
        ablation=ablation,
        with_models_dir=with_models_dir,
        modules=modules,
        mode=mode,  # type: ignore[arg-type]
        metric_mode=metric_mode,  # type: ignore[arg-type]
        tracker=tracker,  # type: ignore[arg-type]
    )


def check_init_prerequisites(project_root: Path) -> list[str]:
    """检查可选前置条件并返回提示信息。

    检查项：``AGENTS.md``（三种大小写写法）中是否存在 vibe 受管区块、
    ``skills/`` 或 ``.codex/skills/`` 下是否已安装 ``ztx-exp-manager``
    技能。缺失只产生建议文案，不抛异常、不阻断模板生成——模板本身不依赖
    这两者也能跑起来。

    Args:
        project_root: 已解析的工程根目录。

    Returns:
        list[str]: 建议执行的命令提示；全部满足时为空列表。
    """
    warnings: list[str] = []

    vibe_ok = False
    for filename in ("AGENTS.md", "agents.md", "agents.MD"):
        path = project_root / filename
        if not path.exists():
            continue
        text = path.read_text(encoding="utf-8")
        if START_MARKER in text and END_MARKER in text:
            vibe_ok = True
            break

    if not vibe_ok:
        warnings.append(
            "未检测到 vibe 受管区块，建议先执行: ztxexp init-vibe"
        )

    skill_candidates = [
        project_root / "skills" / SKILL_NAME / "SKILL.md",
        project_root / ".codex" / "skills" / SKILL_NAME / "SKILL.md",
    ]
    if not any(path.exists() for path in skill_candidates):
        warnings.append(
            "未检测到 ztx-exp-manager skill，建议先执行: ztxexp init-skill"
        )

    return warnings


def render_base_config(answers: TemplateAnswers) -> dict[str, object]:
    """由答案渲染 ``configs/base.json`` 的内容。

    生成脚本启动时读回该文件作为 ``ExperimentPipeline`` 的 base_config，
    因此这里的字段名即模板工程的配置契约，改动需同步 ``docs`` 与模板测试。

    Args:
        answers: 问卷答案。

    Returns:
        dict[str, object]: 可直接 ``json.dumps`` 的配置字典，``seed`` 固定 42
            以保证模板样例可复现。
    """
    return {
        "experiment_name": answers.experiment_name,
        "seed": 42,
        "ablation": answers.ablation,
        "with_models_dir": answers.with_models_dir,
        "modules": answers.modules,
        "default_mode": answers.mode,
        "metric_mode": answers.metric_mode,
        "tracker": answers.tracker,
    }


def _render_module_stubs(modules: list[str]) -> tuple[str, str]:
    """为每个模块生成占位函数定义，以及 ``exp_fn`` 中的调用片段。

    生成的两段代码缩进层级不同：函数定义放在模块顶层，调用片段嵌入
    ``exp_fn`` 函数体内（4 空格缩进）。

    Args:
        modules: 模块标识符列表，元素会被再次清洗并转成 ``module_<name>``。

    Returns:
        tuple[str, str]: ``(函数定义块, 调用片段)``；modules 为空时两者均为
            空字符串。
    """
    blocks = []
    calls = []
    for module in modules:
        fn_name = f"module_{_sanitize_identifier(module, default='module')}"
        blocks.append(
            "\n".join(
                [
                    f"def {fn_name}(ctx: RunContext) -> None:",
                    f'    """TODO: implement `{module}` module logic."""',
                    "    _ = ctx",
                    "",
                ]
            )
        )
        calls.append(f"    {fn_name}(ctx)")

    return ("\n".join(blocks).rstrip(), "\n".join(calls) if calls else "    pass")


def _render_tracker_snippet(tracker: TrackerMode, experiment_name: str) -> str:
    """按追踪器类型生成 ``pipeline.track(...)`` 调用片段。

    ``none`` 返回空串；``jsonl`` 无需额外参数；``mlflow`` 用
    ``experiment_name``、``wandb`` 用 ``project`` 承载名称，均以
    ``<实验名>_template`` 命名，避免与用户自有实验混在同一命名空间。

    Args:
        tracker: 追踪器类型。
        experiment_name: 已清洗的实验名，用作 tracker 侧命名。

    Returns:
        str: 缩进为 4 空格的代码片段，已包含行尾换行；``none`` 时为空串。
    """
    if tracker == "none":
        return ""
    if tracker == "jsonl":
        return '    pipeline = pipeline.track("jsonl")\n'
    if tracker == "mlflow":
        return (
            '    pipeline = pipeline.track(\n'
            '        "mlflow",\n'
            f'        experiment_name="{experiment_name}_template",\n'
            "    )\n"
        )
    return (
        '    pipeline = pipeline.track(\n'
        '        "wandb",\n'
        f'        project="{experiment_name}_template",\n'
        "    )\n"
    )


def render_template_script(answers: TemplateAnswers) -> str:
    """渲染主脚本 ``main_experiment.py`` 的完整源码。

    按答案拼装出：``exp_fn`` 样例、模块占位函数、可选的消融分支与流式打点、
    追踪器片段，以及 run/analyze/clean 三个子命令的 ``argparse`` 入口。
    输出是纯文本，不做语法校验——模板本身的正确性由模板工程测试保证。

    Args:
        answers: 问卷答案，决定生成哪些片段。

    Returns:
        str: 可直接写盘的 Python 源码，末尾带换行。
    """
    module_stubs, module_calls = _render_module_stubs(answers.modules)

    ablation_snippet = ""
    if answers.ablation:
        ablation_snippet = (
            "    pipeline = pipeline.variants([\n"
            '        {"ablation_branch": "baseline", "use_optional_block": True},\n'
            '        {"ablation_branch": "no_optional_block", "use_optional_block": False},\n'
            "    ])\n"
        )

    stream_metric_snippet = ""
    if answers.metric_mode == "final_plus_stream":
        stream_metric_snippet = (
            "    ctx.log_metric(step=1, metrics={\"loss\": 0.88}, split=\"train\", phase=\"fit\")\n"
            "    ctx.log_metric(step=2, metrics={\"loss\": 0.73}, split=\"train\", phase=\"fit\")\n"
        )

    tracker_snippet = _render_tracker_snippet(answers.tracker, answers.experiment_name)
    default_results_root = f"./results_{answers.experiment_name}"

    return f'''"""Generated by `ztxexp init-template`."""

from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Any

from ztxexp import ExperimentPipeline, ResultAnalyzer, RunContext


{module_stubs}


def exp_fn(ctx: RunContext) -> dict[str, float] | None:
    """Single experiment function."""
    cfg = ctx.config
    lr = float(cfg.get("lr", 0.001))
{stream_metric_snippet}    artifact_path = Path(ctx.run_dir) / "artifacts" / "summary.txt"
    artifact_path.write_text(
        f"run={{ctx.run_id}}, lr={{lr}}\\n",
        encoding="utf-8",
    )

{module_calls}

    score = max(0.0, 1.0 - lr)
    return {{"score": round(score, 4), "latency_ms": round(120 + lr * 1000, 3)}}


def _load_base_config() -> dict[str, Any]:
    config_path = Path(__file__).resolve().parent / "configs" / "base.json"
    return json.loads(config_path.read_text(encoding="utf-8"))


def build_pipeline(results_root: str) -> ExperimentPipeline:
    base_config = _load_base_config()
    pipeline = (
        ExperimentPipeline(results_root=results_root, base_config=base_config)
        .grid({{"lr": [0.001, 0.01]}})
    )
{ablation_snippet}{tracker_snippet}    return pipeline


def run_experiment(results_root: str, mode: str) -> None:
    summary = build_pipeline(results_root=results_root).run(exp_fn, mode=mode)
    print(summary)


def analyze_results(results_root: str, output_csv: str | None) -> None:
    analyzer = ResultAnalyzer(results_root)
    df = analyzer.to_dataframe(statuses=("succeeded",))
    print(df.head(20))
    if output_csv:
        analyzer.to_csv(output_csv, statuses=("succeeded",))


def clean_results(results_root: str, apply_delete: bool) -> None:
    analyzer = ResultAnalyzer(results_root)
    analyzer.clean_results(
        statuses=("failed", "running", "skipped"),
        dry_run=not apply_delete,
        confirm=False,
    )


def main() -> int:
    parser = argparse.ArgumentParser(description="Generated experiment CLI")
    subparsers = parser.add_subparsers(dest="command", required=True)

    run_parser = subparsers.add_parser("run", help="Run experiments")
    run_parser.add_argument("--results-root", default="{default_results_root}")
    run_parser.add_argument(
        "--mode",
        choices={list(SUPPORTED_RUN_MODES)},
        default="{answers.mode}",
    )

    analyze_parser = subparsers.add_parser("analyze", help="Analyze experiment results")
    analyze_parser.add_argument("--results-root", default="{default_results_root}")
    analyze_parser.add_argument("--output-csv", default=None)

    clean_parser = subparsers.add_parser("clean", help="Clean failed/skipped/running runs")
    clean_parser.add_argument("--results-root", default="{default_results_root}")
    clean_parser.add_argument("--apply", action="store_true")

    args = parser.parse_args()
    if args.command == "run":
        run_experiment(results_root=args.results_root, mode=args.mode)
        return 0
    if args.command == "analyze":
        analyze_results(results_root=args.results_root, output_csv=args.output_csv)
        return 0
    if args.command == "clean":
        clean_results(results_root=args.results_root, apply_delete=args.apply)
        return 0
    parser.error(f"Unknown command: {{args.command}}")
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
'''


def build_template_plan(
    answers: TemplateAnswers,
    project_root: Path,
    output_dir: str | Path | None = None,
) -> dict[str, object]:
    """把答案折算成脚手架落地路径。

    仅做路径规划、不触碰文件系统（``resolve`` 只读取目录信息）。输出目录
    为相对路径时按 ``project_root`` 展开；模板目录固定为
    ``<输出根>/<实验名>``。

    Args:
        answers: 问卷答案，其中 ``experiment_name`` 决定末级目录名。
        project_root: 已解析的工程根目录。
        output_dir: 输出根目录；None 表示 ``project_root/experiments``。

    Returns:
        dict[str, object]: 含 ``project_root``、``output_root``、
            ``template_dir`` 三个键的规划结果，路径均为绝对路径。
    """
    if output_dir is None:
        out_root = project_root / "experiments"
    else:
        candidate = Path(output_dir).expanduser()
        out_root = candidate if candidate.is_absolute() else project_root / candidate

    out_root = out_root.resolve()
    template_dir = (out_root / answers.experiment_name).resolve()

    return {
        "project_root": project_root,
        "output_root": out_root,
        "template_dir": template_dir,
    }


def _is_managed_template(target_dir: Path) -> bool:
    """判断目标目录是否是 ztxexp 生成并管理的模板目录。

    判定依据是同目录下的标记文件：必须能解析为 JSON，且
    ``installed_by == "ztxexp init-template"``、``experiment_name`` 与目录名
    一致。后者用于发现"目录被改名"的情况——改名后视为用户自有目录，不再
    自动覆盖。

    Args:
        target_dir: 待检查的模板目录。

    Returns:
        bool: 标记文件存在且两个字段都匹配时为 True；标记缺失或损坏时为
            False（调用方会因此要求 ``--force``）。
    """
    marker = utils.load_json(target_dir / TEMPLATE_MARKER_FILENAME)
    if not marker:
        return False
    return (
        marker.get("installed_by") == "ztxexp init-template"
        and marker.get("experiment_name") == target_dir.name
    )


def _render_marker(answers: TemplateAnswers) -> str:
    """渲染受管标记文件的内容。

    标记文件是 ``create_template_scaffold`` 判断"是否可覆盖"的唯一依据，
    因此字段名（尤其 ``installed_by``）与 ``_is_managed_template`` 的判定
    必须保持一致，修改时两边同步。

    Args:
        answers: 问卷答案，取 ``experiment_name``。

    Returns:
        str: 缩进 2 空格、保留非 ASCII 原文的 JSON 文本，末尾带换行。
    """
    payload = {
        "installed_by": "ztxexp init-template",
        "version": __version__,
        "experiment_name": answers.experiment_name,
        "created_at": utils.utc_now_iso(),
    }
    return json.dumps(payload, ensure_ascii=False, indent=2) + "\n"


def create_template_scaffold(
    plan: dict[str, object],
    answers: TemplateAnswers,
    dry_run: bool = False,
    force: bool = False,
    warnings: list[str] | None = None,
) -> TemplateRenderResult:
    """按规划创建（或更新）模板脚手架并写盘。

    先做覆盖保护：目标目录已存在且不含受管标记、又未传 ``force`` 时直接抛
    ``ValueError``，绝不碰用户目录。随后按内容逐文件比对，只有内容变化才算
    ``changed``；全部一致时不写盘、返回 ``unchanged``。``dry_run=True`` 时
    只返回计划，不创建任何目录或文件。

    Args:
        plan: ``build_template_plan`` 的输出，读取其中的 ``template_dir``。
        answers: 问卷答案，决定生成内容。
        dry_run: 为 True 时只预演动作，不写盘。
        force: 为 True 时允许覆盖无受管标记的已存在目录。
        warnings: 透传给结果对象的前置检查提示。

    Returns:
        TemplateRenderResult: 含动作标签、是否变化与文件清单的结果对象。

    Raises:
        ValueError: 目标目录已存在、不是受管模板且未传 ``force``。异常信息
            会提示加 ``--force``，不改动磁盘上的任何内容。

    Side Effects:
        写盘时按需创建父目录并写入全部文件（含标记文件）。
    """
    template_dir = Path(plan["template_dir"])  # type: ignore[arg-type]
    existed = template_dir.exists()

    if existed and not _is_managed_template(template_dir) and not force:
        raise ValueError(
            f"Template directory exists and is unmanaged: {template_dir}. "
            "Use --force to overwrite generated files."
        )

    base_config_payload = (
        json.dumps(render_base_config(answers), ensure_ascii=False, indent=2) + "\n"
    )
    main_script = render_template_script(answers)
    marker_payload = _render_marker(answers)

    files_to_write: dict[Path, str] = {
        template_dir / "main_experiment.py": main_script,
        template_dir / "configs" / "base.json": base_config_payload,
        template_dir / "artifacts" / ".gitkeep": "",
        template_dir / "modules" / "__init__.py": "",
        template_dir / TEMPLATE_MARKER_FILENAME: marker_payload,
    }

    if answers.with_models_dir:
        files_to_write[template_dir / "models" / ".gitkeep"] = ""

    for module in answers.modules:
        module_name = _sanitize_identifier(module, default="module")
        files_to_write[template_dir / "modules" / module_name / "__init__.py"] = (
            f'"""Module stub for `{module_name}`."""\n'
        )

    changed_files: list[Path] = []
    for path, content in files_to_write.items():
        if not path.exists() or path.read_text(encoding="utf-8") != content:
            changed_files.append(path)

    changed = bool(changed_files) or not existed
    if not changed:
        action = "unchanged"
    else:
        action = "create" if not existed else "update"
        if dry_run:
            action = f"would_{action}"

    if changed and not dry_run:
        for path, content in files_to_write.items():
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(content, encoding="utf-8")

    return TemplateRenderResult(
        template_dir=template_dir,
        action=action,
        changed=changed,
        dry_run=dry_run,
        warnings=list(warnings or []),
        files=sorted(files_to_write.keys()),
    )
