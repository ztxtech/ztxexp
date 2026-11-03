"""发布前校验 git tag 与包版本是否一致。

发布工作流在构建产物之前调用该脚本，确认三方版本完全一致：

1. 触发发布的 git tag（形如 ``v1.1.0``）；
2. ``pyproject.toml`` 中的 ``[project] version``；
3. ``ztxexp/__init__.py`` 中的 ``__version__``。

三者只要有一处对不上，说明即将上传到 PyPI 的产物与 tag 不符，
此时必须中止发布。脚本只做只读校验，不修改任何文件。

用法::

    python scripts/check_release.py v1.1.0

退出码：``0`` 表示三方一致；``1`` 表示不一致、参数非法或版本信息无法解析。
"""

from __future__ import annotations

import argparse
import platform
import re
import sys
from collections.abc import Sequence
from pathlib import Path
from typing import Any

# 仓库根目录：本脚本位于 <root>/scripts/check_release.py。
REPO_ROOT = Path(__file__).resolve().parents[1]
# 包版本号的唯一源码位置（发行版本以 pyproject.toml 为准，运行时以该常量为准）。
PACKAGE_INIT = Path("ztxexp") / "__init__.py"
# 只匹配模块级赋值，避免把注释或文档字符串里的示例当成版本号。
_PACKAGE_VERSION_PATTERN = re.compile(
    r"""^__version__\s*=\s*["'](?P<version>[^"']+)["']""",
    re.MULTILINE,
)
# tag 允许带 v/V 前缀，其余部分必须由数字开头，拒绝空串和明显的分支名。
_TAG_PATTERN = re.compile(r"""^[vV]?(?P<version>\d[\w.!+-]*)$""")


def _load_pyproject(root: Path) -> dict[str, Any]:
    """解析仓库根目录下的 ``pyproject.toml``。

    Args:
        root: 仓库根目录。

    Returns:
        解析后的 TOML 字典。

    Raises:
        RuntimeError: 文件缺失、无法解析，或当前解释器没有 ``tomllib`` 时抛出。
    """
    try:
        import tomllib
    except ModuleNotFoundError as exc:  # Python 3.10 的标准库尚未内置 tomllib。
        raise RuntimeError(
            "解析 pyproject.toml 需要标准库 tomllib（Python >= 3.11），"
            f"当前解释器为 {platform.python_version()}；请改用 Python >= 3.11 运行本脚本"
        ) from exc

    pyproject_path = root / "pyproject.toml"
    if not pyproject_path.is_file():
        raise RuntimeError(f"未找到 pyproject.toml: {pyproject_path}")
    try:
        with pyproject_path.open("rb") as file_obj:
            return tomllib.load(file_obj)
    except (OSError, ValueError) as exc:
        raise RuntimeError(f"无法解析 pyproject.toml: {exc}") from exc


def _read_project_version(root: Path) -> str:
    """读取 ``pyproject.toml`` 中声明的项目版本。

    Args:
        root: 仓库根目录。

    Returns:
        ``[project] version`` 字段的字符串值。

    Raises:
        RuntimeError: 字段缺失、为空或不是字符串时抛出。
    """
    data = _load_pyproject(root)
    project = data.get("project")
    version = project.get("version") if isinstance(project, dict) else None
    if not isinstance(version, str) or not version:
        raise RuntimeError("pyproject.toml 缺少 [project] version 字段或该字段不是非空字符串")
    return version


def _read_package_version(root: Path) -> str:
    """从 ``ztxexp/__init__.py`` 源码中读取 ``__version__``。

    这里用正则读取源码而不是 ``import ztxexp``，原因是导入包会连带加载
    numpy/pandas/tracking 等运行时依赖，发布校验不应要求这些依赖就位，
    也不应产生导入副作用。

    Args:
        root: 仓库根目录。

    Returns:
        包内声明的版本号字符串。

    Raises:
        RuntimeError: 入口文件缺失，或其中找不到 ``__version__`` 赋值时抛出。
    """
    init_path = root / PACKAGE_INIT
    if not init_path.is_file():
        raise RuntimeError(f"未找到包入口文件: {init_path}")
    source = init_path.read_text(encoding="utf-8")
    match = _PACKAGE_VERSION_PATTERN.search(source)
    if match is None:
        raise RuntimeError(f"{init_path} 中未找到 __version__ 赋值语句")
    return match.group("version")


def _normalize_tag(tag: str) -> str | None:
    """把 git tag 归一化为版本号字符串。

    Args:
        tag: 原始 tag，例如 ``v1.1.0``；``v``/``V`` 前缀可省略。

    Returns:
        去掉前缀后的版本号；tag 格式非法时返回 ``None``。
    """
    match = _TAG_PATTERN.fullmatch(tag.strip())
    return match.group("version") if match is not None else None


def check_versions(tag: str, pyproject_version: str, package_version: str) -> list[str]:
    """校验 tag、``pyproject.toml`` 与包内 ``__version__`` 三方一致。

    这是纯比较函数，文件读取由调用方完成，便于单独测试。

    Args:
        tag: 待发布的 git tag，形如 ``v1.1.0``。
        pyproject_version: ``pyproject.toml`` 中声明的版本号。
        package_version: ``ztxexp/__init__.py`` 中声明的 ``__version__``。

    Returns:
        不一致项的中文描述列表；空列表表示三方版本一致。
    """
    tag_version = _normalize_tag(tag)
    if tag_version is None:
        return [f"tag 格式非法: {tag!r}，应形如 v1.1.0"]

    errors: list[str] = []
    if tag_version != pyproject_version:
        errors.append(
            f"tag 版本 {tag_version!r} 与 pyproject.toml version {pyproject_version!r} 不一致"
        )
    if tag_version != package_version:
        errors.append(
            f"tag 版本 {tag_version!r} 与 {PACKAGE_INIT} 的 __version__ {package_version!r} 不一致"
        )
    if pyproject_version != package_version:
        errors.append(
            f"pyproject.toml version {pyproject_version!r} 与 {PACKAGE_INIT} "
            f"的 __version__ {package_version!r} 不一致"
        )
    return errors


def main(argv: Sequence[str] | None = None) -> int:
    """命令行入口：校验版本一致性并返回进程退出码。

    Args:
        argv: 参数列表，默认取 ``sys.argv[1:]``。

    Returns:
        ``0`` 表示三方一致，``1`` 表示不一致或校验过程出错。
    """
    parser = argparse.ArgumentParser(
        prog="check_release.py",
        description="校验 git tag、pyproject.toml 与 ztxexp/__init__.py 的版本是否一致",
    )
    parser.add_argument("tag", help="待发布的 git tag，例如 v1.1.0")
    args = parser.parse_args(argv)

    try:
        pyproject_version = _read_project_version(REPO_ROOT)
        package_version = _read_package_version(REPO_ROOT)
    except RuntimeError as exc:
        print(f"[check_release] 错误: {exc}", file=sys.stderr)
        return 1

    tag_version = _normalize_tag(args.tag)
    errors = check_versions(args.tag, pyproject_version, package_version)

    print(f"[check_release] tag 版本           : {tag_version or args.tag}")
    print(f"[check_release] pyproject.toml     : {pyproject_version}")
    print(f"[check_release] ztxexp/__init__.py : {package_version}")

    if errors:
        for error in errors:
            print(f"[check_release] 不一致: {error}", file=sys.stderr)
        if tag_version is None:
            print("[check_release] 发布中止：tag 格式非法，应形如 v1.1.0", file=sys.stderr)
        else:
            print(
                "[check_release] 发布中止：请先统一 pyproject.toml、ztxexp/__init__.py "
                "与 tag 的版本号",
                file=sys.stderr,
            )
        return 1

    print("[check_release] 通过：三方版本一致")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
