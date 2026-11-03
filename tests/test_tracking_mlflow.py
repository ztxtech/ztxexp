"""MlflowTracker 与追踪器容错行为的测试。

这些测试不依赖真实的 mlflow：``_FakeMlflow`` 记录调用顺序并按方法名注入失败，
用来固定"追踪后端只是旁路、不影响实验主流程"这一契约。
"""

from __future__ import annotations

import logging
import sys
from pathlib import Path
from typing import Any

import pytest

from ztxexp import ExpRunner, MetricEvent, RunContext, RunMetadata
from ztxexp.tracking.adapters import MlflowTracker, _clean_name, _flatten_params, _metric_key


class _FakeMlflow:
    """记录调用的假 mlflow 模块，可按方法名注入失败。"""

    def __init__(self) -> None:
        self.calls: list[tuple[str, tuple[Any, ...], dict[str, Any]]] = []
        self.fail_on: set[str] = set()

    def _call(self, name: str, *args: Any, **kwargs: Any) -> None:
        self.calls.append((name, args, kwargs))
        if name in self.fail_on:
            raise RuntimeError(f"{name} failed")

    def set_tracking_uri(self, uri: str) -> None:
        self._call("set_tracking_uri", uri)

    def set_experiment(self, name: str) -> None:
        self._call("set_experiment", name)

    def start_run(self, run_name: str | None = None) -> None:
        self._call("start_run", run_name=run_name)

    def log_params(self, params: dict[str, Any]) -> None:
        self._call("log_params", params)

    def set_tags(self, tags: dict[str, str]) -> None:
        self._call("set_tags", tags)

    def log_metrics(self, metrics: dict[str, float], step: int | None = None) -> None:
        self._call("log_metrics", metrics, step=step)

    def end_run(self, status: str | None = None) -> None:
        self._call("end_run", status=status)

    @property
    def names(self) -> list[str]:
        """按调用顺序返回方法名列表。"""
        return [call[0] for call in self.calls]

    def last(self, name: str) -> tuple[str, tuple[Any, ...], dict[str, Any]]:
        """返回某个方法的最后一次调用记录。"""
        return self.all_calls(name)[-1]

    def first(self, name: str) -> tuple[str, tuple[Any, ...], dict[str, Any]]:
        """返回某个方法的第一次调用记录。"""
        return self.all_calls(name)[0]

    def all_calls(self, name: str) -> list[tuple[str, tuple[Any, ...], dict[str, Any]]]:
        """按顺序返回某个方法的全部调用记录。"""
        found = [call for call in self.calls if call[0] == name]
        if not found:
            raise AssertionError(f"{name} was never called; calls={self.names}")
        return found

    @property
    def metrics(self) -> dict[str, float]:
        """最近一次写入 MLflow 的指标字典。"""
        return self.last("log_metrics")[1][0]

    @property
    def metrics_history(self) -> list[dict[str, float]]:
        """按写入顺序返回每次 ``log_metrics`` 的指标字典。"""
        return [call[1][0] for call in self.all_calls("log_metrics")]


@pytest.fixture
def fake_mlflow(monkeypatch: pytest.MonkeyPatch) -> _FakeMlflow:
    """把假 mlflow 模块塞进 ``sys.modules``，拦截追踪器的惰性 import。"""
    fake = _FakeMlflow()
    monkeypatch.setitem(sys.modules, "mlflow", fake)
    return fake


def _make_ctx(tmp_path: Path, config: dict[str, Any] | None = None) -> RunContext:
    """构造一个最小可用的 run 上下文。"""
    run_dir = tmp_path / "20260315_000000_test"
    run_dir.mkdir()
    return RunContext(
        run_id=run_dir.name,
        run_dir=run_dir,
        config=dict(config or {"lr": 0.01}),
        logger=logging.getLogger("test-tracking"),
    )


def _metric(metrics: dict[str, float], step: int = 1, split: str = "train", phase: str = "fit"):
    """构造一条指标事件。"""
    return MetricEvent(
        step=step,
        timestamp="2026-03-15T00:00:00+00:00",
        metrics=metrics,
        split=split,
        phase=phase,
    )


def test_mlflow_tracker_writes_phase_split_prefixed_metric(
    tmp_path: Path, fake_mlflow: _FakeMlflow
) -> None:
    ctx = _make_ctx(tmp_path)
    tracker = MlflowTracker(experiment_name="demo", run_name="trial-1")

    tracker.on_run_start(ctx, RunMetadata())
    tracker.on_metric(
        ctx, _metric({"loss": 0.5, "acc:top1": 0.9}, step=3, split="valid", phase="eval")
    )
    tracker.on_run_end(ctx, {"run_id": ctx.run_id, "status": "succeeded"})

    assert fake_mlflow.names[0] == "set_experiment"
    assert fake_mlflow.last("start_run")[2] == {"run_name": "trial-1"}
    assert fake_mlflow.metrics == {"eval/valid/loss": 0.5, "eval/valid/acc_top1": 0.9}
    assert fake_mlflow.last("log_metrics")[2] == {"step": 3}
    assert fake_mlflow.last("end_run")[2] == {"status": "FINISHED"}


def test_mlflow_tracker_keeps_splits_apart(tmp_path: Path, fake_mlflow: _FakeMlflow) -> None:
    ctx = _make_ctx(tmp_path)
    tracker = MlflowTracker()
    tracker.on_run_start(ctx, RunMetadata())

    tracker.on_metric(ctx, _metric({"loss": 0.9}, split="train"))
    tracker.on_metric(ctx, _metric({"loss": 0.4}, split="valid", phase="eval"))

    assert fake_mlflow.metrics_history == [
        {"fit/train/loss": 0.9},
        {"eval/valid/loss": 0.4},
    ]


@pytest.mark.parametrize(
    ("status", "expected"),
    [("succeeded", "FINISHED"), ("failed", "FAILED"), ("skipped", "KILLED")],
)
def test_mlflow_tracker_maps_run_status(
    tmp_path: Path, fake_mlflow: _FakeMlflow, status: str, expected: str
) -> None:
    ctx = _make_ctx(tmp_path)
    tracker = MlflowTracker()
    tracker.on_run_start(ctx, RunMetadata())

    tracker.on_run_end(
        ctx,
        {"run_id": ctx.run_id, "status": status, "error_type": "ValueError", "attempt": 2},
    )

    tags = fake_mlflow.last("set_tags")[1][0]
    assert tags["status"] == status
    assert tags["error_type"] == "ValueError"
    assert tags["attempt"] == "2"
    assert fake_mlflow.last("end_run")[2] == {"status": expected}


def test_mlflow_tracker_unknown_status_falls_back_to_finished(
    tmp_path: Path, fake_mlflow: _FakeMlflow
) -> None:
    ctx = _make_ctx(tmp_path)
    tracker = MlflowTracker()
    tracker.on_run_start(ctx, RunMetadata())
    tracker.on_run_end(ctx, {"run_id": ctx.run_id})

    assert fake_mlflow.last("end_run")[2] == {"status": "FINISHED"}


def test_mlflow_tracker_closes_run_when_start_logging_fails(
    tmp_path: Path, fake_mlflow: _FakeMlflow
) -> None:
    ctx = _make_ctx(tmp_path)
    tracker = MlflowTracker()
    fake_mlflow.fail_on.add("log_params")

    with pytest.raises(RuntimeError, match="log_params failed"):
        tracker.on_run_start(ctx, RunMetadata())

    assert fake_mlflow.last("end_run")[2] == {"status": "FAILED"}
    assert tracker._started is False


def test_mlflow_tracker_ends_run_even_when_end_tags_fail(
    tmp_path: Path, fake_mlflow: _FakeMlflow
) -> None:
    ctx = _make_ctx(tmp_path)
    tracker = MlflowTracker()
    tracker.on_run_start(ctx, RunMetadata())
    fake_mlflow.fail_on.add("set_tags")

    with pytest.raises(RuntimeError, match="set_tags failed"):
        tracker.on_run_end(ctx, {"run_id": ctx.run_id, "status": "succeeded"})

    assert fake_mlflow.last("end_run")[2] == {"status": "FINISHED"}
    assert tracker._started is False


def test_mlflow_tracker_ignores_events_before_start(
    tmp_path: Path, fake_mlflow: _FakeMlflow
) -> None:
    ctx = _make_ctx(tmp_path)
    tracker = MlflowTracker()

    tracker.on_metric(ctx, _metric({"loss": 1.0}))
    tracker.on_run_end(ctx, {"run_id": ctx.run_id, "status": "succeeded"})

    assert fake_mlflow.names == []


def test_mlflow_tracker_skips_non_numeric_metric(
    tmp_path: Path, fake_mlflow: _FakeMlflow, caplog: pytest.LogCaptureFixture
) -> None:
    ctx = _make_ctx(tmp_path)
    tracker = MlflowTracker()
    tracker.on_run_start(ctx, RunMetadata())

    with caplog.at_level(logging.WARNING):
        tracker.on_metric(ctx, _metric({"note": "oops"}))  # type: ignore[dict-item]

    assert "not numeric" in caplog.text
    assert "log_metrics" not in fake_mlflow.names


def test_mlflow_tracker_flattens_nested_params(
    tmp_path: Path, fake_mlflow: _FakeMlflow
) -> None:
    ctx = _make_ctx(tmp_path, {"model": {"lr": 0.1, "depth": 3}, "tags": ["a", "b"], "seed": 7})
    tracker = MlflowTracker()
    tracker.on_run_start(ctx, RunMetadata())

    params = fake_mlflow.last("log_params")[1][0]
    assert params == {"model.lr": 0.1, "model.depth": 3, "tags": '["a", "b"]', "seed": 7}


def test_mlflow_tracker_truncates_long_param() -> None:
    flat = _flatten_params({"note": "x" * 7000})
    assert len(flat["note"]) == 6000
    assert flat["note"].endswith("...")


def test_mlflow_tracker_cleans_param_names() -> None:
    flat = _flatten_params({"model:1": {"lr": 0.1}, "": 1})
    assert flat == {"model_1.lr": 0.1, "unknown": 1}


def test_mlflow_tracker_writes_metadata_tags(
    tmp_path: Path, fake_mlflow: _FakeMlflow
) -> None:
    ctx = _make_ctx(tmp_path)
    meta = RunMetadata(
        group="nightly",
        tags={"owner": "ci"},
        attempt=2,
        git_commit="abc1234",
        dataset_version="v2",
        seed=42,
    )
    tracker = MlflowTracker()
    tracker.on_run_start(ctx, meta)

    tags = fake_mlflow.last("set_tags")[1][0]
    assert tags["run_id"] == ctx.run_id
    assert tags["group"] == "nightly"
    assert tags["owner"] == "ci"
    assert tags["attempt"] == "2"
    assert tags["git_commit"] == "abc1234"
    assert tags["seed"] == "42"


def test_mlflow_tracker_missing_dependency_raises_helpful_error(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setitem(sys.modules, "mlflow", None)
    tracker = MlflowTracker()

    with pytest.raises(ImportError, match=r"ztxexp\[mlflow\]"):
        tracker.on_run_start(_make_ctx(tmp_path), RunMetadata())


def test_metric_key_cleans_illegal_chars() -> None:
    event = _metric({}, split="valid", phase="eval")
    assert _metric_key(event, "loss") == "eval/valid/loss"
    assert _metric_key(event, "acc:top1") == "eval/valid/acc_top1"
    assert _metric_key(event, "/loss/") == "eval/valid/loss"
    assert _metric_key(event, "a//b") == "eval/valid/a/b"
    assert _metric_key(event, "") == "eval/valid/unknown"
    assert _metric_key(event, "...") == "eval/valid/unknown"


def test_clean_name_rejects_relative_paths() -> None:
    assert _clean_name("../etc/passwd") == "etc/passwd"
    assert _clean_name("a/../b") == "a/b"
    assert _clean_name("./") == "unknown"
    assert _clean_name("..") == "unknown"


class _ExplodingTracker:
    """在每个回调里都抛错的追踪器，用于验证主流程不受影响。"""

    def __init__(self) -> None:
        self.started = False
        self.ended = False

    def on_run_start(self, ctx: RunContext, meta: RunMetadata) -> None:
        self.started = True
        raise RuntimeError("start boom")

    def on_metric(self, ctx: RunContext, event: MetricEvent) -> None:
        raise RuntimeError("metric boom")

    def on_run_end(self, ctx: RunContext, summary: dict[str, object]) -> None:
        self.ended = True
        raise RuntimeError("end boom")


def test_log_metric_survives_tracker_failure(tmp_path: Path) -> None:
    ctx = _make_ctx(tmp_path)
    ctx._trackers = [_ExplodingTracker()]
    ctx._metrics_jsonl_path = ctx.run_dir / "metrics.jsonl"

    ctx.log_metric(step=1, metrics={"loss": 0.1})

    lines = (ctx.run_dir / "metrics.jsonl").read_text(encoding="utf-8").strip().splitlines()
    assert len(lines) == 1
    assert '"loss": 0.1' in lines[0]


def test_runner_wires_mlflow_tracker(tmp_path: Path, fake_mlflow: _FakeMlflow) -> None:
    def exp_fn(ctx: RunContext) -> dict[str, float]:
        ctx.log_metric(step=1, metrics={"loss": 0.5})
        return {"score": 1.0}

    runner = ExpRunner([{"lr": 0.1}], tmp_path)
    summary = runner.run(
        exp_fn,
        tracker_specs=[{"type": "mlflow", "kwargs": {"experiment_name": "demo"}}],
    )

    assert summary.succeeded == 1
    assert fake_mlflow.names[0] == "set_experiment"
    assert fake_mlflow.metrics == {"fit/train/loss": 0.5}
    assert fake_mlflow.last("end_run")[2] == {"status": "FINISHED"}
    assert "run_id" in fake_mlflow.first("set_tags")[1][0]


def test_runner_survives_broken_tracker(tmp_path: Path) -> None:
    def exp_fn(ctx: RunContext) -> dict[str, float]:
        ctx.log_metric(step=1, metrics={"loss": 0.2})
        return {"score": 0.8}

    tracker = _ExplodingTracker()
    runner = ExpRunner([{}], tmp_path)
    summary = runner.run(exp_fn, trackers=[tracker])

    assert summary.succeeded == 1
    assert tracker.started is True
    assert tracker.ended is True
    metrics_files = list(tmp_path.glob("*/metrics.jsonl"))
    assert len(metrics_files) == 1
    assert "loss" in metrics_files[0].read_text(encoding="utf-8")
