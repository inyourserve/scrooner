"""A module-level name bound twice silently replaces the first: total_debt.py had two BORROWING_WORD_LB patterns and the printed-dash
hold ran on the narrower one."""
import ast
import collections
import os


def test_no_module_level_name_in_total_debt_is_bound_twice():
    with open(os.path.join(os.path.dirname(os.path.abspath(__file__)), 'total_debt.py')) as fh:
        tree = ast.parse(fh.read())
    seen = collections.Counter()
    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.ClassDef)):
            seen[node.name] += 1
        elif isinstance(node, (ast.Assign, ast.AnnAssign)):
            for target in node.targets if isinstance(node, ast.Assign) else [node.target]:
                seen.update(x.id for x in ast.walk(target) if isinstance(x, ast.Name) and isinstance(x.ctx, ast.Store))
    assert [name for name, n in seen.items() if n > 1] == []
