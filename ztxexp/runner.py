"""实验执行器。

本模块负责将配置列表调度为具体运行，并按 v2 协议写入产物：
- config.json
- run.json
- meta.json（可选）
- metrics.json（可选）
- metrics.jsonl（可选）
- events.jsonl（可选）
- artifacts/
- run.log / error.log（按需）
"""

from __future__ import annotations

import copy
import logging
import platform as py_platform
import socket
import subprocess
import sys
import time
import traceback
import uuid
from collections import deque
from concurrent.futures import FIRST_COMPLETED, ProcessPoolExecutor, as_completed, wait
from pathlib import Path
from typing import Any, Callable, Sequence

import psutil
from joblib import Parallel, delayed

from ztxexp import utils
from ztxexp.constants import (
    RUN_SCHEMA_VERSION,
    RUN_STATUS_FAILED,
    RUN_STATUS_RUNNING,
    RUN_STATUS_SKIPPED,
    RUN_STATUS_SUCCEEDED,
)
from ztxexp.tracking import JsonlTracker, MlflowTracker, Tracker, WandbTracker
from ztxexp.types import RunContext, RunMetadata, RunSummary

# 模块级日志器，供库代码输出告警，避免直接 print 污染调用方的 stdout。
logger = logging.getLogger(__name__)

# 单次实验函数契约：输入 RunContext，输出 dict 或 None。
ExperimentFn = Callable[[RunContext], dict[str, Any] | None]


class SkipRun(Exception):
    """主动跳过当前运行。

    在 ``exp_fn`` 中抛出该异常时，当前 run 会被标记为 ``skipped``，
    而不是 ``failed``。适用于“业务上不合法、无需重试”的配置分支。

    Examples:
        >>> from ztxexp import SkipRun
        >>> def exp_fn(ctx):
        ...     if ctx.config.get("batch_size", 0) <= 0:
        ...         raise SkipRun("batch_size must be positive")
        ...     return {"score": 0.9}
    """


def _utc_now_iso() -> str:
    """获取当前 UTC 时间（ISO8601 字符串）。

    Returns:
        str: 带时区偏移的 ISO8601 文本，直接复用 ``utils.utc_now_iso``，
            保证进程内外时间格式一致。

    Examples:
        >>> from datetime import datetime
        >>> datetime.fromisoformat(_utc_now_iso()).utcoffset().total_seconds()
        0.0
    """
    return utils.utc_now_iso()


def _new_run_id() -> str:
    """生成新的 run ID。

    Returns:
        str: 形如 ``20260101_080000_1a2b3c4d`` 的字符串；时间部分只精确到
            秒，后 8 位十六进制随机后缀避免同秒内碰撞。该 ID 同时用作结果
            子目录名，因此不再包含其它分隔符。

    Examples:
        >>> date, time_of_day, suffix = _new_run_id().split("_")
        >>> len(suffix)
        8
    """
    timestamp = time.strftime("%Y%m%d_%H%M%S")
    return f"{timestamp}_{uuid.uuid4().hex[:8]}"


def _run_payload(run_id: str, status: str) -> dict[str, Any]:
    """构造 ``run.json`` 的初始结构。

    Args:
        run_id: 本次 run 的 ID，直接写入 payload。
        status: 初始状态，运行中传入 ``RUN_STATUS_RUNNING``。

    Returns:
        dict[str, Any]: 包含 ``schema_version`` 与全部标准字段的字典；尚未
            产生的字段（结束时间、耗时、错误信息、标签等）填 ``None`` 或 0，
            由 ``_execute_single_run`` 在结束时回填。

    Examples:
        >>> _run_payload("trial", RUN_STATUS_RUNNING)["attempt"]
        1
    """
    now = _utc_now_iso()
    return {
        "schema_version": RUN_SCHEMA_VERSION,
        "run_id": run_id,
        "status": status,
        "started_at": now,
        "finished_at": None,
        "duration_sec": None,
        "error_type": None,
        "error_message": None,
        "experiment_name": None,
        "group": None,
        "tags": None,
        "parent_run_id": None,
        "attempt": 1,
        "retry_count": 0,
    }


def _write_error_log(run_dir: Path, stack_trace: str) -> None:
    """将堆栈写入 ``error.log``。

    Args:
        run_dir: 该 run 的结果目录，须已存在。
        stack_trace: ``traceback.format_exc()`` 产出的完整堆栈文本。

    Side Effects:
        覆盖写入 ``<run_dir>/error.log``，不追加；仅记录最后一次失败。

    Returns:
        None: 把最后一次异常写入日志。

    Examples:
        >>> from tempfile import TemporaryDirectory
        >>> with TemporaryDirectory() as root:
        ...     _write_error_log(Path(root), "bad input")
        ...     print((Path(root) / "error.log").read_text(encoding="utf-8"))
        bad input
    """
    with open(run_dir / "error.log", "w", encoding="utf-8") as handle:
        handle.write(stack_trace)


def _failure_record_from_exception(exc: Exception) -> dict[str, Any]:
    """构造“运行前失败”记录。

    用于进程池/joblib 在任务真正开始前就失败的场景，此时没有 run 目录，
    因此记录不含路径信息。

    Args:
        exc: 捕获到的异常，只取类名与字符串描述。

    Returns:
        dict[str, Any]: ``run_id`` 以 ``unstarted_`` 为前缀，``status`` 为
            ``RUN_STATUS_FAILED``，``retry_count`` 固定为 0。

    Side Effects:
        纯内存构造，不创建目录、不写文件。

    Examples:
        >>> _failure_record_from_exception(ValueError("bad seed"))["error_type"]
        'ValueError'
    """
    return {
        "run_id": f"unstarted_{uuid.uuid4().hex[:8]}",
        "status": RUN_STATUS_FAILED,
        "error_type": type(exc).__name__,
        "error_message": str(exc),
        "retry_count": 0,
    }


def _get_git_commit() -> str | None:
    """读取当前仓库的 HEAD commit。

    Returns:
        str | None: 完整 commit 哈希；``git`` 不可用、不在仓库内、命令返回
            非零或输出为空时返回 ``None``。

    Side Effects:
        启动一次 ``git rev-parse HEAD`` 子进程；所有异常都被吞掉，调用方
        不会因元数据采集失败而中断实验。

    Examples:
        >>> revision = _get_git_commit()
        >>> revision is None or isinstance(revision, str)
        True
    """
    try:
        proc = subprocess.run(
            ["git", "rev-parse", "HEAD"],
            check=False,
            capture_output=True,
            text=True,
        )
        if proc.returncode != 0:
            return None
        commit = proc.stdout.strip()
        return commit or None
    except Exception:  # pragma: no cover
        return None


def _normalize_seed(value: Any) -> int | None:
    """把配置里的 seed 归一化为整数。

    Args:
        value: 原始值，可能是 ``None``、``int``、``float`` 或字符串。

    Returns:
        int | None: 转换成功返回整数（浮点按 ``int()`` 截断），``None`` 或
            无法转换时返回 ``None``，表示不记录 seed。

    Examples:
        >>> _normalize_seed("42")
        42
    """
    if value is None:
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _collect_run_metadata(
    config: dict[str, Any],
    metadata: RunMetadata | None,
    attempt: int,
) -> RunMetadata:
    """采集并补全运行元数据。

    用户显式提供的字段一律保留，只补齐空缺项：尝试次数每次覆盖，其余
    （git commit、Python 版本、平台、主机名、启动命令、数据集版本、seed）
    仅在为空时采集，因此重试时不会重复执行外部命令。

    Args:
        config: 已写入 ``config.json`` 的配置副本，用于回填
            ``dataset_version``/``data_version`` 与 ``seed``。
        metadata: 调用方传入的元数据；``None`` 时新建一份；其它映射或对象
            会经 ``utils.as_plain_dict`` 转成 ``RunMetadata``。
        attempt: 本次尝试序号，从 1 开始，直接覆盖到返回对象上。

    Returns:
        RunMetadata: 深拷贝后的元数据对象；修改它不会影响调用方传入的对象。

    Side Effects:
        可能触发一次 ``git rev-parse`` 子进程、读取 ``sys.argv`` 与主机名。

    Examples:
        >>> _collect_run_metadata({"seed": 7}, None, attempt=2).seed
        7
    """
    merged = copy.deepcopy(metadata) if metadata is not None else RunMetadata()
    if not isinstance(merged, RunMetadata):
        merged = RunMetadata(**utils.as_plain_dict(merged))

    merged.attempt = attempt
    merged.git_commit = merged.git_commit or _get_git_commit()
    merged.python_version = merged.python_version or py_platform.python_version()
    merged.platform = merged.platform or py_platform.platform()
    merged.hostname = merged.hostname or socket.gethostname()
    merged.started_cmd = merged.started_cmd or " ".join(sys.argv)
    merged.dataset_version = (
        merged.dataset_version
        or str(config.get("dataset_version") or config.get("data_version") or "")
        or None
    )
    merged.seed = merged.seed if merged.seed is not None else _normalize_seed(config.get("seed"))
    if merged.extras is None:
        merged.extras = {}
    return merged


def _is_retryable(exc: Exception, retry_on: Sequence[str]) -> bool:
    """判断异常是否命中重试白名单。

    Args:
        exc: 运行阶段抛出的异常。
        retry_on: 允许重试的异常类名集合，如 ``("Exception",)``。

    Returns:
        bool: 白名单含 ``"Exception"`` 时恒为 ``True``；否则按异常 MRO 中的
            类名匹配，因此写父类名（如 ``OSError``）也能匹配其子类异常，
            但拼写必须与类名完全一致。

    Examples:
        >>> _is_retryable(TimeoutError(), ("TimeoutError",))
        True
    """
    if "Exception" in retry_on:
        return True
    class_names = {klass.__name__ for klass in type(exc).mro()}
    return any(name in class_names for name in retry_on)


def _build_trackers(
    tracker_specs: list[dict[str, Any]] | None,
    trackers: list[Tracker] | None,
) -> list[Tracker]:
    """把追踪器声明实例化为追踪器对象。

    Args:
        tracker_specs: 字符串声明列表，每项为
            ``{"type": "jsonl"|"mlflow"|"wandb", "kwargs": {...}}``。
        trackers: 已实例化的追踪器，直接复用。

    Returns:
        list[Tracker]: 实例在前、声明实例化结果在后；``type`` 不在支持列表
            中的声明被静默忽略，不会抛错。

    Raises:
        ImportError: 目标追踪器依赖缺失（如未安装 ``mlflow``）时由对应构造
            函数抛出，这里不做捕获。

    Examples:
        >>> trackers = _build_trackers([{"type": "jsonl"}], None)
        >>> isinstance(trackers[0], JsonlTracker)
        True
    """
    built = list(trackers or [])

    for spec in tracker_specs or []:
        tracker_type = str(spec.get("type", "")).lower()
        kwargs = dict(spec.get("kwargs", {}))

        if tracker_type == "jsonl":
            built.append(JsonlTracker(**kwargs))
        elif tracker_type == "mlflow":
            built.append(MlflowTracker(**kwargs))
        elif tracker_type == "wandb":
            built.append(WandbTracker(**kwargs))

    return built


def _safe_tracker_start(trackers: list[Tracker], ctx: RunContext, meta: RunMetadata) -> None:
    """逐个执行追踪器的 ``on_run_start``，失败不影响实验。

    Args:
        trackers: 待启动的追踪器列表；空列表时立即返回。
        ctx: 当前 run 的上下文，同时用于取 ``logger``。
        meta: 运行元数据。

    Side Effects:
        调用外部追踪器回调；单个追踪器抛出的异常被吞掉并记 warning，
        保证追踪失败不会阻断实验执行。

    Returns:
        None: 通知各追踪器本次运行已开始。

    Examples:
        >>> ctx = RunContext("trial", Path("."), {}, logger)
        >>> _safe_tracker_start([], ctx, ctx.meta)
    """
    for tracker in trackers:
        try:
            tracker.on_run_start(ctx, meta)
        except Exception as exc:  # pragma: no cover
            ctx.logger.warning("Tracker %s on_run_start failed: %s", type(tracker).__name__, exc)


def _safe_tracker_end(trackers: list[Tracker], ctx: RunContext, summary: dict[str, object]) -> None:
    """逐个执行追踪器的 ``on_run_end``，失败不影响结果落盘。

    Args:
        trackers: 待结束的追踪器列表；空列表时立即返回。
        ctx: 当前 run 的上下文，同时用于取 ``logger``。
        summary: 已写入 ``events.jsonl`` 的结束摘要（run_id、status 等）。

    Side Effects:
        调用外部追踪器回调；异常被吞掉并记 warning。调用点位于写文件之后，
        因此追踪器失败不会影响 ``run.json`` 的最终状态。

    Returns:
        None: 发送本次运行的最终摘要。

    Examples:
        >>> ctx = RunContext("trial", Path("."), {}, logger)
        >>> _safe_tracker_end([], ctx, {"status": "failed"})
    """
    for tracker in trackers:
        try:
            tracker.on_run_end(ctx, summary)
        except Exception as exc:  # pragma: no cover
            ctx.logger.warning("Tracker %s on_run_end failed: %s", type(tracker).__name__, exc)


def _append_event(run_dir: Path, event: dict[str, Any]) -> None:
    """向该 run 的 ``events.jsonl`` 追加一条事件。

    Args:
        run_dir: 该 run 的结果目录，须已存在。
        event: 事件字典；由调用方负责带上 ``event``、``run_id``、
            ``timestamp`` 字段。

    Side Effects:
        追加一行 JSON，不影响已有内容；目录或写权限异常由
        ``utils.append_jsonl`` 直接抛出。

    Returns:
        None: 将事件追加到本次运行的记录。

    Examples:
        >>> from tempfile import TemporaryDirectory
        >>> with TemporaryDirectory() as root:
        ...     event = {"event": "start", "run_id": "trial", "timestamp": _utc_now_iso()}
        ...     _append_event(Path(root), event)
        ...     print(utils.load_jsonl(Path(root) / "events.jsonl")[0]["event"])
        start
    """
    utils.append_jsonl(run_dir / "events.jsonl", event)


def _execute_single_run(
    config: dict[str, Any],
    exp_function: ExperimentFn,
    results_root: str | Path,
    metadata: RunMetadata | None = None,
    max_attempts: int = 1,
    retry_on: tuple[str, ...] = ("Exception",),
    tracker_specs: list[dict[str, Any]] | None = None,
    trackers: list[Tracker] | None = None,
) -> dict[str, Any]:
    """执行单个实验，并把标准产物落到独立 run 目录。

    该函数是顺序与并行模式共用的执行单元，也是进程池的入口，因此参数必须
    可 pickle。执行流程：建目录 → 写 ``config.json``/``run.json``/``meta.json``
    → 启动追踪器 → 按 ``max_attempts`` 重试执行 ``exp_function`` → 无论成败
    在 ``finally`` 中回填 ``run.json`` 终态、追写结束事件、结束追踪器。

    Args:
        config: 单次实验配置，落盘前深拷贝，运行期修改不会回写调用方数据。
        exp_function: 实验函数，接收 ``RunContext``，可返回结果字典；返回
            ``None`` 视为不产生 ``metrics``。
        results_root: 结果根目录，每个 run 在其下新建子目录。
        metadata: 运行元数据模板；每次尝试都会拷贝并覆盖 ``attempt``。
        max_attempts: 最大尝试次数，小于 1 时按 1 处理。
        retry_on: 可重试的异常类名集合，见 :func:`_is_retryable`。
        tracker_specs: 字符串形式的追踪器声明。
        trackers: 已实例化的追踪器；并行模式下应为 ``None``。

    Returns:
        dict[str, Any]: 汇总记录，含 ``run_id``、``status``（succeeded/failed/
            skipped）、``error_type``、``error_message``、``retry_count``。

    Raises:
        OSError: 结果目录无法创建或标准文件写入失败时抛出；这类错误发生在
            重试循环之外，因此不会写入 ``run.json`` 终态。
        Exception: 追踪器构造阶段（``_build_trackers``）的异常按原样向上
            抛出；实验函数自身的异常不会外抛，而是记录为 failed。
        KeyboardInterrupt: 实验中断时记录为 failed，继续向调用方传播。
        SystemExit: 实验主动退出时记录为 failed，保留原退出码。

    Examples:
        >>> from tempfile import TemporaryDirectory
        >>> with TemporaryDirectory() as root:
        ...     record = _execute_single_run({"seed": 1}, lambda ctx: {"score": 1}, root)
        ...     print(record["status"])
        succeeded

    Side Effects:
        创建 ``<results_root>/<run_id>/{artifacts,checkpoints}``，写入
        ``config.json``、``run.json``、``meta.json``、``run.log``、
        ``events.jsonl``、``metrics.jsonl``，失败时还会写 ``error.log``；
        结束时移除该 run 的日志 handler，避免文件句柄泄漏。
    """
    started = time.time()
    run_id = _new_run_id()
    run_dir = Path(results_root) / run_id
    artifacts_dir = run_dir / "artifacts"
    checkpoints_dir = run_dir / "checkpoints"

    utils.create_dir(run_dir)
    utils.create_dir(artifacts_dir)
    utils.create_dir(checkpoints_dir)

    logger = utils.setup_logger(f"ztxexp.run.{run_id}", str(run_dir / "run.log"))

    run_meta = _run_payload(run_id, RUN_STATUS_RUNNING)
    config_payload = copy.deepcopy(config)
    utils.save_json(config_payload, run_dir / "config.json")
    utils.save_json(run_meta, run_dir / "run.json")

    run_metadata = _collect_run_metadata(config_payload, metadata, attempt=1)
    utils.save_json(run_metadata.to_dict(), run_dir / "meta.json")

    resolved_trackers = _build_trackers(tracker_specs, trackers)
    ctx = RunContext(
        run_id=run_id,
        run_dir=run_dir,
        config=config_payload,
        logger=logger,
        meta=run_metadata,
        _metrics_jsonl_path=run_dir / "metrics.jsonl",
        _trackers=resolved_trackers,
    )

    _safe_tracker_start(resolved_trackers, ctx, run_metadata)
    _append_event(
        run_dir,
        {
            "event": "start",
            "run_id": run_id,
            "timestamp": _utc_now_iso(),
        },
    )

    status = RUN_STATUS_FAILED
    error_type: str | None = None
    error_message: str | None = None
    attempts_executed = 0
    retry_budget = max(1, int(max_attempts))

    try:
        for attempt in range(1, retry_budget + 1):
            attempts_executed = attempt
            ctx.meta = _collect_run_metadata(config_payload, ctx.meta, attempt=attempt)
            utils.save_json(ctx.meta.to_dict(), run_dir / "meta.json")

            run_meta["attempt"] = attempt
            run_meta["retry_count"] = attempt - 1
            run_meta["status"] = RUN_STATUS_RUNNING
            utils.save_json(run_meta, run_dir / "run.json")

            try:
                result = exp_function(ctx)
                if result is not None and not isinstance(result, dict):
                    raise TypeError("Experiment function must return dict or None.")

                if isinstance(result, dict):
                    utils.save_json(result, run_dir / "metrics.json")

                status = RUN_STATUS_SUCCEEDED
                error_type = None
                error_message = None
                break

            except SkipRun as exc:
                status = RUN_STATUS_SKIPPED
                error_type = type(exc).__name__
                error_message = str(exc)
                logger.warning("Run %s skipped: %s", run_id, exc)
                _append_event(
                    run_dir,
                    {
                        "event": "skip",
                        "run_id": run_id,
                        "attempt": attempt,
                        "timestamp": _utc_now_iso(),
                        "reason": str(exc),
                    },
                )
                break

            except Exception as exc:
                status = RUN_STATUS_FAILED
                error_type = type(exc).__name__
                error_message = str(exc)
                stack_trace = traceback.format_exc()

                can_retry = attempt < retry_budget and _is_retryable(exc, retry_on)
                if can_retry:
                    _append_event(
                        run_dir,
                        {
                            "event": "retry",
                            "run_id": run_id,
                            "attempt": attempt,
                            "timestamp": _utc_now_iso(),
                            "error_type": error_type,
                            "error_message": error_message,
                        },
                    )
                    logger.warning(
                        "Run %s attempt %s failed (%s), retrying...",
                        run_id,
                        attempt,
                        error_type,
                    )
                    continue

                _write_error_log(run_dir, stack_trace)
                _append_event(
                    run_dir,
                    {
                        "event": "error",
                        "run_id": run_id,
                        "attempt": attempt,
                        "timestamp": _utc_now_iso(),
                        "error_type": error_type,
                        "error_message": error_message,
                    },
                )
                logger.exception("Run %s failed", run_id)
                break

    except BaseException as exc:
        # 中断和退出仍交给调用方处理。只记录类型，避免保存退出参数。
        status = RUN_STATUS_FAILED
        error_type = type(exc).__name__
        error_message = None
        raise
    finally:
        run_meta["status"] = status
        run_meta["finished_at"] = _utc_now_iso()
        run_meta["duration_sec"] = round(time.time() - started, 6)
        run_meta["error_type"] = error_type
        run_meta["error_message"] = error_message
        run_meta["experiment_name"] = ctx.meta.experiment_name
        run_meta["group"] = ctx.meta.group
        run_meta["tags"] = ctx.meta.tags
        run_meta["parent_run_id"] = ctx.meta.parent_run_id
        run_meta["attempt"] = attempts_executed or 1
        run_meta["retry_count"] = max((attempts_executed or 1) - 1, 0)
        utils.save_json(run_meta, run_dir / "run.json")

        summary_payload: dict[str, object] = {
            "run_id": run_id,
            "status": status,
            "error_type": error_type,
            "error_message": error_message,
            "retry_count": run_meta["retry_count"],
            "attempt": run_meta["attempt"],
        }
        _append_event(
            run_dir,
            {
                "event": "end",
                "run_id": run_id,
                "timestamp": _utc_now_iso(),
                "summary": summary_payload,
            },
        )
        _safe_tracker_end(resolved_trackers, ctx, summary_payload)

        for handler in list(logger.handlers):
            handler.close()
            logger.removeHandler(handler)

    return {
        "run_id": run_id,
        "status": status,
        "error_type": error_type,
        "error_message": error_message,
        "retry_count": run_meta["retry_count"],
    }


class ExpRunner:
    """实验执行器。"""

    def __init__(
        self,
        configs: list[dict[str, Any]],
        results_root: str | Path,
        exp_function: ExperimentFn | None = None,
    ) -> None:
        """初始化执行器并准备结果根目录。

        Args:
            configs: 配置列表，每项一份实验参数；构造时逐项浅拷贝，之后修改
                传入的字典不会影响执行器。
            results_root: 结果根目录，构造时即创建（含父目录），每个 run 在
                其下新建子目录。
            exp_function: 默认实验函数，可被 :meth:`run` 的同名参数覆盖；
                ``None`` 时要求调用 :meth:`run` 时给出。

        Raises:
            OSError: 结果根目录无法创建时抛出（权限不足、路径被占用等）。

        Side Effects:
            创建 ``results_root`` 目录，重复构造指向同一目录是安全的。

        Returns:
            None: 保存配置副本并准备结果目录。

        Examples:
            >>> from tempfile import TemporaryDirectory
            >>> with TemporaryDirectory() as root:
            ...     runner = ExpRunner([{"seed": 7}], root)
            ...     print(runner.configs)
            [{'seed': 7}]
        """
        self.configs = [dict(config) for config in configs]
        self.results_root = Path(results_root)
        self.exp_function = exp_function
        utils.create_dir(self.results_root)

    def run(
        self,
        exp_function: ExperimentFn | None = None,
        mode: str = "sequential",
        workers: int = 1,
        cpu_threshold: int = 80,
        execution_mode: str | None = None,
        num_workers: int | None = None,
        dynamic_cpu_threshold: int | None = None,
        metadata: RunMetadata | None = None,
        max_attempts: int = 1,
        retry_on: tuple[str, ...] = ("Exception",),
        tracker_specs: list[dict[str, Any]] | None = None,
        trackers: list[Tracker] | None = None,
    ) -> RunSummary:
        """执行全部配置并返回汇总。

        Args:
            exp_function: 单次实验函数，签名应为
                ``exp_fn(ctx: RunContext) -> dict | None``。
            mode: 执行模式。可选
                ``sequential`` / ``process_pool`` / ``joblib`` / ``dynamic``。
            workers: 并行 worker 数。
            cpu_threshold: ``dynamic`` 模式提交新任务时的 CPU 阈值。
            execution_mode: 兼容参数，等价于 ``mode``。
            num_workers: 兼容参数，等价于 ``workers``。
            dynamic_cpu_threshold: 兼容参数，等价于 ``cpu_threshold``。
            metadata: 运行元数据模板。框架会补全可采集字段。
            max_attempts: 每个配置最大尝试次数（失败重试上限）。
            retry_on: 可重试异常名集合（支持父类名，如 ``Exception``）。
            tracker_specs: 追踪器规格列表（字符串模式构造 tracker）。
            trackers: 追踪器实例列表（当前进程内对象）。

        Returns:
            RunSummary: 本次批量执行汇总（成功/失败/跳过计数与耗时）。

        Raises:
            ValueError: 未提供 ``exp_function``、``mode`` 不合法时抛出；此外
                ``mode='dynamic'`` 且 ``cpu_threshold`` 不在 ``(0, 100]`` 区间
                时抛出。

        Notes:
            - ``exp_fn`` 返回 ``dict`` 时自动写入 ``metrics.json``；
            - ``exp_fn`` 返回 ``None`` 时不写 ``metrics.json``；
            - 返回非 ``dict|None`` 会判定为失败并写 ``error.log``；
            - 抛出 ``SkipRun`` 会标记为 ``skipped``；
            - 成功判定以 ``run.json.status == succeeded`` 为准。

        Examples:
            >>> def exp_fn(ctx: RunContext):
            ...     return {"score": 0.9}
            >>> summary = ExpRunner([{"lr": 0.001}], "./results").run(exp_fn)
            >>> summary.total
            1
        """
        if execution_mode is not None:
            mode = execution_mode
        if num_workers is not None:
            workers = num_workers
        if dynamic_cpu_threshold is not None:
            cpu_threshold = dynamic_cpu_threshold

        # dynamic 模式按 CPU 使用率决定是否提交新任务：阈值 <= 0 会让提交条件
        # 永假、在途任务数为 0，循环陷入空转；> 100 则等价于不设阈值，失去调度
        # 意义。其余模式不消费该参数，越界值保持原有“静默忽略”行为，不下探收紧。
        if mode == "dynamic" and not 0 < cpu_threshold <= 100:
            raise ValueError(
                f"cpu_threshold 必须位于 (0, 100] 区间，当前为 {cpu_threshold!r}。"
            )

        experiment = exp_function or self.exp_function
        if experiment is None:
            raise ValueError("exp_function is required.")

        total = len(self.configs)
        started = time.time()

        if total == 0:
            return RunSummary(
                total=0,
                succeeded=0,
                failed=0,
                skipped=0,
                duration_sec=0.0,
                failed_run_ids=[],
            )

        resolved_specs = list(tracker_specs or [])
        has_jsonl_spec = any(
            str(spec.get("type", "")).lower() == "jsonl" for spec in resolved_specs
        )
        has_jsonl_instance = any(isinstance(tracker, JsonlTracker) for tracker in (trackers or []))
        if not has_jsonl_spec and not has_jsonl_instance:
            resolved_specs.append({"type": "jsonl", "kwargs": {}})

        if mode == "sequential":
            records = [
                _execute_single_run(
                    config=config,
                    exp_function=experiment,
                    results_root=self.results_root,
                    metadata=metadata,
                    max_attempts=max_attempts,
                    retry_on=retry_on,
                    tracker_specs=resolved_specs,
                    trackers=trackers,
                )
                for config in self.configs
            ]
        elif mode == "process_pool":
            if trackers:
                logger.warning("Live tracker instances are ignored in process_pool mode.")
            records = self._run_process_pool(
                exp_function=experiment,
                workers=workers,
                metadata=metadata,
                max_attempts=max_attempts,
                retry_on=retry_on,
                tracker_specs=resolved_specs,
            )
        elif mode == "joblib":
            if trackers:
                logger.warning("Live tracker instances are ignored in joblib mode.")
            records = self._run_joblib(
                exp_function=experiment,
                workers=workers,
                metadata=metadata,
                max_attempts=max_attempts,
                retry_on=retry_on,
                tracker_specs=resolved_specs,
            )
        elif mode == "dynamic":
            if trackers:
                logger.warning("Live tracker instances are ignored in dynamic mode.")
            records = self._run_dynamic(
                exp_function=experiment,
                workers=workers,
                cpu_threshold=cpu_threshold,
                metadata=metadata,
                max_attempts=max_attempts,
                retry_on=retry_on,
                tracker_specs=resolved_specs,
            )
        else:
            raise ValueError(
                f"Invalid mode '{mode}'. Choose from sequential/process_pool/joblib/dynamic."
            )

        duration = round(time.time() - started, 6)
        return self._summarize(records, total, duration)

    def _run_process_pool(
        self,
        exp_function: ExperimentFn,
        workers: int,
        metadata: RunMetadata | None,
        max_attempts: int,
        retry_on: tuple[str, ...],
        tracker_specs: list[dict[str, Any]],
    ) -> list[dict[str, Any]]:
        """用 ``ProcessPoolExecutor`` 并行执行全部配置。

        Args:
            exp_function: 实验函数，需可 pickle；追踪器实例无法跨进程，
                因此只传 ``tracker_specs``。
            workers: 进程数，即 ``max_workers``；调用方已保证 ``>= 1``。
            metadata: 运行元数据模板，逐个 run 拷贝使用。
            max_attempts: 单个 run 的最大尝试次数。
            retry_on: 可重试的异常类名集合。
            tracker_specs: 字符串形式的追踪器声明，在每个子进程内实例化。

        Returns:
            list[dict[str, Any]]: 每个 run 一条记录；顺序按完成顺序
                （``as_completed``），不是配置顺序。

        Side Effects:
            启动子进程池；子进程异常被转成失败记录（``unstarted_`` 前缀），
            不向上抛出，因此进程池模式下 ``run`` 总能拿到汇总。

        Examples:
            ```python
            from operator import attrgetter

            experiment = attrgetter("config")
            runner = ExpRunner([{"seed": 7}, {"seed": 8}], "./results")
            summary = runner.run(experiment, mode="process_pool", workers=2)
            ```
        """
        records: list[dict[str, Any]] = []
        with ProcessPoolExecutor(max_workers=workers) as executor:
            future_map = {
                executor.submit(
                    _execute_single_run,
                    config,
                    exp_function,
                    self.results_root,
                    metadata,
                    max_attempts,
                    retry_on,
                    tracker_specs,
                    None,
                ): config
                for config in self.configs
            }
            for future in as_completed(future_map):
                try:
                    records.append(future.result())
                except Exception as exc:  # pragma: no cover
                    records.append(_failure_record_from_exception(exc))
        return records

    def _run_joblib(
        self,
        exp_function: ExperimentFn,
        workers: int,
        metadata: RunMetadata | None,
        max_attempts: int,
        retry_on: tuple[str, ...],
        tracker_specs: list[dict[str, Any]],
    ) -> list[dict[str, Any]]:
        """用 joblib 并行执行全部配置。

        Args:
            exp_function: 实验函数，需可 pickle。
            workers: 并行数，传给 ``n_jobs``。
            metadata: 运行元数据模板。
            max_attempts: 单个 run 的最大尝试次数。
            retry_on: 可重试的异常类名集合。
            tracker_specs: 字符串形式的追踪器声明。

        Returns:
            list[dict[str, Any]]: 每个 run 一条记录，顺序与 ``self.configs``
                一致（joblib 保序返回）。

        Raises:
            ImportError: 本模块在文件顶部硬导入 joblib，未安装时导入
                ``ztxexp.runner`` 即失败，构造执行器这一步就会报错。

        Side Effects:
            启动本地进程；``prefer="processes"``，因此不依赖线程安全的全局状态。

        Examples:
            ```python
            from operator import attrgetter

            experiment = attrgetter("config")
            runner = ExpRunner([{"seed": 7}, {"seed": 8}], "./results")
            summary = runner.run(experiment, mode="joblib", workers=2)
            ```
        """
        try:
            return Parallel(n_jobs=workers, prefer="processes")(
                delayed(_execute_single_run)(
                    config,
                    exp_function,
                    self.results_root,
                    metadata,
                    max_attempts,
                    retry_on,
                    tracker_specs,
                    None,
                )
                for config in self.configs
            )
        except Exception as exc:  # pragma: no cover
            return [_failure_record_from_exception(exc) for _ in self.configs]

    def _run_dynamic(
        self,
        exp_function: ExperimentFn,
        workers: int,
        cpu_threshold: int,
        metadata: RunMetadata | None,
        max_attempts: int,
        retry_on: tuple[str, ...],
        tracker_specs: list[dict[str, Any]],
    ) -> list[dict[str, Any]]:
        """动态调度执行（实验特性）：按 CPU 占用决定是否继续投放任务。

        Args:
            exp_function: 实验函数，需可 pickle。
            workers: 同时在途的最大进程数。
            cpu_threshold: CPU 占用上限（百分比），超过后暂停投放；调用方
                已校验其位于 ``(0, 100]``。
            metadata: 运行元数据模板。
            max_attempts: 单个 run 的最大尝试次数。
            retry_on: 可重试的异常类名集合。
            tracker_specs: 字符串形式的追踪器声明。

        Returns:
            list[dict[str, Any]]: 每个 run 一条记录，顺序按完成顺序，可能与
                配置顺序不同。

        Side Effects:
            持续用 psutil 采样系统 CPU；等待条件不满足时短暂休眠，直到队列
            清空且无在途任务；子进程异常同样被转成失败记录。

        Examples:
            ```python
            from operator import attrgetter

            experiment = attrgetter("config")
            runner = ExpRunner([{"seed": 7}, {"seed": 8}], "./results")
            summary = runner.run(experiment, mode="dynamic", workers=2)
            ```
        """
        pending = deque(self.configs)
        in_flight: dict[Any, dict[str, Any]] = {}
        records: list[dict[str, Any]] = []

        with ProcessPoolExecutor(max_workers=workers) as executor:
            while pending or in_flight:
                cpu_usage = psutil.cpu_percent(interval=0.2)

                while pending and len(in_flight) < workers and cpu_usage < cpu_threshold:
                    config = pending.popleft()
                    future = executor.submit(
                        _execute_single_run,
                        config,
                        exp_function,
                        self.results_root,
                        metadata,
                        max_attempts,
                        retry_on,
                        tracker_specs,
                        None,
                    )
                    in_flight[future] = config
                    cpu_usage = psutil.cpu_percent(interval=0.0)

                if not in_flight:
                    time.sleep(0.2)
                    continue

                done, _ = wait(
                    in_flight.keys(),
                    timeout=0.5,
                    return_when=FIRST_COMPLETED,
                )

                for future in done:
                    in_flight.pop(future, None)
                    try:
                        records.append(future.result())
                    except Exception as exc:  # pragma: no cover
                        records.append(_failure_record_from_exception(exc))

        return records

    def _summarize(
        self,
        records: list[dict[str, Any]],
        total: int,
        duration_sec: float,
    ) -> RunSummary:
        """把执行记录聚合为 ``RunSummary``。

        Args:
            records: 各 run 的汇总记录；同一次运行内 ``run_id`` 唯一。
            total: 本次应执行的 run 总数（取配置条数）。
            duration_sec: 整批执行的墙钟耗时，单位秒，已四舍五入到微秒。

        Returns:
            RunSummary: 含 ``total``、``succeeded``、``failed``、``skipped``
                与 ``duration_sec`` 的统计对象；计数按 ``status`` 字段累加，
                未识别的状态既不计入成功也不计入失败。

        Notes:
            纯统计，不读写文件；``total`` 由调用方给出，因此记录缺失时
            各状态计数之和可能小于 ``total``。

        Examples:
            >>> from tempfile import TemporaryDirectory
            >>> with TemporaryDirectory() as root:
            ...     runner = ExpRunner([], root)
            ...     print(runner._summarize([{"status": "failed"}], 1, 0.5).failed)
            1
        """
        succeeded = sum(1 for record in records if record.get("status") == RUN_STATUS_SUCCEEDED)
        failed = sum(1 for record in records if record.get("status") == RUN_STATUS_FAILED)
        skipped = sum(1 for record in records if record.get("status") == RUN_STATUS_SKIPPED)
        failed_run_ids = [
            str(record.get("run_id"))
            for record in records
            if record.get("status") == RUN_STATUS_FAILED
        ]

        return RunSummary(
            total=total,
            succeeded=succeeded,
            failed=failed,
            skipped=skipped,
            duration_sec=duration_sec,
            failed_run_ids=failed_run_ids,
        )
