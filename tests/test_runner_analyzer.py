from __future__ import annotations

import pytest

from ztxexp import ResultAnalyzer
from ztxexp.constants import RUN_SCHEMA_VERSION, RUN_STATUS_FAILED, RUN_STATUS_SUCCEEDED
from ztxexp.runner import ExpRunner
from ztxexp.types import RunContext, RunMetadata
from ztxexp.utils import load_json, load_jsonl


def exp_ok(ctx: RunContext):
    return {"score": round(1.0 - float(ctx.config.get("lr", 0.0)), 4)}

def exp_with_steps(ctx: RunContext):
    """写入两条 step 级指标，用于验证 metrics.jsonl 的读取链路。"""
    for step in (1, 2):
        ctx.log_metric(step=step, metrics={"loss": 1.0 / step}, split="train", phase="fit")
    return {"score": 0.5}


def exp_maybe_fail(ctx: RunContext):
    if ctx.config.get("fail"):
        raise RuntimeError("intentional failure")
    return {"score": 0.9}


def exp_invalid_return(ctx: RunContext):
    if ctx.config.get("bad"):
        return 123
    return {"score": 0.8}


def test_runner_sequential_writes_v2_artifacts(tmp_path):
    runner = ExpRunner(configs=[{"lr": 0.001}, {"lr": 0.01}], results_root=tmp_path)
    summary = runner.run(exp_ok, mode="sequential")

    assert summary.total == 2
    assert summary.succeeded == 2
    assert summary.failed == 0

    run_dirs = sorted([p for p in tmp_path.iterdir() if p.is_dir()])
    assert len(run_dirs) == 2

    for run_dir in run_dirs:
        assert (run_dir / "config.json").exists()
        assert (run_dir / "run.json").exists()
        assert (run_dir / "metrics.json").exists()
        assert (run_dir / "meta.json").exists()
        assert (run_dir / "events.jsonl").exists()
        assert (run_dir / "artifacts").exists()
        meta = load_json(run_dir / "run.json")
        assert meta["schema_version"] == RUN_SCHEMA_VERSION
        assert meta["status"] == RUN_STATUS_SUCCEEDED
        assert "retry_count" in meta


def test_runner_marks_invalid_return_as_failed(tmp_path):
    runner = ExpRunner(
        configs=[{"bad": True}, {"bad": False}],
        results_root=tmp_path,
    )
    summary = runner.run(exp_invalid_return, mode="sequential")

    assert summary.total == 2
    assert summary.failed == 1

    failed_dirs = []
    for run_dir in tmp_path.iterdir():
        if not run_dir.is_dir():
            continue
        meta = load_json(run_dir / "run.json")
        if meta["status"] == RUN_STATUS_FAILED:
            failed_dirs.append(run_dir)

    assert len(failed_dirs) == 1
    assert (failed_dirs[0] / "error.log").exists()


def test_runner_retry_and_metadata_fields(tmp_path):
    state = {"n": 0}

    def exp_retry(ctx: RunContext):
        state["n"] += 1
        if state["n"] < 2:
            raise RuntimeError("fail once")
        return {"score": 0.95}

    runner = ExpRunner(configs=[{"seed": 42, "dataset_version": "v3"}], results_root=tmp_path)
    summary = runner.run(
        exp_retry,
        mode="sequential",
        metadata=RunMetadata(experiment_name="exp_a", group="g1", tags={"team": "nlp"}),
        max_attempts=2,
        retry_on=("RuntimeError",),
    )
    assert summary.succeeded == 1

    run_dir = next(p for p in tmp_path.iterdir() if p.is_dir())
    run_meta = load_json(run_dir / "run.json")
    assert run_meta["experiment_name"] == "exp_a"
    assert run_meta["group"] == "g1"
    assert run_meta["parent_run_id"] is None
    assert run_meta["retry_count"] == 1
    assert run_meta["attempt"] == 2

    meta_json = load_json(run_dir / "meta.json")
    assert meta_json["dataset_version"] == "v3"
    assert meta_json["seed"] == 42
    assert isinstance(meta_json["python_version"], str)
    assert isinstance(meta_json["started_cmd"], str)

    events = load_jsonl(run_dir / "events.jsonl", skip_invalid=True)
    event_names = {row.get("event") for row in events}
    assert "start" in event_names
    assert "retry" in event_names
    assert "end" in event_names


def test_runner_process_pool_joblib_dynamic(tmp_path):
    configs = [{"lr": 0.001}, {"lr": 0.01}, {"lr": 0.02}]

    summary_pool = ExpRunner(configs, tmp_path / "pool").run(exp_ok, mode="process_pool", workers=2)
    assert summary_pool.total == 3
    assert summary_pool.failed == 0

    summary_joblib = ExpRunner(configs, tmp_path / "joblib").run(exp_ok, mode="joblib", workers=2)
    assert summary_joblib.total == 3
    assert summary_joblib.failed == 0

    summary_dynamic = ExpRunner(configs, tmp_path / "dynamic").run(
        exp_ok,
        mode="dynamic",
        workers=2,
        cpu_threshold=100,
    )
    assert summary_dynamic.total == 3
    assert summary_dynamic.failed == 0


def test_exp_runner_dynamic_rejects_invalid_cpu_threshold(tmp_path):
    """dynamic 模式的阈值必须落在 (0, 100] 内，否则应在执行前拒绝。"""
    results_root = tmp_path / "dynamic"
    calls = {"n": 0}

    def counting_exp(ctx: RunContext):
        calls["n"] += 1
        return {"score": 1.0}

    runner = ExpRunner([{"lr": 0.001}], results_root)

    for bad_threshold in (0, -1, 100.5, 101):
        with pytest.raises(ValueError, match="cpu_threshold"):
            runner.run(counting_exp, mode="dynamic", workers=1, cpu_threshold=bad_threshold)

    # 参数校验发生在任何 run 目录创建和执行之前。
    assert calls["n"] == 0
    assert [p for p in results_root.iterdir() if p.is_dir()] == []

    # 兼容别名参数同样受校验约束。
    with pytest.raises(ValueError, match="cpu_threshold"):
        runner.run(counting_exp, mode="dynamic", workers=1, dynamic_cpu_threshold=0)

def test_exp_runner_dynamic_accepts_boundary_threshold(tmp_path):
    """边界内阈值不改变原有可用性。"""
    summary = ExpRunner([{"lr": 0.001}, {"lr": 0.01}], tmp_path / "dynamic_ok").run(
        exp_ok,
        mode="dynamic",
        workers=1,
        cpu_threshold=100,
    )
    assert summary.total == 2
    assert summary.failed == 0

def test_exp_runner_non_dynamic_ignores_out_of_range_threshold(tmp_path):
    """cpu_threshold 只对 dynamic 生效，其它模式传入越界值应被静默忽略。"""
    # 该参数在 sequential/process_pool/joblib 下不参与调度，历史行为是忽略；
    # 这里钉住边界，防止校验被重新写成无条件执行而收紧兼容性。
    runner = ExpRunner([{"lr": 0.001}], tmp_path / "sequential")

    summary = runner.run(exp_ok, mode="sequential", cpu_threshold=0)
    assert summary.total == 1
    assert summary.succeeded == 1
    assert summary.failed == 0

    # 兼容别名同样不触发校验。
    summary_alias = runner.run(exp_ok, mode="sequential", dynamic_cpu_threshold=101)
    assert summary_alias.succeeded == 1


def test_analyzer_skips_corrupt_run_json(tmp_path, caplog):
    """单个 run.json 损坏时聚合应跳过该 run 而不是整体失败。"""
    results_root = tmp_path / "results"
    ExpRunner([{"lr": 0.001}, {"lr": 0.01}], results_root).run(exp_with_steps, mode="sequential")

    healthy_dirs = sorted(p for p in results_root.iterdir() if p.is_dir())
    assert len(healthy_dirs) == 2
    broken_dir = healthy_dirs[0]
    (broken_dir / "run.json").write_text('{"status": "succ', encoding="utf-8")

    analyzer = ResultAnalyzer(results_root)
    with caplog.at_level("WARNING", logger="ztxexp.utils"):
        records = analyzer.to_records(statuses=None)
        events = analyzer.to_metric_events()

    # 完好的 run 照常产出记录与事件。
    assert len(records) == 1
    assert records[0]["run_dir"] == str(healthy_dirs[1])
    assert {event.step for event in events} == {1, 2}
    assert any(str(broken_dir) in record.getMessage() for record in caplog.records)

def test_analyzer_merge_and_cleanup(tmp_path):
    runner = ExpRunner(
        configs=[{"lr": 0.001, "fail": False}, {"lr": 0.01, "fail": True}],
        results_root=tmp_path,
    )
    runner.run(exp_maybe_fail, mode="sequential")

    analyzer = ResultAnalyzer(tmp_path)

    all_df = analyzer.to_dataframe(statuses=None)
    assert len(all_df) == 2
    assert "lr" in all_df.columns
    assert "status" in all_df.columns

    success_df = analyzer.to_dataframe(statuses=(RUN_STATUS_SUCCEEDED,))
    assert len(success_df) == 1

    failed_df = analyzer.to_dataframe(statuses=(RUN_STATUS_FAILED,))
    assert len(failed_df) == 1

    would_delete = analyzer.clean_results(
        statuses=None,
        predicate=lambda rec: (
            rec.get("status") == RUN_STATUS_SUCCEEDED and rec.get("score", 1.0) < 0.95
        ),
        dry_run=True,
    )
    assert len(would_delete) == 1

    deleted = analyzer.clean_results(
        statuses=(RUN_STATUS_FAILED,),
        dry_run=False,
        confirm=False,
    )
    assert len(deleted) == 1

    remaining = analyzer.to_dataframe(statuses=None)
    assert len(remaining) == 1


def test_analyzer_metric_stream_and_filters(tmp_path):
    def exp_with_steps(ctx: RunContext):
        ctx.log_metric(step=1, metrics={"loss": 0.9}, split="train", phase="fit")
        ctx.log_metric(step=2, metrics={"loss": 0.7}, split="train", phase="fit")
        return {"score": 0.88}

    runner = ExpRunner(configs=[{"seed": 1}], results_root=tmp_path)
    runner.run(
        exp_with_steps,
        mode="sequential",
        metadata=RunMetadata(experiment_name="stream_exp", group="g2", tags=["nightly"]),
    )

    analyzer = ResultAnalyzer(tmp_path)
    df = analyzer.to_dataframe(experiment_name="stream_exp", group="g2", tags=["nightly"])
    assert len(df) == 1

    events = analyzer.to_metric_events(experiment_name="stream_exp")
    assert len(events) == 2
    assert events[0].step == 1

    curve = analyzer.to_curve_dataframe(metric_key="loss", experiment_name="stream_exp")
    assert len(curve) == 2
    assert "loss" in curve.columns
