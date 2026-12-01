"""Interpret bounded geometric predicates without executing model-supplied Python."""

import ast
import operator


_BINARY = {ast.Add: operator.add, ast.Sub: operator.sub, ast.Mult: operator.mul,
           ast.FloorDiv: operator.floordiv, ast.Mod: operator.mod}
_COMPARE = {ast.Eq: operator.eq, ast.NotEq: operator.ne, ast.Lt: operator.lt,
            ast.LtE: operator.le, ast.Gt: operator.gt, ast.GtE: operator.ge}


def _compile_ast(source):
    if not isinstance(source, str) or not 0 < len(source) <= 512:
        raise ValueError("几何表达式长度无效。")
    try:
        root = ast.parse(source, mode="eval")
    except (SyntaxError, ValueError, RecursionError):
        raise ValueError("几何表达式语法无效。") from None

    def check(node):
        if isinstance(node, ast.Expression):
            check(node.body)
        elif isinstance(node, ast.Constant):
            if type(node.value) is not int or abs(node.value) > 1_000_000:
                raise ValueError("几何表达式只支持有限整数。")
        elif isinstance(node, ast.Name):
            if node.id not in {"x", "y", "z"}:
                raise ValueError("几何表达式只支持 x、y、z 坐标。")
        elif isinstance(node, ast.BinOp) and type(node.op) in _BINARY:
            check(node.left)
            check(node.right)
        elif isinstance(node, ast.UnaryOp) and isinstance(node.op, (ast.USub, ast.UAdd, ast.Not)):
            check(node.operand)
        elif isinstance(node, ast.BoolOp) and isinstance(node.op, (ast.And, ast.Or)):
            for value in node.values:
                check(value)
        elif isinstance(node, ast.Compare) and all(type(op) in _COMPARE for op in node.ops):
            check(node.left)
            for value in node.comparators:
                check(value)
        else:
            raise ValueError("几何表达式包含不支持的操作。")

    check(root)

    def calculate(node, coordinates):
        if isinstance(node, ast.Expression):
            return calculate(node.body, coordinates)
        if isinstance(node, ast.Constant):
            return node.value
        if isinstance(node, ast.Name):
            return coordinates[node.id]
        if isinstance(node, ast.BinOp):
            result = _BINARY[type(node.op)](calculate(node.left, coordinates), calculate(node.right, coordinates))
            if abs(result) > 1_000_000_000:
                raise ValueError("几何表达式的中间值过大。")
            return result
        if isinstance(node, ast.UnaryOp):
            value = calculate(node.operand, coordinates)
            return not value if isinstance(node.op, ast.Not) else -value if isinstance(node.op, ast.USub) else value
        if isinstance(node, ast.BoolOp):
            values = (calculate(value, coordinates) for value in node.values)
            return all(values) if isinstance(node.op, ast.And) else any(values)
        left = calculate(node.left, coordinates)
        for op, right_node in zip(node.ops, node.comparators, strict=True):
            right = calculate(right_node, coordinates)
            if not _COMPARE[type(op)](left, right):
                return False
            left = right
        return True

    return root, calculate


def predicate(source):
    """Return a predicate over integer x, y, z; reject calls, attributes and Python execution."""
    root, calculate = _compile_ast(source)

    def matches(point):
        try:
            return bool(calculate(root, dict(zip(("x", "y", "z"), point, strict=True))))
        except ZeroDivisionError:
            raise ValueError("几何表达式不能除以零。") from None

    return matches


def integer_expression(source):
    """Return a safe integer evaluator over (x, y, z) for heightfields (e.g. roof_courses)."""
    root, calculate = _compile_ast(source)

    def evaluate(point):
        try:
            val = calculate(root, dict(zip(("x", "y", "z"), point, strict=True)))
        except ZeroDivisionError:
            raise ValueError("几何表达式不能除以零。") from None
        if type(val) is not int:
            raise ValueError("高度表达式必须返回整数半格高度。")
        return val

    return evaluate
