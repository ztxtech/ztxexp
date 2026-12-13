from __future__ import annotations

import json
from pathlib import Path
from unittest.mock import Mock

import pytest

from ztxexp import (
    ExperimentPipeline,
    ExpManager,
    ExpRunner,
    JsonlTracker,
    MetricEvent,
    ResultAnalyzer,
    RunContext,
    RunMetadata,
    RunSummary,
)


def exp_fn(ctx: RunContext) -> dict[str, float]:
    """根据学习率返回测试分数。

    Args:
        ctx: 包含浮点学习率 lr 的运行上下文。

    Returns:
        dict[str, float]: 以 score 为键的评分结果。

    Examples:
        >>> exp_fn(Mock(config={"lr": 0.5}))
        {'score': 0.5}
    """
    return {"score": 1.0 - ctx.config["lr"]}


def test_public_exports_are_importable() -> None:
    """检查用户能从包入口导入公开类型。

    Returns:
        None: 缺少类型时断言失败。

    Examples:
        >>> test_public_exports_are_importable()
    """
    assert ExpManager is not None
    assert ExpRunner is not None
    assert ResultAnalyzer is not None
    assert ExperimentPipeline is not None
    assert RunContext is not None
    assert RunMetadata is not None
    assert MetricEvent is not None
    assert RunSummary is not None
    assert JsonlTracker is not None


def test_pipeline_build_and_run_with_exclude_completed(tmp_path: Path) -> None:
    """检查完整运行后重复提交相同网格会跳过所有配置。

    Args:
        tmp_path: pytest 提供的独立结果目录。

    Returns:
        None: 在临时目录写入并检查两次运行的结果。

    Examples:
        >>> from tempfile import TemporaryDirectory
        >>> with TemporaryDirectory() as root:
        ...     test_pipeline_build_and_run_with_exclude_completed(Path(root))
    """
    pipeline = (
        ExperimentPipeline(tmp_path, base_config={"seed": 42})
        .grid({"lr": [0.001, 0.01]})
        .variants([{"model": "tiny"}])
        .exclude_completed()
    )

    first = pipeline.run(exp_fn, mode="sequential")
    assert first.total == 2
    assert first.succeeded == 2

    second = pipeline.run(exp_fn, mode="sequential")
    assert second.total == 0
    assert second.succeeded == 0


@pytest.mark.parametrize("interrupt", [KeyboardInterrupt, SystemExit])
def test_resume_interrupted_grid(tmp_path: Path, interrupt: type[BaseException]) -> None:
    """验证中断会向上传播，重跑只补齐未完成的配置。

    Args:
        tmp_path: 本次测试的独立结果目录。
        interrupt: 第二组实验抛出的 KeyboardInterrupt 或 SystemExit。

    Returns:
        None: 检查临时目录中的状态、事件和重跑结果。

    Examples:
        >>> from tempfile import TemporaryDirectory
        >>> with TemporaryDirectory() as root:
        ...     test_resume_interrupted_grid(Path(root), KeyboardInterrupt)
    """
    pipeline = (
        ExperimentPipeline(tmp_path)
        .grid({"lr": [0.001, 0.01]})
        .retry(max_attempts=3)
        .exclude_completed()
    )
    experiment = Mock(side_effect=[{"score": 0.9}, interrupt("stop")])
    with pytest.raises(interrupt, match="stop"):
        pipeline.run(experiment)

    assert experiment.call_count == 2
    assert pipeline.build() == [{"lr": 0.01}]
    run_dir = experiment.call_args.args[0].run_dir
    record = json.loads((run_dir / "run.json").read_text(encoding="utf-8"))
    assert record["status"] == "failed"
    assert record["error_type"] == interrupt.__name__
    assert record["error_message"] is None
    events = (run_dir / "events.jsonl").read_text(encoding="utf-8").splitlines()
    assert json.loads(events[-1])["summary"]["status"] == "failed"
    assert pipeline.run(exp_fn).succeeded == 1
    assert pipeline.build() == []


def test_pipeline_extended_controls(tmp_path: Path) -> None:
    """检查附带元数据与重试设置的随机搜索。

    Args:
        tmp_path: pytest 提供的独立结果目录。

    Returns:
        None: 在临时目录运行两组配置并检查成功数。

    Examples:
        >>> from tempfile import TemporaryDirectory
        >>> with TemporaryDirectory() as root:
        ...     test_pipeline_extended_controls(Path(root))
    """
    pipeline = (
        ExperimentPipeline(tmp_path, base_config={"seed": 42, "dataset_version": "v2"})
        .name("demo_exp")
        .group("nightly")
        .tags({"owner": "ci"})
        .lineage("parent_001")
        .retry(max_attempts=2, retry_on=("RuntimeError",))
        .random_search({"lr": [0.001, 0.01]}, n_trials=2, seed=7)
        .track("jsonl")
    )

    summary = pipeline.run(exp_fn, mode="sequential")
    assert summary.total == 2
    assert summary.succeeded == 2
