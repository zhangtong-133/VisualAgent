"""用标准库检查项目内的静态依赖，包括函数内导入和相对导入。"""

import ast
import sys
import unittest
from importlib.util import resolve_name
from pathlib import Path

SOURCE = Path(__file__).resolve().parents[1] / "src" / "visual_agent"
# 只列跨层依赖。同层内部可自由拆分文件，应用与装配入口负责组合具体实现。
DEPENDENCIES = {
    "domain": set(),
    "ports": {"domain"},
    "runtime": {"domain", "ports"},
    "capabilities": set(),
    "adapters": {"domain", "ports", "capabilities"},
    "infrastructure": {"domain", "ports"},
}


def imports(source: str, package: str):
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Import):
            for name in node.names:
                yield node.lineno, name.name
        elif isinstance(node, ast.ImportFrom):
            module = resolve_name("." * node.level + (node.module or ""), package)
            # from visual_agent import adapters 和 from .. import adapters 也要识别。
            if module == "visual_agent":
                for name in node.names:
                    yield node.lineno, f"{module}.{name.name}"
            else:
                yield node.lineno, module


def allowed(layer: str, module: str) -> bool:
    root, _, rest = module.partition(".")
    if root == "visual_agent":
        target = rest.partition(".")[0]
        return target == layer or target in DEPENDENCIES[layer]
    if root in {"sqlite3", "_sqlite3"}:
        return layer == "infrastructure"
    if layer in {"domain", "ports", "runtime"}:
        return root in sys.stdlib_module_names
    return True


class ArchitectureTests(unittest.TestCase):
    def test_sqlite_is_reserved_for_infrastructure_in_checked_layers(self):
        for layer in DEPENDENCIES:
            with self.subTest(layer=layer):
                self.assertEqual(allowed(layer, "sqlite3.dbapi2"), layer == "infrastructure")
                self.assertEqual(allowed(layer, "_sqlite3"), layer == "infrastructure")

    def test_layer_dependencies(self):
        violations = []
        for layer in DEPENDENCIES:
            files = sorted((SOURCE / layer).rglob("*.py"))
            self.assertTrue(files, f"未找到 {layer} 源码，请检查测试扫描范围")
            for path in files:
                package = ".".join(path.parent.relative_to(SOURCE.parent).parts)
                for line, module in imports(path.read_text(encoding="utf-8"), package):
                    if not allowed(layer, module):
                        violations.append(f"{path.relative_to(SOURCE)}:{line} 不应依赖 {module}")
        self.assertFalse(violations, "\n".join(violations))

    def test_relative_and_nested_imports_cannot_bypass_core_rules(self):
        code = (
            "from .. import adapters\n"
            "from ..domain import models\n"
            "def load():\n"
            "    import sqlite3 as db, cv2\n"
            "    from visual_agent import infrastructure\n"
        )
        forbidden = [name for _, name in imports(code, "visual_agent.runtime")
                     if not allowed("runtime", name)]
        self.assertEqual(forbidden, [
            "visual_agent.adapters", "sqlite3", "cv2", "visual_agent.infrastructure",
        ])
