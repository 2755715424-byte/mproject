"""Shared utilities (JWT auth, internal service auth, OpenAI-compat LLM router) for ShengYue AI."""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path
from types import ModuleType


def load_module_from_file(unique_name: str, file_path: Path) -> ModuleType:
    """按唯一模块名加载指定路径的 Python 文件，避免多微服务 app/ 包名冲突。"""
    existing = sys.modules.get(unique_name)
    if existing is not None:
        return existing
    spec = importlib.util.spec_from_file_location(unique_name, str(file_path))
    if spec is None or spec.loader is None:
        raise ImportError(f"无法加载模块 {unique_name}: {file_path}")
    mod = importlib.util.module_from_spec(spec)
    sys.modules[unique_name] = mod
    spec.loader.exec_module(mod)
    return mod
