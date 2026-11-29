"""Require useful source-level documentation on every shipped Python function."""

import ast
from pathlib import Path

PACKAGE = Path(__file__).resolve().parents[1] / "custom_components" / "cap_alerts"


def test_runtime_function_docstrings():
    """Keep the complete production-function documentation inventory covered."""
    missing = []
    count = 0
    for path in sorted(PACKAGE.rglob("*.py")):
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                count += 1
                doc = ast.get_docstring(node)
                if not doc or len(doc.strip()) < 12:
                    missing.append(
                        f"{path.relative_to(PACKAGE)}:{node.lineno}:{node.name}"
                    )
    assert count > 800
    assert not missing, "Missing runtime documentation:\n" + "\n".join(missing)
