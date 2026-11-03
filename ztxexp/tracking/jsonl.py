"""JSONL 追踪器实现。

``JsonlTracker`` 是默认的零依赖后端：每个 run 目录下一个 ``events.jsonl``，
每行一个 JSON 对象，按事件到达顺序追加。它是排查其它后端（MLflow/W&B）
问题时的地面真值——runner 的 events.jsonl 与这里的记录内容一一对应。
"""

from __future__ import annotations

from typing import Any

from ztxexp import utils
from ztxexp.types import MetricEvent, RunContext, RunMetadata


class JsonlTracker:
    """将生命周期事件写入 ``events.jsonl`` 的轻量追踪器。

    三个回调各追加一行，不做去重、不做缓存，进程异常退出时已写入的行仍然保留。

    Args:
        events_filename: 事件文件名，相对 ``RunContext.run_dir``；改成别的名字可以把
            多套实验的事件文件分开，但同一 run 内不要中途换名。

    Attributes:
        events_filename: 同构造参数。
    """

    def __init__(self, events_filename: str = "events.jsonl"):
        self.events_filename = events_filename

    def _events_path(self, ctx: RunContext) -> Any:
        """返回当前 run 的事件文件路径。

        Args:
            ctx: 当前 run 上下文，只读取 ``run_dir``。

        Returns:
            ``ctx.run_dir / self.events_filename``。
        """
        return ctx.run_dir / self.events_filename

    def _append(self, ctx: RunContext, payload: dict[str, Any]) -> None:
        """把一条事件追加写入 events.jsonl。

        Args:
            ctx: 当前 run 上下文，决定写入目录。
            payload: 事件字典，要求可被 ``json.dumps`` 序列化；写入失败由
                ``utils.append_jsonl`` 抛出，调用方（runner）会降级为日志。

        Returns:
            None。副作用是文件末尾多一行 JSON。
        """
        utils.append_jsonl(self._events_path(ctx), payload)

    def on_run_start(self, ctx: RunContext, meta: RunMetadata) -> None:
        """记录 run 启动事件。

        Args:
            ctx: 当前 run 上下文，提供 ``run_id`` 与 ``run_dir``。
            meta: 配置合并后的 run 元数据，完整序列化进事件，便于事后还原实验配置。

        Returns:
            None。事件含 ``event="run_start"``、``run_id``、``timestamp`` 与 ``meta``。
        """
        self._append(
            ctx,
            {
                "event": "run_start",
                "run_id": ctx.run_id,
                "timestamp": utils.utc_now_iso(),
                "meta": meta.to_dict(),
            },
        )

    def on_metric(self, ctx: RunContext, event: MetricEvent) -> None:
        """记录指标事件。

        Args:
            ctx: 当前 run 上下文。
            event: 指标事件，原样序列化 ``to_dict()``，保留 ``step``、``timestamp``、
                ``metrics``、``split`` 与 ``phase`` 全部字段。

        Returns:
            None。事件含 ``event="metric"`` 与 ``payload``（事件字典本身）。
        """
        self._append(
            ctx,
            {
                "event": "metric",
                "run_id": ctx.run_id,
                "payload": event.to_dict(),
            },
        )

    def on_run_end(self, ctx: RunContext, summary: dict[str, object]) -> None:
        """记录 run 结束事件。

        Args:
            ctx: 当前 run 上下文。
            summary: runner 生成的运行摘要，键见 ``Tracker.on_run_end``；
                其中的 ``status``/``error_type``/``error_message`` 是判定该 run
                成败的唯一依据。

        Returns:
            None。事件含 ``event="run_end"``、``timestamp`` 与 ``summary``。
        """
        self._append(
            ctx,
            {
                "event": "run_end",
                "run_id": ctx.run_id,
                "timestamp": utils.utc_now_iso(),
                "summary": summary,
            },
        )
