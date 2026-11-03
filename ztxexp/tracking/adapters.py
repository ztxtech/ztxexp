"""可选外部平台适配器。

``MlflowTracker`` 与 ``WandbTracker`` 依赖第三方包，只在被实例化并真正收到生命周期
回调时才惰性导入，因此未安装这些包不影响 ztxexp 本身的使用。两者都是"尽力而为"的
旁路：追踪后端出错由调用方（``RunContext.log_metric`` 与 runner 的安全包装）降级为
日志，不会让实验本身失败。
"""

from __future__ import annotations

import json
import logging
import re
from collections.abc import Mapping
from typing import Any

from ztxexp.types import MetricEvent, RunContext, RunMetadata

logger = logging.getLogger(__name__)

# MLflow 对 metric/param key 的字符集校验在客户端完成（见 mlflow.utils.validation
# .validate_param_and_metric_name）：允许字母、数字、下划线、连字符、句点、空格与 "/"，
# 冒号只在非 Windows 平台被放行，且 "a//b"、"/a" 这类路径会被判为不合法。这里统一按
# 最严格的子集清洗，保证同一份代码在 Linux、macOS 与 Windows 上写到同一个实验里不会
# 因为平台差异而报错。
_NAME_ILLEGAL = re.compile(r"[^0-9A-Za-z_\-./ ]")

# MLflow 客户端对 param 值有 6000 字符上限（MAX_PARAM_VAL_LENGTH），超过时由客户端
# 截断；这里用同样的上限自己截断，截断标记由我们控制，避免整批参数写入失败。
_PARAM_MAX_LEN = 6000

# ztxexp 的 run 状态只有 succeeded/failed/skipped，MLflow 需要显式终态。
# skipped 用 KILLED 表示"未真正执行"，同时把原始状态写进 tag 便于检索。
_MLFLOW_STATUS = {
    "succeeded": "FINISHED",
    "failed": "FAILED",
    "skipped": "KILLED",
}


class MlflowTracker:
    """把 ztxexp 的 run 生命周期映射到 MLflow run 的追踪器。

    一次 ztxexp run 对应一个 MLflow run：``on_run_start`` 创建并持有 run，
    ``on_metric`` 写入指标，``on_run_end`` 结束 run 并写入终态。指标名统一拼成
    ``{phase}/{split}/{metric}``（如 ``fit/train/loss``、``eval/valid/loss``），
    同一份 ``loss`` 在 train 与 valid 上是两条独立曲线，不会互相覆盖。

    Args:
        tracking_uri: MLflow tracking URI；``None`` 时沿用环境变量或默认本地目录。
        experiment_name: 实验名，优先级高于 ``RunMetadata.experiment_name``。
        run_name: MLflow run 名，``None`` 时使用 ztxexp 的 ``run_id``。

    Attributes:
        tracking_uri: 同构造参数。
        experiment_name: 同构造参数。
        run_name: 同构造参数。

    Examples:
        >>> runner.run(exp_fn, trackers=[{"type": "mlflow", "kwargs": {"experiment_name": "demo"}}])
    """

    def __init__(
        self,
        tracking_uri: str | None = None,
        experiment_name: str | None = None,
        run_name: str | None = None,
    ):
        self.tracking_uri = tracking_uri
        self.experiment_name = experiment_name
        self.run_name = run_name
        self._started = False

    def _mlflow(self):
        """惰性导入 mlflow。

        Returns:
            已导入的 ``mlflow`` 模块。

        Raises:
            ImportError: 未安装 mlflow 时抛出，并在消息里给出安装命令。
        """
        try:
            import mlflow

            return mlflow
        except ImportError as exc:  # pragma: no cover
            raise ImportError(
                "mlflow is required for MlflowTracker. Install with: pip install ztxexp[mlflow]"
            ) from exc

    def on_run_start(self, ctx: RunContext, meta: RunMetadata) -> None:
        """创建 MLflow run，并写入参数字典与元数据标签。

        该方法对 run 所有权负责：``start_run`` 成功后，即使后续参数或标签写入失败，
        也会先把 run 结束为 FAILED 再把异常抛给调用方，避免 MLflow 侧残留永远
        不关闭的 active run。

        Args:
            ctx: 当前 run 上下文，提供 ``run_id`` 与 ``config``。
            meta: run 元数据，用于实验名与检索标签。

        Raises:
            Exception: 参数或标签写入失败时重新抛出，异常已被记录到 MLflow run 上。
        """
        if self._started:
            logger.warning("MlflowTracker is already started; ignoring duplicate on_run_start.")
            return
        mlflow = self._mlflow()
        if self.tracking_uri:
            mlflow.set_tracking_uri(self.tracking_uri)
        if self.experiment_name or meta.experiment_name:
            mlflow.set_experiment(self.experiment_name or str(meta.experiment_name))
        mlflow.start_run(run_name=self.run_name or ctx.run_id)
        self._started = True
        try:
            params = _flatten_params(ctx.config)
            if params:
                mlflow.log_params(params)
            tags = _build_tags(ctx, meta)
            if tags:
                mlflow.set_tags(tags)
        except BaseException:
            self._end_run("FAILED")
            raise

    def on_metric(self, ctx: RunContext, event: MetricEvent) -> None:
        """把一条指标事件写入 MLflow。

        非数值指标会被跳过；清洗后重名的指标只保留最后一个并记录警告，因为
        MLflow 的 metric key 不允许冒号等字符，``acc:top1`` 与 ``acc_top1``
        会落到同一个 key 上。

        Args:
            ctx: 当前 run 上下文（未使用，仅为满足 ``Tracker`` 协议）。
            event: 指标事件，提供 ``phase``/``split``/``step``。
        """
        if not self._started:
            return
        mlflow = self._mlflow()
        metrics: dict[str, float] = {}
        for name, value in event.metrics.items():
            if isinstance(value, bool) or not isinstance(value, (int, float)):
                logger.warning(
                    "Metric %r is not numeric (%r); skipped.", name, type(value).__name__
                )
                continue
            key = _metric_key(event, name)
            if key in metrics:
                logger.warning("Metric name %r collides with %r after name clean-up.", name, key)
            metrics[key] = float(value)
        if not metrics:
            return
        mlflow.log_metrics(metrics, step=event.step)

    def on_run_end(self, ctx: RunContext, summary: dict[str, object]) -> None:
        """写入终态标签并结束 MLflow run。

        ``status`` 按 ``succeeded→FINISHED``、``failed→FAILED``、``skipped→KILLED``
        映射，原始状态同时留在 ``status`` tag 里，``error_type``/``error_message``
        也写成 tag，便于在 MLflow UI 里按失败类型筛选。标签写入失败仍会结束 run，
        异常随后抛给 runner 的安全包装记录。

        Args:
            ctx: 当前 run 上下文（未使用，仅为满足 ``Tracker`` 协议）。
            summary: runner 生成的运行摘要，含 ``status``/``error_type`` 等键。
        """
        if not self._started:
            return
        status = str(summary.get("status") or "")
        mlflow_status = _MLFLOW_STATUS.get(status)
        if mlflow_status is None:
            if status:
                logger.warning("Unknown run status %r; ending MLflow run as FINISHED.", status)
            mlflow_status = "FINISHED"
        try:
            mlflow = self._mlflow()
            tags: dict[str, str] = {"status": status} if status else {}
            for key in ("error_type", "error_message", "retry_count", "attempt"):
                value = summary.get(key)
                if value not in (None, ""):
                    tags[key] = str(value)
            if tags:
                mlflow.set_tags(tags)
        finally:
            self._end_run(mlflow_status)

    def _end_run(self, status: str) -> None:
        """结束当前 MLflow run，并把内部状态复位。

        Args:
            status: MLflow 终态，取值 ``FINISHED`` / ``FAILED`` / ``KILLED``。

        Notes:
            先复位 ``_started`` 再调用 ``end_run``：结束动作自身失败时不再重试，
            也不会把追踪后端的错误覆盖到实验函数的真实异常上。
        """
        if not self._started:
            return
        self._started = False
        try:
            mlflow = self._mlflow()
            mlflow.end_run(status=status)
        except Exception:
            logger.warning("Failed to end MLflow run as %s; ignored.", status, exc_info=True)


class WandbTracker:
    """把 ztxexp 的 run 生命周期映射到 Weights & Biases run 的追踪器。

    Args:
        project: W&B 项目名。
        entity: W&B 团队/用户名。
        **kwargs: 透传给 ``wandb.init`` 的额外参数。

    Attributes:
        project: 同构造参数。
        entity: 同构造参数。
        kwargs: 同构造参数。

    Examples:
        >>> runner.run(exp_fn, trackers=[{"type": "wandb", "kwargs": {"project": "demo"}}])
    """

    def __init__(self, project: str | None = None, entity: str | None = None, **kwargs: Any):
        self.project = project
        self.entity = entity
        self.kwargs = kwargs
        self._run = None

    def _wandb(self):
        """惰性导入 wandb。

        Returns:
            已导入的 ``wandb`` 模块。

        Raises:
            ImportError: 未安装 wandb 时抛出，并在消息里给出安装命令。
        """
        try:
            import wandb

            return wandb
        except ImportError as exc:  # pragma: no cover
            raise ImportError(
                "wandb is required for WandbTracker. Install with: pip install ztxexp[wandb]"
            ) from exc

    def on_run_start(self, ctx: RunContext, meta: RunMetadata) -> None:
        """创建 W&B run，并把实验名与分组写入 summary。

        Args:
            ctx: 当前 run 上下文，提供 ``run_id`` 与 ``config``。
            meta: run 元数据。
        """
        wandb = self._wandb()
        self._run = wandb.init(
            project=self.project,
            entity=self.entity,
            config=ctx.config,
            name=ctx.run_id,
            reinit=True,
            **self.kwargs,
        )
        if self._run is not None:
            if meta.experiment_name:
                self._run.summary["experiment_name"] = meta.experiment_name
            if meta.group:
                self._run.summary["group"] = meta.group

    def on_metric(self, ctx: RunContext, event: MetricEvent) -> None:
        """把一条指标事件写入 W&B。

        Args:
            ctx: 当前 run 上下文（未使用，仅为满足 ``Tracker`` 协议）。
            event: 指标事件，提供 ``step``。
        """
        if self._run is None:
            return
        wandb = self._wandb()
        wandb.log(dict(event.metrics), step=event.step)

    def on_run_end(self, ctx: RunContext, summary: dict[str, object]) -> None:
        """把运行摘要合并进 W&B summary 并结束 run。

        Args:
            ctx: 当前 run 上下文（未使用，仅为满足 ``Tracker`` 协议）。
            summary: runner 生成的运行摘要。
        """
        if self._run is None:
            return
        self._run.summary.update(summary)
        self._run.finish()
        self._run = None


def _clean_name(text: str) -> str:
    """把任意字符串清洗成 MLflow 合法的 metric/param key。

    非法字符替换为下划线；随后按 ``/`` 切段，丢掉空段与 ``.``、``..`` 段再重新拼接
    （MLflow 会拒绝 ``/a``、``a//b``、``a/../b`` 这类按路径处理时会解析成别的名字的
    键，见 ``mlflow.utils.validation.path_not_unique``），结果为空时返回 ``unknown``。

    Args:
        text: 原始名字。

    Returns:
        可直接写入 MLflow 的名字。
    """
    cleaned = _NAME_ILLEGAL.sub("_", str(text))
    segments = [seg.strip(" .") for seg in cleaned.split("/")]
    cleaned = "/".join(seg for seg in segments if seg and seg not in {".", ".."})
    return cleaned or "unknown"


def _metric_key(event: MetricEvent, name: str) -> str:
    """把指标名拼成 MLflow 可接受的 ``{phase}/{split}/{metric}`` 形式。

    Args:
        event: 指标事件，提供 ``phase`` 与 ``split``。
        name: 用户写的指标名，如 ``loss`` 或 ``acc:top1``。

    Returns:
        清洗后的 metric key；``phase``、``split``、``name`` 分别清洗后以 ``/`` 连接，
        空段替换为 ``unknown``。

    Examples:
        >>> _metric_key(MetricEvent(1, "2026-01-01T00:00:00+00:00", {}), "loss")
        'fit/train/loss'
    """
    parts = [event.phase, event.split, name]
    cleaned = [_clean_name(part) for part in parts]
    return "/".join(cleaned)


def _flatten_params(config: Mapping[str, Any], prefix: str = "") -> dict[str, Any]:
    """把嵌套配置展平为 MLflow 可写入的参数字典。

    MLflow 的 param 只接受标量，原来的实现会把嵌套字典和列表整体丢掉。这里用
    ``a.b.c`` 展平嵌套字典，列表/元组写成紧凑 JSON，其它对象退化为 ``str``；
    字符串按 MLflow 的 6000 字符上限截断，键名用 :func:`_clean_name` 清洗。

    Args:
        config: 单次 run 的最终配置字典。
        prefix: 递归时使用的前缀，调用方无需传。

    Returns:
        可直接传给 ``mlflow.log_params`` 的扁平字典。

    Examples:
        >>> _flatten_params({"model": {"lr": 0.1}, "tags": ["a"]})
        {'model.lr': 0.1, 'tags': '["a"]'}
    """
    flat: dict[str, Any] = {}
    for key, value in config.items():
        name = f"{prefix}{_clean_name(key)}"
        if isinstance(value, Mapping):
            flat.update(_flatten_params(value, prefix=f"{name}."))
        elif isinstance(value, (str, int, float, bool)):
            flat[name] = _truncate(value) if isinstance(value, str) else value
        elif isinstance(value, (list, tuple)):
            flat[name] = _truncate(json.dumps(list(value), ensure_ascii=False, default=str))
        elif value is None:
            flat[name] = ""
        else:
            flat[name] = _truncate(str(value))
    return flat


def _truncate(value: str) -> str:
    """按 MLflow param 上限截断字符串。

    Args:
        value: 原始字符串。

    Returns:
        长度不超过 ``_PARAM_MAX_LEN`` 的字符串，截断时以 ``...`` 结尾。
    """
    if len(value) <= _PARAM_MAX_LEN:
        return value
    return value[: _PARAM_MAX_LEN - 3] + "..."


def _build_tags(ctx: RunContext, meta: RunMetadata) -> dict[str, str]:
    """构造 MLflow run 的检索标签。

    只放非空字符串，避免写入无意义的空 tag。``meta.tags`` 支持 ``dict[str, str]``
    与 ``list[str]`` 两种写法，后者写成 ``tag_0``/``tag_1``。

    Args:
        ctx: 当前 run 上下文，提供 ``run_id``。
        meta: run 元数据。

    Returns:
        标签字典，至少包含 ``run_id``。
    """
    tags: dict[str, str] = {"run_id": ctx.run_id}
    for key in (
        "group",
        "parent_run_id",
        "git_commit",
        "dataset_version",
        "python_version",
        "platform",
        "hostname",
        "started_cmd",
    ):
        value = getattr(meta, key, None)
        if value not in (None, ""):
            tags[key] = str(value)
    if meta.attempt is not None:
        tags["attempt"] = str(meta.attempt)
    if meta.seed is not None:
        tags["seed"] = str(meta.seed)
    if isinstance(meta.tags, Mapping):
        tags.update({str(k): str(v) for k, v in meta.tags.items()})
    elif isinstance(meta.tags, list):
        tags.update({f"tag_{index}": str(value) for index, value in enumerate(meta.tags)})
    return tags
