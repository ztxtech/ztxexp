#!/usr/bin/env sh
set -eu

cmd="${1:-build}"

# 构建时会从两个不同的包各打一条升级告示，各自有独立开关，只设一个仍剩一条：
#   mkdocs-material 的 EOL 提示          -> NO_MKDOCS_2_WARNING=1
#   properdocs 的"改用 ProperDocs"提示   -> DISABLE_MKDOCS_2_WARNING=true
# （properdocs 由 mkdocs-gen-files / mkdocs-literate-nav 传递安装）
NO_MKDOCS_2_WARNING=1
DISABLE_MKDOCS_2_WARNING=true
export NO_MKDOCS_2_WARNING DISABLE_MKDOCS_2_WARNING

case "$cmd" in
  build)
    mkdocs build --strict
    ;;
  serve)
    mkdocs serve
    ;;
  clean)
    rm -rf docs
    ;;
  *)
    echo "Usage: sh mk.sh [build|serve|clean]" >&2
    exit 1
    ;;
esac
