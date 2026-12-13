# ztxexp

<p align="center">
  <img src="https://cdn.jsdelivr.net/gh/ztxtech/ztxexp@main/etc/images/logo.png" alt="ztxexp logo" width="180" />
</p>

[![PyPI version](https://badge.fury.io/py/ztxexp.svg)](https://badge.fury.io/py/ztxexp)
[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)](https://opensource.org/licenses/MIT)
[![Python Versions](https://img.shields.io/pypi/pyversions/ztxexp.svg)](https://pypi.org/project/ztxexp)
[![Ask DeepWiki](https://deepwiki.com/badge.svg)](https://deepwiki.com/ztxtech/ztxexp)

**Run a Python experiment grid, then rerun only the configurations that still need work.**

`ztxexp` saves each run’s parameters, status and metrics in a local directory. You can inspect the files directly, compare results in pandas, or send metrics to MLflow or Weights & Biases.

[中文手册](https://ztxtech.github.io/ztxexp/user-manual.zh/) · [Examples](https://github.com/ztxtech/ztxexp/tree/main/examples/template_library) · [API](https://ztxtech.github.io/ztxexp/reference/ztxexp/) · [Changelog](https://github.com/ztxtech/ztxexp/blob/main/CHANGELOG.md)

## Try a forecast in a minute

Install on Python 3.10 or later and run the example in a fresh directory.

```bash
python -m pip install ztxexp
```

How many recent observations should you average to predict the next value? Try two windows, then add a third. Each prediction uses only earlier observations. All three windows are scored on the same four targets.

```python
from statistics import mean

from ztxexp import ExperimentPipeline, ResultAnalyzer, RunContext


def forecast(ctx: RunContext) -> dict[str, float]:
    series = [2, 4, 6, 8, 7, 9, 11, 10]
    window = ctx.config["window"]
    errors = [abs(series[t] - mean(series[t - window:t])) for t in range(4, len(series))]
    return {"mae": mean(errors)}


for windows in ([1, 2], [1, 2, 4], [1, 2, 4]):
    sweep = ExperimentPipeline("./forecasts", base_config={"dataset_version": "demo-v1"})
    sweep.grid({"window": windows}).exclude_completed()
    print("Runs started:", sweep.run(forecast).total)

results = ResultAnalyzer("./forecasts").to_dataframe(statuses=("succeeded",))
print(results[["window", "mae"]].sort_values("mae").to_string(index=False))
```

```text
Runs started: 2
Runs started: 1
Runs started: 0
 window   mae
      2 1.125
      1 1.500
      4 2.375
```

The second pass evaluates only the four-point window. The third finds all three results on disk. Open `forecasts/<run_id>/config.json`, `run.json` and `metrics.json` to see what went into each row.

`exclude_completed()` matches configurations in the same results directory. If your data or code changes, include a new version in the configuration or use a new directory. A configuration with no successful run starts from the beginning on the next pass. To resume model training at a specific epoch, load your checkpoint inside the experiment function.

## 中文指南

`ztxexp` 管理一批实验从配置生成、执行到结果汇总的过程。上面的例子用过去 1、2、4 个观测值的均值预测下一步，按平均绝对误差（MAE）比较。第一次跑两组，第二次只补跑新增的窗口 4，第三次全部跳过。

[Layer Guard](https://github.com/ztxtech/layer-guard) 可以在创建文件前检查实验脚本放在哪里。脚本运行时，`ztxexp` 根据配置和运行状态决定哪些实验还要跑，把每组实验的结果保存在本地。两者可独立使用。

## NEW

- **1.1.1 · 2026-12-13**　实验函数被 Ctrl+C 中断或触发 `SystemExit` 后，框架记录失败并将异常传回调用方。如果同一结果目录中没有这组参数的成功记录，下次使用 `exclude_completed()` 就会补跑。旧版本误记为成功的结果需要手动核对。
- **1.1.0 · 2026-11-04**　新增 MLflow 追踪和原子写入。[完整更新记录](https://github.com/ztxtech/ztxexp/blob/main/CHANGELOG.md)

<!-- 仅在功能或行为变化时更新 NEW。 -->

## 方案

`ztxexp` 提供四个核心抽象：

1. `ExpManager`: 负责配置构建（`grid`、`variants`、`modify`、`where`）。
2. `ExpRunner`: 负责执行调度（`sequential` / `process_pool` / `joblib` / `dynamic`）。
3. `ResultAnalyzer`: 负责聚合与清理。
4. `ExperimentPipeline`: 一体化入口，适合绝大多数场景。

v0.4 统一并扩展了 run 产物协议（schema v2 兼容）：

- `config.json`
- `run.json`
- `meta.json`（可选）
- `metrics.json`（可选）
- `metrics.jsonl`（可选，step 级指标）
- `events.jsonl`（可选，生命周期事件）
- `artifacts/`

> 成功判定规则：`run.json.status == "succeeded"`

## 5 分钟跑通

### 安装

```bash
pip install ztxexp
```

可选：启用 PyTorch 辅助工具。

```bash
pip install "ztxexp[torch]"
```

如果你要导出 Excel 透视表：

```bash
pip install "ztxexp[excel]"
```

### 最小示例

```python
from ztxexp import ExperimentPipeline, RunContext


def exp_fn(ctx: RunContext):
    lr = ctx.config["lr"]
    model = ctx.config["model"]

    # 业务产物统一放 artifacts 目录
    (ctx.run_dir / "artifacts" / "info.txt").write_text(
        f"run={ctx.run_id}, model={model}, lr={lr}\n",
        encoding="utf-8",
    )

    # 返回 dict 会自动写入 metrics.json
    return {"score": round((1.0 - lr) + (0.05 if model == "tiny" else 0.02), 4)}


summary = (
    ExperimentPipeline("./results_demo", base_config={"seed": 42})
    .grid({"lr": [0.001, 0.01]})
    .variants([{"model": "tiny"}, {"model": "base"}])
    .exclude_completed()
    .run(exp_fn, mode="sequential")
)

print(summary)
```

### 聚合结果

```python
from ztxexp import ResultAnalyzer

analyzer = ResultAnalyzer("./results_demo")
df = analyzer.to_dataframe(statuses=("succeeded",))
print(df[["run_id", "model", "lr", "score"]])
analyzer.to_csv("./results_demo/summary.csv", sort_by=["model", "lr"])
```

### CLI：Agent 集成持久化

```bash
# 在当前项目中创建或更新受管区块（默认）
ztxexp init-vibe

# 预览将写入内容
ztxexp show-vibe --profile webcoding --language bilingual

# 写入到指定项目根目录
ztxexp init-vibe --project-root /path/to/your-project

# 显式指定目标文件（相对路径基于 project-root）
ztxexp init-vibe --agents-file AGENTS.md

# 仅预览变更，不落盘
ztxexp init-vibe --dry-run

# 移除受管区块（不影响用户自定义内容）
ztxexp remove-vibe --project-root /path/to/your-project
```

### CLI：Skills 注入与管理（v1.0.2）

```bash
# 交互式初始化（未指定 --target 时会提示 1/2/3）
ztxexp init-skill

# 非交互模式：默认写入 skills/
ztxexp init-skill --no-interactive

# 显式指定写入目标
ztxexp init-skill --target skills
ztxexp init-skill --target codex
ztxexp init-skill --target both

# 预览内置 skill 内容
ztxexp show-skill --language bilingual

# 预览并附带 agents/openai.yaml
ztxexp show-skill --language zh --with-openai

# 移除受管安装（默认检查 skills + .codex/skills）
ztxexp remove-skill
ztxexp remove-skill --target both

# 仅预览，不落盘
ztxexp init-skill --dry-run
ztxexp remove-skill --dry-run
```

### CLI：交互式模板向导（v1.0.3）

```bash
# 交互式 7 问向导（推荐）
ztxexp init-template

# 非交互模式（需要显式传 name）
ztxexp init-template --name my_experiment --no-interactive

# 快速采用推荐默认值（含交互模式）
ztxexp init-template --name my_experiment --yes

# 仅预览生成计划，不落盘
ztxexp init-template --name my_experiment --no-interactive --dry-run

# 指定输出目录
ztxexp init-template --name my_experiment --output-dir experiments_custom

# 目录已存在时强制接管覆盖
ztxexp init-template --name my_experiment --no-interactive --force
```

生成目录默认位于：`<project-root>/experiments/<experiment_name>/`。  
主脚本 `main_experiment.py` 内置 `run/analyze/clean` 子命令，可直接执行实验、结果聚合与清理示例。

参数说明（`init-vibe` / `remove-vibe`）：

- `--project-root PATH`：目标项目目录，默认当前工作目录。
- `--agents-file PATH`：显式目标文件；未传时按 `AGENTS.md -> agents.md -> agents.MD` 自动复用。
- `--dry-run`：仅展示 diff，不写文件。

参数说明（`init-vibe` / `show-vibe`）：

- `--profile {webcoding,codex,cursor,cline,copilot}`：默认 `webcoding`。
- `--language {bilingual,zh,en}`：默认 `bilingual`。

参数说明（`init-skill`）：

- `--project-root PATH`：目标项目目录，默认当前工作目录。
- `--target {skills,codex,both}`：skill 写入目标；不传时进入 1/2/3 交互选择。
- `--language {bilingual,zh,en}`：生成的 `SKILL.md` 语言，默认 `bilingual`。
- `--dry-run`：仅预览变更，不写文件。
- `--no-interactive`：禁用交互，默认回退到 `skills/`。
- `--force`：允许覆盖未受管目录（谨慎使用）。

参数说明（`remove-skill`）：

- `--project-root PATH`：目标项目目录，默认当前工作目录。
- `--target {skills,codex,both}`：删除范围；不传时默认 `both`。
- `--dry-run`：仅预览将删除的目标。
- `--force`：允许删除未受管目录（默认仅删除受管安装）。

参数说明（`init-template`）：

- `--project-root PATH`：目标项目目录，默认当前工作目录。
- `--name NAME`：模板名称；交互模式可不传，`--no-interactive` 时必须传。
- `--output-dir PATH`：输出根目录，默认 `<project-root>/experiments`。
- `--dry-run`：仅预览目录与文件计划，不写入文件。
- `--no-interactive`：关闭交互问答并采用推荐默认配置。
- `--force`：目标目录已存在且未受管时允许接管覆盖。
- `--yes`：交互模式下所有问题采用推荐默认值，加速初始化。

受管区块标记：

- `<!-- ztxexp:vibe:start -->`
- `<!-- ztxexp:vibe:end -->`

## 示例模板库（可复制）

模板库目标是“复制后只改业务逻辑”，尽量覆盖常见 Python 实验场景：

1. 基础构建：最小实验、网格+变体、多种子复现、manager/runner 解耦。
2. 并行调度：`process_pool`、`joblib`、`dynamic`、非法配置 `SkipRun`。
3. 结果分析：DataFrame 导出、CSV、透视表、清理策略、排行榜。
4. ML 场景：分类、回归、时序、异常检测、推荐排序。
5. LLM 场景：Prompt、RAG、Tool Use、安全评测、服务压测。
6. 工程运维：消融、预算受限搜索、断点恢复、数据版本对比、复现性审计。

文档中可直接复制代码：

- [示例模板库导航](https://ztxtech.github.io/ztxexp/examples-lib/)
- [模板索引表](https://ztxtech.github.io/ztxexp/examples-lib/catalog/)
- [场景复制矩阵](https://ztxtech.github.io/ztxexp/examples-lib/matrix/)

## 常见坑

1. 返回值不是 `dict | None`
   会被判定为失败，并写入 `error.log`。

2. 仍按旧版 `_SUCCESS` 判断成功
   v0.4 不再使用 `_SUCCESS`，以 `run.json` 为准。

3. 直接把大文件写在 run 根目录
   建议统一放到 `artifacts/`，便于后续清理和归档。

4. `dynamic` 模式用于生产实时场景
   `dynamic` 是实验特性（experimental），更适合离线批任务。

## API 导航

文档采用“源码注释驱动”模式，不再手工维护 API Markdown：

1. `mkdocs build` 时自动扫描 `ztxexp/*.py`；
2. 自动生成首页 `index.md` 与 `reference/` API 页面；
3. `mkdocstrings` 从类/函数 docstring 渲染参数、返回值与示例。

推荐先看用户手册，再查 API：

- [用户手册（开发流程与产物协议）](https://ztxtech.github.io/ztxexp/user-manual.zh/)
- [Vibe Coding 指南（Agent 场景配置）](https://ztxtech.github.io/ztxexp/vibe-coding.zh/)
- [发布流程（版本号、tag 与 PyPI 发布）](https://ztxtech.github.io/ztxexp/release.zh/)
- [API 参考（函数与类型签名）](https://ztxtech.github.io/ztxexp/reference/ztxexp/)

文档站源码与构建：

- 页面源码在 `docs_src/`；`docs/` 只是 `mkdocs build` 的静态产物，已忽略提交，不要把它当文档源手工改。
- 首页 `index.md` 由本 README 自动生成，`reference/` 与 `examples-lib/` 由 [`scripts/gen_ref_pages.py`](https://github.com/ztxtech/ztxexp/blob/main/scripts/gen_ref_pages.py) 在构建时生成，仓库里没有对应的 Markdown 文件。
- 模板库页面来自 `examples/template_library`；该目录不在 sdist/wheel 里，构建环境缺少它时站点会显示说明页，而不是直接构建失败。
- 构建时依赖会往终端打两条升级告示（`mkdocs-material` 的 EOL 提示、`properdocs` 的 MkDocs 2 提示），都是上游包自己的噪音，不影响构建结果；想关掉可以加 `NO_MKDOCS_2_WARNING=1 DISABLE_MKDOCS_2_WARNING=true`，两个变量分别对应这两条。

常用命令：

```bash
pip install -e ".[docs]"
mkdocs build --strict
mkdocs serve
# 或使用脚本：sh mk.sh build / sh mk.sh serve
```

可选追踪器安装：

```bash
pip install "ztxexp[mlflow]"
pip install "ztxexp[wandb]"
```

## 贡献

欢迎提交 Issue 或 PR：

- Issues: https://github.com/ztxtech/ztxexp/issues
- Repository: https://github.com/ztxtech/ztxexp

## 许可证

MIT License
