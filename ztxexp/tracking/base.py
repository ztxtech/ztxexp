"""追踪器协议定义。

``Tracker`` 是 ztxexp 与外部实验追踪平台（本地 JSONL、MLflow、W&B，以及用户自己
写的后端）之间唯一的耦合点。runner 只依赖这里的三个回调，不关心后端如何存数据。
"""

from __future__ import annotations

from typing import Protocol

from ztxexp.types import MetricEvent, RunContext, RunMetadata


class Tracker(Protocol):
    """实验追踪器协议。

    一次 ztxexp run 的生命周期里，runner 按下述顺序调用回调：

    1. ``on_run_start``：``exp_function`` 执行前调用一次，用于创建远端 run；
    2. ``on_metric``：每次 ``ctx.log_metric`` 调用一次，可重复多次；
    3. ``on_run_end``：run 结束（成功、失败或跳过）时在 ``finally`` 中调用一次。

    契约要求：

    - 三个回调都可能被跳过：``on_run_start`` 抛异常时 run 照常执行，仅记录 warning；
      因此 ``on_metric``、``on_run_end`` 必须能处理"start 没成功"的情况（通常是直接
      返回，不要抛 ``AttributeError``）。
    - 回调抛出的异常不会让实验失败：runner 与 ``RunContext.log_metric`` 都会捕获并降级
      为日志，但这意味着追踪数据可能缺失，实现方应自己把可预期的错误处理干净。
    - ``on_run_end`` 必须释放后端资源（关闭 run、flush 文件）；它只在 run 正常结束时
      被调用一次，不保证在进程被强杀时执行。
    - 实现应可被多个 run 复用（同一个实例会收到不同 ``ctx``），状态须按 run 隔离或在
      每次 ``on_run_start`` 时重置。
    """

    def on_run_start(self, ctx: RunContext, meta: RunMetadata) -> None:
        """run 启动回调，用于创建远端 run 并写入静态元数据。

        Args:
            ctx: 当前 run 上下文，提供 ``run_id``、``run_dir``、``config`` 与 ``logger``。
            meta: 配置合并后的 run 元数据，可能全为默认值。

        Returns:
            None。实现不应有返回值，结果通过后端自身可查。
        """

    def on_metric(self, ctx: RunContext, event: MetricEvent) -> None:
        """指标事件回调，把一次 ``log_metric`` 的指标写入后端。

        Args:
            ctx: 当前 run 上下文。
            event: 指标事件，含 ``step``、``timestamp``、``metrics``、``split`` 与
                ``phase``。``metrics`` 可能为空字典，``step`` 由调用方自增。

        Returns:
            None。非数值指标或非法名字应在实现内部丢弃并告警，而不是抛出异常。
        """

    def on_run_end(self, ctx: RunContext, summary: dict[str, object]) -> None:
        """run 结束回调，用于写入终态并释放后端资源。

        Args:
            ctx: 当前 run 上下文。
            summary: runner 生成的运行摘要，键为 ``run_id``、``status``
                （``succeeded``/``failed``/``skipped``）、``error_type``、
                ``error_message``、``retry_count`` 与 ``attempt``；``error_type`` 与
                ``error_message`` 在成功时为 ``None``。

        Returns:
            None。无论 run 成功与否都会被调用，实现应据此决定后端 run 的终态。
        """
