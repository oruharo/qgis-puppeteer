"""
Code Analyzer for Python Execution Safety

This module analyzes Python code using AST (Abstract Syntax Tree)
to determine risk level and detect potentially dangerous operations.

静的に見るだけなので、危険なコードを全部は見つけられない。そのため ``"safe"`` は
「知っている書き方だけでできている」ときに限り、知らないもの（別名での呼び出し、
知らない名前・モジュール・構文など）が 1 つでもあれば ``"medium"`` 以上にする。
終わらないループやメモリを使い切る計算で QGIS を固めるものも、"safe" にしない。
"""

from __future__ import annotations

import ast
import re
from collections.abc import Iterable, Iterator
from typing import Literal, NamedTuple

RiskLevel = Literal["safe", "medium", "dangerous"]


# Known safe read-only methods (QGIS/PyQGIS)
SAFE_READONLY_METHODS = {
    # QgsProject
    "QgsProject.instance",
    "mapLayers",
    "mapLayersByName",
    "layerTreeRoot",
    # Layer operations (read-only)
    "getFeatures",
    "featureCount",
    "fields",
    "name",
    "source",
    "crs",
    "extent",
    "selectedFeatures",
    "selectedFeatureCount",
    # Geometry operations (read-only)
    "asWkt",
    "asPoint",
    "asPolyline",
    "asPolygon",
    "area",
    "length",
    "centroid",
    "boundingBox",
    "contains",
    "intersects",
    "distance",
    "geometry",
    "geometryType",
    "wkbType",
    "isEmpty",
    "xMinimum",
    "xMaximum",
    "yMinimum",
    "yMaximum",
    # Attribute operations (read-only)
    "attribute",
    "attributes",
    "fieldNameIndex",
    "names",
    "count",
    # どの種類のものにもある読み取り
    "id",
    "isValid",
    "providerType",
    "authid",
    "fileName",
    "title",
    # dict
    "keys",
    "values",
    "items",
    "get",
    # iface operations (read-only)
    "mapCanvas",
    "activeLayer",
    "layerTreeView",
}

# 数を返すもの。掛け算してよい（文字列やリストの掛け算は、メモリを使い切れる）
NUMERIC_METHODS = {
    "featureCount",
    "selectedFeatureCount",
    "fieldNameIndex",
    "count",
    "area",
    "length",
    "distance",
    "xMinimum",
    "xMaximum",
    "yMinimum",
    "yMaximum",
}

# Dangerous methods that modify data
DANGEROUS_METHODS = {
    # Layer editing
    "startEditing",
    "commitChanges",
    "rollBack",
    "addFeature",
    "deleteFeature",
    "changeGeometry",
    "changeAttributeValue",
    "deleteAttribute",
    "addAttribute",
    # Layer management
    "addMapLayer",
    "removeMapLayer",
    "removeAllMapLayers",
    # File operations
    "remove",
    "unlink",
    "rmdir",
    "rmtree",
    # Database operations (common patterns)
    "execute",
    "executemany",
    "commit",
    # Settings
    "setValue",
    "setSettings",
}

# Dangerous modules
DANGEROUS_MODULES = {
    "os",
    "subprocess",
    "shutil",
    "pathlib",
    # os の中身（``from nt import system``）
    "nt",
    "posix",
}

# import しても "safe" のままにするモジュール
SAFE_MODULES = {
    "collections",
    "datetime",
    "decimal",
    "fractions",
    "itertools",
    "json",
    "math",
    "qgis.core",
    "re",
    "statistics",
    "string",
}

# 代入なしで読んでよい名前。組み込みの eval / getattr などは入れない（別名を付けて
# 呼べるため）。ここにある名前に代入するコードも "safe" にしない
SAFE_NAMES = {
    "QgsProject",
    "iface",
    "bool",
    "dict",
    "float",
    "int",
    "len",
    "list",
    "print",
    "range",
    "set",
    "sorted",
    "str",
    "tuple",
}

# import したモジュールから読んでよいもの。モジュールの属性には、そのモジュールが
# import したもの（``json.codecs.sys``）もあり、そこから何にでも届く
SAFE_MODULE_VALUES = {"math": {"pi", "e", "tau", "inf", "nan"}}

# "safe" なコードに出てきてよい構文。呼び出し・名前・属性・import は CodeVisitor が、
# 計算の大きさは _SizeChecker が見る。ここに無いもの（while・関数やクラスの定義・with・
# try・べき乗・シフト・削除など、新しい Python で増えるもの）があれば "safe" にしない。
# まとめのクラス（``ast.operator`` など）は書かない。中身が増えると黙って通る
SAFE_NODES = (
    ast.Module,
    ast.Expr,
    ast.Assign,
    ast.AnnAssign,
    ast.AugAssign,
    ast.If,
    ast.For,
    ast.Break,
    ast.Continue,
    ast.Pass,
    ast.Call,
    ast.keyword,
    ast.Import,
    ast.ImportFrom,
    ast.alias,
    ast.Name,
    ast.Attribute,
    ast.Subscript,
    ast.Slice,
    ast.Starred,
    ast.Constant,
    ast.List,
    ast.Tuple,
    ast.Set,
    ast.Dict,
    ast.ListComp,
    ast.SetComp,
    ast.DictComp,
    ast.GeneratorExp,
    ast.comprehension,
    ast.BinOp,
    ast.UnaryOp,
    ast.BoolOp,
    ast.Compare,
    ast.IfExp,
    ast.JoinedStr,
    ast.FormattedValue,
    ast.Load,
    ast.Store,
    *(ast.Add, ast.Sub, ast.Mult, ast.Div, ast.FloorDiv, ast.Mod),
    *(ast.BitAnd, ast.BitOr, ast.BitXor, ast.RShift),
    *(ast.Invert, ast.Not, ast.UAdd, ast.USub),
    *(ast.And, ast.Or),
    *(ast.Eq, ast.NotEq, ast.Lt, ast.LtE, ast.Gt, ast.GtE),
    *(ast.Is, ast.IsNot, ast.In, ast.NotIn),
)


class CodeAnalyzer:
    """Analyzes Python code for safety and risk level."""

    @staticmethod
    def analyze(code: str) -> dict:
        """Analyze code and return detailed information.

        Args:
            code: Python code to analyze

        Returns:
            Dictionary with analysis results:
            - risk_level: "safe", "medium", or "dangerous"
            - methods_used: List of method calls found
            - dangerous_operations: List of dangerous operations detected
            - modules_imported: List of modules imported
            - has_file_io: Whether code contains file I/O
            - has_db_ops: Whether code contains database operations

        判定できないコード（構文の誤り、NUL や半端な surrogate を含むもの、深すぎる入れ子）は
        例外を出さず、``"dangerous"`` と ``error`` を返す。
        """
        try:
            return CodeAnalyzer._analyze(code)
        except SyntaxError as e:
            error = f"Syntax error: {e}"
        except Exception as e:  # noqa: BLE001 - RecursionError・MemoryError・ValueError など
            error = f"Could not analyze the code: {type(e).__name__}: {e}"
        return {
            "risk_level": "dangerous",
            "error": error,
            "methods_used": [],
            "dangerous_operations": [],
            "modules_imported": [],
            "has_file_io": False,
            "has_db_ops": False,
        }

    @staticmethod
    def _analyze(code: str) -> dict:
        tree = ast.parse(code)
        visitor = CodeVisitor()
        visitor.visit(tree)
        # 知らない書き方があれば、大きさを見るまでもない
        if not visitor.has_unknown and not _SizeChecker().is_bounded(tree):
            visitor.has_unknown = True

        # Determine risk level
        risk_level = CodeAnalyzer._determine_risk_level(visitor)

        return {
            "risk_level": risk_level,
            "methods_used": list(visitor.methods),
            "dangerous_operations": list(visitor.dangerous_ops),
            "modules_imported": list(visitor.imports),
            "has_file_io": visitor.has_file_io,
            "has_db_ops": visitor.has_db_ops,
        }

    @staticmethod
    def _determine_risk_level(visitor: CodeVisitor) -> RiskLevel:
        """Determine overall risk level based on visitor results.

        Args:
            visitor: CodeVisitor instance with analysis results

        Returns:
            Risk level: "safe", "medium", or "dangerous"
        """
        # Check for dangerous operations
        if visitor.dangerous_ops:
            return "dangerous"

        # Check for file I/O or database operations
        if visitor.has_file_io or visitor.has_db_ops:
            return "dangerous"

        # Check for dangerous modules
        # ``import os.path`` からも os の中身に届くので、先頭の名前で見る
        if any(module.split(".")[0] in DANGEROUS_MODULES for module in visitor.imports):
            return "dangerous"

        # 知らないメソッド・名前・構文（CodeVisitor が見つけたもの）
        if visitor.has_unknown:
            return "medium"

        # 代入していない、知らない名前（eval など）
        if visitor.names_read - visitor.names_bound - SAFE_NAMES:
            return "medium"

        # 知っている名前の付け替え（``QgsProject = 別のもの``）
        if visitor.names_bound & SAFE_NAMES:
            return "medium"

        # All checks passed
        return "safe"


class CodeVisitor(ast.NodeVisitor):
    """AST visitor to collect information about code."""

    def __init__(self) -> None:
        self.methods: set[str] = set()
        self.dangerous_ops: set[str] = set()
        self.imports: set[str] = set()
        self.has_file_io = False
        self.has_db_ops = False
        # "safe" と言い切れないものがあったか（SAFE_NODES に無い構文など）
        self.has_unknown = False
        self.names_read: set[str] = set()
        self.names_bound: set[str] = set()
        # import で付いた名前 → (モジュール, その中の名前。モジュール自身なら None)
        self._imported: dict[str, tuple[str, str | None]] = {}
        # 代入やループで付いた名前。``Qgs`` で始まっていても、QGIS のクラスではない
        self._assigned: set[str] = set()

    def visit_Module(self, node: ast.Module) -> None:
        # 使うほうが先に書かれていても分かるように、import は先に集める
        for child in ast.walk(node):
            if isinstance(child, ast.Import):
                for alias in child.names:
                    name = alias.asname or alias.name.split(".")[0]
                    self._note_import(name, (alias.name, None))
            elif isinstance(child, ast.ImportFrom):
                for alias in child.names:
                    self._note_import(alias.asname or alias.name, (child.module or "", alias.name))
            elif isinstance(child, ast.Name) and isinstance(child.ctx, ast.Store):
                self._assigned.add(child.id)
        self.generic_visit(node)

    def _note_import(self, name: str, origin: tuple[str, str | None]) -> None:
        if self._imported.setdefault(name, origin) != origin:
            self.has_unknown = True  # 同じ名前に 2 つ。どちらを指すか分からない

    def _is_qgis_class(self, name: str) -> bool:
        """QGIS のクラスの名前か。``import json as QgsX`` のような別名は違う。"""
        if name in self._assigned or not _looks_like_qgis_class(name):
            return False
        module, value = self._imported.get(name, ("qgis.core", name))
        return (
            module.split(".")[0] == "qgis" and value is not None and _looks_like_qgis_class(value)
        )

    def visit(self, node: ast.AST) -> None:
        if not isinstance(node, SAFE_NODES):
            self.has_unknown = True
        super().visit(node)

    def visit_Name(self, node: ast.Name) -> None:
        """Visit variable reads and writes."""
        if isinstance(node.ctx, ast.Load):
            self.names_read.add(node.id)
            module, value = self._imported.get(node.id, ("", ""))
            if node.id in self._imported and not (
                self._is_qgis_class(node.id) or value in SAFE_MODULE_VALUES.get(module, ())
            ):
                self.has_unknown = True  # モジュールや関数を、別のものに渡せる
        else:
            self.names_bound.add(node.id)
            if node.id.startswith("__"):
                self.has_unknown = True  # ``__builtins__`` など

    def visit_Attribute(self, node: ast.Attribute) -> None:
        """Visit attribute access（呼び出しは visit_Call が見る）。"""
        if not self._is_known_value(node):
            self.has_unknown = True
        if self._is_module_value(node):
            self.names_read.add(node.value.id)  # type: ignore[attr-defined]
            return
        self.generic_visit(node)

    def _is_known_value(self, node: ast.Attribute) -> bool:
        """読むだけと分かる属性か（``math.pi``・``Qgis.GeometryType.Point``）。

        属性への代入は、知っているメソッドを別のものに替えられる。``_`` で始まる属性
        （``__class__`` など）からは、何にでも届く。
        """
        if not isinstance(node.ctx, ast.Load) or node.attr.startswith("_"):
            return False
        if self._is_module_value(node):
            return True
        root: ast.expr = node
        while isinstance(root, ast.Attribute):
            root = root.value
        return isinstance(root, ast.Name) and self._is_qgis_class(root.id)

    def _is_module_value(self, node: ast.Attribute) -> bool:
        if not isinstance(node.value, ast.Name) or not isinstance(node.ctx, ast.Load):
            return False
        module, value = self._imported.get(node.value.id, ("", ""))
        return value is None and node.attr in SAFE_MODULE_VALUES.get(module, ())

    def visit_Subscript(self, node: ast.Subscript) -> None:
        if not isinstance(node.ctx, ast.Load):
            self.has_unknown = True  # 返ってきた dict や ``sys.modules`` を書き換えられる
        self.generic_visit(node)

    def visit_FormattedValue(self, node: ast.FormattedValue) -> None:
        # 幅は、桁の多い数（``f"{x:9999999999}"``）ならメモリを使い切れる
        spec = node.format_spec
        if spec is not None and not (
            isinstance(spec, ast.JoinedStr)
            and all(
                isinstance(part, ast.Constant) and not re.search(r"\d{4}", str(part.value))
                for part in spec.values
            )
        ):
            self.has_unknown = True
        self.generic_visit(node)

    def visit_Call(self, node: ast.Call) -> None:
        """Visit function/method calls."""
        # Extract method name
        method_name = self._get_call_name(node)
        if not isinstance(node.func, ast.Attribute):
            # ``name()`` は、SAFE_READONLY_METHODS にある名前でも別物（import や代入で
            # 付けた名前かもしれない）。``x[0]()`` などは、何を呼ぶか分からない
            self.has_unknown = True
            if method_name is None:
                self.methods.add(ast.unparse(node.func))
        elif not self._is_known_method(node.func):
            self.has_unknown = True
        if method_name:
            self.methods.add(method_name)

            # Check if dangerous
            if any(dangerous in method_name for dangerous in DANGEROUS_METHODS):
                self.dangerous_ops.add(method_name)

            # Check for file I/O
            if any(
                file_op in method_name for file_op in ["open", "write", "read", "remove", "unlink"]
            ):
                self.has_file_io = True

            # Check for database operations
            if any(
                db_op in method_name for db_op in ["execute", "executemany", "commit", "rollback"]
            ):
                self.has_db_ops = True

        if isinstance(node.func, ast.Attribute):
            self.visit(node.func.value)  # メソッドの名前は、いま見た
            for child in (*node.args, *node.keywords):
                self.visit(child)
        else:
            self.generic_visit(node)

    def _is_known_method(self, func: ast.Attribute) -> bool:
        """読むだけのメソッドか。何のメソッドかは分からないので、最後の名前で見る。"""
        owner = func.value
        if isinstance(owner, ast.Name) and f"{owner.id}.{func.attr}" in SAFE_READONLY_METHODS:
            return True
        if isinstance(owner, ast.Name) and owner.id in self._imported:
            return self._is_qgis_class(owner.id) and func.attr in SAFE_READONLY_METHODS
        return func.attr in SAFE_READONLY_METHODS

    def visit_Import(self, node: ast.Import) -> None:
        """Visit import statements."""
        for alias in node.names:
            self.imports.add(alias.name)
            self._bind_import(alias.name, alias.asname or alias.name.split(".")[0])
        self.generic_visit(node)

    def visit_ImportFrom(self, node: ast.ImportFrom) -> None:
        """Visit from...import statements."""
        if node.module:
            self.imports.add(node.module)
        for alias in node.names:
            module = "" if node.level else node.module or ""
            # 知っているクラスをそのままの名前で import するだけなら、付け替えではない
            same = module == "qgis.core" and alias.asname in (None, alias.name)
            bound = None if same and alias.name in SAFE_NAMES else alias.asname or alias.name
            self._bind_import(module, bound)
        self.generic_visit(node)

    def _bind_import(self, module: str, name: str | None) -> None:
        if module not in SAFE_MODULES or name == "*":
            self.has_unknown = True
        if name is not None:
            self.names_bound.add(name)

    def _get_call_name(self, node: ast.Call) -> str | None:
        """Extract the full name of a function/method call.

        Args:
            node: AST Call node

        Returns:
            Full method name (e.g., "QgsProject.instance") or None
        """
        if isinstance(node.func, ast.Name):
            return node.func.id
        if isinstance(node.func, ast.Attribute):
            parts = []
            current = node.func
            while isinstance(current, ast.Attribute):
                parts.append(current.attr)
                current = current.value
            if isinstance(current, ast.Name):
                parts.append(current.id)
            return ".".join(reversed(parts))
        return None


def _looks_like_qgis_class(name: str) -> bool:
    return name == "Qgis" or re.match(r"Qgs[A-Z]", name) is not None


class _Unbounded(Exception):  # noqa: N818 - 誤りではなく、判定を打ち切る合図
    """終わらないか、大きくなりすぎるかもしれない。"""


class _Size(NamedTuple):
    """値の大きさの見積もり。"""

    size: int = 1  # 要素・文字・桁の数。入れ子は開いて数える
    number: bool = False  # 数だけでできている
    opaque: bool = False  # QGIS から読んだもの。回すと何回になるか分からない
    inner: bool = False  # 中の要素が opaque
    element: int = 1  # いちばん大きい要素の大きさ

    def item(self) -> _Size:
        """中の要素 1 つ。"""
        return _Size(self.element, False, self.inner, self.inner, self.element)

    def times(self) -> int:
        """回すと何回になるか。"""
        return _UNKNOWN_TIMES if self.opaque else self.size


_OPAQUE = _Size(opaque=True, inner=True)
# 数の分からないくり返し（地物の一覧など）を、何回とみなすか。2 つ重なると LIMIT を超える
_UNKNOWN_TIMES = 2000


class _SizeChecker:
    """実行せずに、ループの回数と値の大きさに上限があるかを見る。

    ``x = [x, x]`` や ``x = x * x`` を重ねると、短いコードでも値は倍々に大きくなる。
    QGIS から読んだもの（レイヤや地物の一覧）は、いくつあるか分からない。1 回なめるのは
    ふつうの読み取りで、重ねて回すと（地物どうしを総当たりするなど）終わらないことがある。
    """

    LIMIT = 3_900_000
    MAX_LOOP_DEPTH = 3
    MAX_PASSES = 4

    def __init__(self) -> None:
        self._names: dict[str, _Size] = {}
        self._repeats = 1  # いま見ている所が何回動くか
        self._depth = 0

    def is_bounded(self, tree: ast.Module) -> bool:
        try:
            self._run(tree.body)
        except _Unbounded:
            return False
        return True

    def _run(self, body: Iterable[ast.stmt]) -> None:
        for node in body:
            if isinstance(node, ast.Assign):
                self._assign(node.targets, node.value)
            elif isinstance(node, ast.AnnAssign):
                if node.value is not None:
                    self._bind(node.target, self._size(node.value))
            elif isinstance(node, ast.AugAssign):
                size = self._operate(node.op, self._size(node.target), self._size(node.value))
                if not size.number:
                    # リストなどはその場で伸びる。回しているリストなら、ループが終わらない
                    raise _Unbounded
                self._bind(node.target, size)
            elif isinstance(node, ast.If):
                self._size(node.test)
                self._run_branches(node.body, node.orelse)
            elif isinstance(node, ast.For):
                self._run_loop(node)
            elif isinstance(node, ast.Expr):
                self._size(node.value)
            elif isinstance(node, ast.ImportFrom):
                for alias in node.names:
                    number = alias.name in SAFE_MODULE_VALUES.get(node.module or "", ())
                    self._names[alias.asname or alias.name] = _Size(number=number)

    def _assign(self, targets: list[ast.expr], value: ast.expr) -> None:
        size = self._size(value)
        for target in targets:
            if (
                isinstance(target, ast.Tuple)
                and isinstance(value, ast.Tuple)
                and len(target.elts) == len(value.elts)
                and not any(isinstance(e, ast.Starred) for e in (*target.elts, *value.elts))
            ):
                sizes = [self._size(item) for item in value.elts]  # ``x, y = 1, 2``
                for i, item in enumerate(target.elts):
                    self._bind(item, sizes[i])
            else:
                self._bind(target, size)

    def _run_branches(self, *bodies: list[ast.stmt]) -> None:
        before = dict(self._names)
        after = dict(before)
        for body in bodies:
            self._names = dict(before)
            self._run(body)
            after = _joined(after, self._names)
        self._names = after

    def _run_loop(self, node: ast.For) -> None:
        size = self._size(node.iter)
        with self._repeated(size.times()):
            for _ in range(self.MAX_PASSES):
                before = dict(self._names)
                self._bind(node.target, size.item())
                self._run(node.body)
                self._names = _joined(before, self._names)
                if self._names == before:
                    break
            else:
                raise _Unbounded  # 回るたびに大きくなる
        self._run(node.orelse)

    def _repeated(self, times: int) -> _Repeat:
        return _Repeat(self, times)

    def _bind(self, target: ast.expr, size: _Size) -> None:
        if isinstance(target, ast.Name):
            self._names[target.id] = size
        elif isinstance(target, (ast.Tuple, ast.List)):
            for item in target.elts:
                self._bind(item, size.item())
        elif isinstance(target, ast.Starred):
            self._bind(target.value, size)

    def _size(self, node: ast.expr | None) -> _Size:
        size = self._measure(node) if node is not None else _Size()
        if size.size * self._repeats > self.LIMIT:
            raise _Unbounded
        return size

    def _measure(self, node: ast.expr) -> _Size:
        if isinstance(node, ast.Constant):
            return _constant_size(node.value)
        if isinstance(node, ast.Name):
            return self._names.get(node.id, _OPAQUE)
        if isinstance(node, ast.BinOp):
            return self._operate(node.op, self._size(node.left), self._size(node.right))
        if isinstance(node, ast.UnaryOp):
            return self._size(node.operand)
        if isinstance(node, ast.Call):
            method = node.func.attr if isinstance(node.func, ast.Attribute) else ""
            owner = self._size(node.func.value) if isinstance(node.func, ast.Attribute) else _OPAQUE
            for argument in (*node.args, *(keyword.value for keyword in node.keywords)):
                self._size(argument)
            if method in NUMERIC_METHODS:
                return _Size(number=True)
            if method in ("keys", "values", "items") and not owner.opaque:
                return owner
            return owner.item() if method == "get" and not owner.opaque else _OPAQUE
        if isinstance(node, (ast.ListComp, ast.SetComp, ast.GeneratorExp, ast.DictComp)):
            return self._comprehension(node)
        if isinstance(node, (ast.Compare, ast.BoolOp, ast.IfExp)):
            sizes = [self._size(child) for child in _expressions(node)]
            if isinstance(node, ast.IfExp):
                sizes = sizes[1:]  # 先頭は条件
            return _merged(sizes)
        if isinstance(node, ast.Attribute):
            # CodeVisitor が通すのは、``math.pi`` などの数と、QGIS のクラスの定数だけ
            return _Size(
                number=isinstance(node.value, ast.Name)
                and not _looks_like_qgis_class(node.value.id)
            )
        if isinstance(node, ast.Subscript):
            # 1 つ取り出すだけなら、くり返しの中でも全部はなめない
            owner = self._measure(node.value)
            self._size(node.slice)
            return owner if isinstance(node.slice, ast.Slice) or owner.opaque else owner.item()
        if isinstance(node, ast.Slice):
            for child in _expressions(node):
                self._size(child)
            return _Size()
        # リスト・dict・f-string など：中身を足す
        return _container([self._size(child) for child in _expressions(node)])

    def _operate(self, op: ast.operator, left: _Size, right: _Size) -> _Size:
        number = left.number and right.number
        if isinstance(op, ast.Mult) and not number:
            raise _Unbounded  # ``[0] * 10 ** 11``
        if isinstance(op, ast.Mod) and not left.number:
            raise _Unbounded  # ``"%9999999999d" % 1``
        size = _merged([left, right])
        if number and not isinstance(op, ast.Mult):
            return size
        return size._replace(size=left.size + right.size)

    def _comprehension(
        self, node: ast.ListComp | ast.SetComp | ast.GeneratorExp | ast.DictComp
    ) -> _Size:
        names = dict(self._names)
        loops = []
        total = 1
        try:
            for generator in node.generators:
                size = self._size(generator.iter)
                total *= size.times()
                loop = self._repeated(size.times())
                loop.__enter__()
                loops.append(loop)
                self._bind(generator.target, size.item())
                for condition in generator.ifs:
                    self._size(condition)
            results = [node.key, node.value] if isinstance(node, ast.DictComp) else [node.elt]
            one = _container([self._size(result) for result in results])
            return one._replace(size=1 + total * (one.size - 1))
        finally:
            for loop in reversed(loops):
                loop.__exit__(None, None, None)
            self._names = names


class _Repeat:
    """``with`` の中を ``times`` 回くり返すものとして数える。"""

    def __init__(self, checker: _SizeChecker, times: int) -> None:
        self._checker = checker
        self._times = max(1, times)

    def __enter__(self) -> None:
        self._checker._depth += 1
        self._checker._repeats *= self._times
        if (
            self._checker._depth > _SizeChecker.MAX_LOOP_DEPTH
            or self._checker._repeats > _SizeChecker.LIMIT
        ):
            raise _Unbounded

    def __exit__(self, *_: object) -> None:
        self._checker._depth -= 1
        self._checker._repeats //= self._times


def _constant_size(value: object) -> _Size:
    if isinstance(value, (str, bytes)):
        return _Size(1 + len(value))
    if isinstance(value, int):
        return _Size(1 + value.bit_length() // 32, number=True)
    return _Size(number=isinstance(value, (float, complex)))


def _container(items: list[_Size]) -> _Size:
    """``items`` を並べたもの。"""
    return _Size(
        size=1 + sum(item.size for item in items),
        inner=any(item.opaque or item.inner for item in items),
        element=max((item.size for item in items), default=1),
    )


def _merged(sizes: list[_Size]) -> _Size:
    """どれになるか分からないとき（枝分かれなど）の、いちばん大きい見積もり。"""
    return _Size(
        size=max(size.size for size in sizes),
        number=all(size.number for size in sizes),
        opaque=any(size.opaque for size in sizes),
        inner=any(size.inner for size in sizes),
        element=max(size.element for size in sizes),
    )


def _joined(a: dict[str, _Size], b: dict[str, _Size]) -> dict[str, _Size]:
    """どちらの枝を通ったか分からないときの、名前ごとの大きさ。"""
    return {**a, **{name: _merged([a.get(name, size), size]) for name, size in b.items()}}


def _expressions(node: ast.expr) -> Iterator[ast.expr]:
    for child in ast.iter_child_nodes(node):
        if isinstance(child, ast.expr):
            yield child
