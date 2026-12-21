from nsl_compiler import libast
from nsl_compiler.libast import EXTENTION_ORDER
from dataclasses import dataclass, field

# from queue import LifoQueue


@dataclass(frozen=True)
class SymbolMeta:
    id_: str
    type_: str
    subtype: str | None

    @property
    def assinable(self):
        return self.subtype == "VAR"

    @property
    def to_arg(self):
        return f"{self.type_} {self.id_}"


@dataclass()
class EvalExprResult:
    id_: str
    type_: str = "i64"


@dataclass(frozen=False)
class VisitorState:
    store_counter: int = 0
    label_counter: int = 0
    symbols: dict[str, SymbolMeta] = field(default_factory=dict)
    global_const_ptrs: list[str] = field(default_factory=list)

    labels: set[str] = field(default_factory=set)

    function: str = None
    function_return_type: str = None
    label: str = None
    output: str = """
declare i32 @strcmp(ptr, ptr)
"""  # init header

    branching_nest_queue: list = field(default_factory=list)
    # LLVM IR behaves stange when 2 br instructions go next to each other in the same label
    # so we track "label clousure"
    # Also, there is no fall-through between labels, so we use this flag to explicitly branch into another label
    label_terminated: bool = False

    def reserve_id(self) -> str:
        # SSA registers must have unique ids within the function.
        ident = f"%s{self.store_counter}"
        self.store_counter += 1
        return ident

    def reserve_label(self, comment: str = None) -> str:
        if comment is not None:
            ident = f"L{self.label_counter}_{comment}"
        else:
            ident = f"L{self.label_counter}"
        self.label_counter += 1
        return ident

    def post_instruction(self, inst: str) -> None:
        assert self.function is not None
        assert self.label is not None
        assert not self.label_terminated, "Instruction after block terminator"

        self.output += f"  {inst}\n"
        if inst.split()[0] in {"br", "ret"}:
            self.label_terminated = True

    def branch_if_open(self, target: str) -> None:
        if not self.label_terminated:
            self.post_instruction(f"br label %{target}")

    def switch_label(self, label: str = None) -> str:
        if label is None:
            label = self.reserve_label()

        if label == self.label:
            return

        assert self.function is not None
        assert label not in self.labels

        assert self.label_terminated, "Previous block needs a terminator"

        self.output += f"\n{label}:\n"
        self.label = label
        self.labels.add(label)
        self.label_terminated = False

        return label

    def add_string_literal(self, value: str) -> str:
        data = value.encode("utf-8") + b"\x00"
        name = f"@.str.{len(self.global_const_ptrs)}"

        encoded = "".join(
            chr(byte) if 32 <= byte <= 126 and byte not in (34, 92) else f"\\{byte:02x}"
            for byte in data
        )

        self.global_const_ptrs.append(
            f'{name} = private constant [{len(data)} x i8] c"{encoded}"'
        )
        return name

    def switch_function(
        self,
        name: str,
        ret_type: str,
        params: list[libast.Ident] | None = None,
        external: bool = False,
    ) -> None:
        if name == self.function:
            return

        functions = {
            name: symbol
            for name, symbol in self.symbols.items()
            if symbol.type_ == "function"
        }
        assert name not in functions

        self.function_return_type = ret_type

        if self.function is not None:
            assert self.label_terminated
            self.output += "}\n\n"

        if not external:
            self.function = name
            self.label = "entry"
            self.labels = {"entry"}
        else:
            self.function = None
            self.label = None
            self.labels = set()

        self.label_terminated = False
        self.store_counter = 0
        self.label_counter = 0
        self.symbols = functions
        self.symbols[name] = SymbolMeta(
            id_=name,
            type_="function",
            subtype=ret_type,
        )

        func_params = []
        if params is not None:
            for param_node in params:
                assert isinstance(param_node, libast.Param)
                node = param_node.elems[0]

                type_ = node.subtype

                if not external:
                    ident_ = self.reserve_id()

                    self.symbols[node.value] = SymbolMeta(
                        id_=ident_,
                        type_=type_,
                        subtype="VAL",
                    )
                    func_params.append(f"{type_} {ident_}")
                else:
                    func_params.append(f"{type_}")

        func_params = ", ".join(func_params)

        if not external:
            self.output += f"define {ret_type} @{name}({func_params}) {{\nentry:\n"
        else:
            self.output += f"declare {ret_type} @{name}({func_params})\n"


class Visitor:
    def __init__(self):
        self.state: VisitorState = None

    def _assert(self, cond: bool, node: libast.ASTNode, message: str) -> None:
        if not cond:
            raise RuntimeError(
                f"Error: line {node.line}, column {node.column}: {message}"
            )

    def _allocate(self, type_: str = "i64", *, node: libast.ASTNode) -> str:
        ident = self.state.reserve_id()
        self.state.post_instruction(f"{ident} = alloca {type_}, align 8")
        return ident

    def _store(
        self, dst_id: str, src_id: str, type_: str = "i64", *, node: libast.ASTNode
    ) -> None:
        self.state.post_instruction(f"store {type_} {src_id}, ptr {dst_id}, align 8")

    def _cast_integer(
        self,
        *,
        src_expr: EvalExprResult,
        dst_type: str,
        dst_id: str = None,
        bool_with_truncate: bool = False,
    ) -> EvalExprResult:
        """
        Lazy integer type extention/truncation with `zext` used always
        """

        assert src_expr.type_ in EXTENTION_ORDER
        assert dst_type in EXTENTION_ORDER

        if src_expr.type_ == dst_type:
            return src_expr

        if dst_type == "i1" and not bool_with_truncate:
            return self._int_to_bool(src_expr=src_expr, dst_id=dst_id)

        way = "sext"
        if EXTENTION_ORDER[src_expr.type_] > EXTENTION_ORDER[dst_type]:
            way = "trunc"
        elif src_expr.type_ == "i1":
            way = "zext"

        if dst_id is None:
            dst_id = self.state.reserve_id()

        self.state.post_instruction(
            f"{dst_id} = {way} {src_expr.type_} {src_expr.id_} to {dst_type}"
        )

        return EvalExprResult(
            id_=dst_id,
            type_=dst_type,
        )

    def _int_to_bool(
        self, *, src_expr: EvalExprResult, dst_id: str = None
    ) -> EvalExprResult:
        """
        Lazy convertion to bool
        """

        if src_expr.type_ == "i1":
            return EvalExprResult(
                id_=src_expr.id_,
                type_="i1",
            )

        assert (
            src_expr.type_ in EXTENTION_ORDER
        ), f"cannot convert {src_expr.type_} to bool ('i1')"

        if dst_id is None:
            dst_id = self.state.reserve_id()

        self.state.post_instruction(
            f"{dst_id} = icmp ne {src_expr.type_} {src_expr.id_}, 0"
        )

        return EvalExprResult(id_=dst_id, type_="i1")

    def _is_integer_type(self, type_: str) -> bool:
        assert type_ is not None
        return type_ in EXTENTION_ORDER

    def _castable(self, lhs_type: str, rhs_type: str) -> bool:
        if lhs_type == rhs_type:
            return True

        if lhs_type in EXTENTION_ORDER and rhs_type in EXTENTION_ORDER:
            return True

        return False

    def _mutual_cast(
        self,
        *,
        lhs_expr: EvalExprResult,
        rhs_expr: EvalExprResult,
        target_type: str = None,
    ) -> tuple[EvalExprResult, EvalExprResult]:
        """
        Takes 2 expression's results and lazily tries to cast it in following order:
            1. To target type
            2. If both are integers, cast to bigger (e.g i32, i64 -> i64, i64)
            ...
            If none succeded, throw RuntimeError

        Return order is [cast(lhs_expr), cast(rhs_expr)]
        """

        if target_type is None:
            if self._is_integer_type(lhs_expr.type_) and self._is_integer_type(
                rhs_expr.type_
            ):
                target_type = (
                    lhs_expr.type_
                    if EXTENTION_ORDER[lhs_expr.type_] > EXTENTION_ORDER[rhs_expr.type_]
                    else rhs_expr.type_
                )
            else:
                raise NotImplementedError

        if lhs_expr.type_ == target_type == rhs_expr.type_:
            return (lhs_expr, rhs_expr)

        assert self._castable(lhs_expr.type_, target_type)
        assert self._castable(rhs_expr.type_, target_type)

        return (
            self._cast_integer(
                src_expr=lhs_expr, dst_type=target_type, bool_with_truncate=False
            ),
            self._cast_integer(
                src_expr=rhs_expr, dst_type=target_type, bool_with_truncate=False
            ),
        )

    def _eval_binary_expression(
        self, node: libast.BinaryOperationExpr
    ) -> EvalExprResult:
        lhs = self._eval_expression(node.elems[0])

        store_id = self.state.reserve_id()
        return_type = None

        if lhs.type_ == "ptr":
            self._assert(
                isinstance(node, libast.EqExpr),
                node,
                "Pointers (e.g strings) must participate only in equality expression (`==`)",
            )

            rhs = self._eval_expression(node.elems[1])

            self._assert(
                lhs.type_ == rhs.type_,
                node,
                f"value of different type {rhs.type_} cannot be compared to pointer (e.g. string)",
            )

            store_id_strcmp = self.state.reserve_id()
            self.state.post_instruction(
                f"{store_id_strcmp} = call i32 @strcmp(ptr {lhs.id_}, ptr {rhs.id_})"
            )

            self.state.post_instruction(
                f"{store_id} = icmp {node.subtype} i32 {store_id_strcmp}, 0"
            )

            return EvalExprResult(
                store_id,
                type_="i1",
            )

        match node:
            case libast.BinaryArithmeticExpr():
                rhs = self._eval_expression(node.elems[1])
                # lhs, rhs = self._mutual_cast(lhs_expr=lhs, rhs_expr=rhs) # NOTE: NOT ALLOWED

                self._assert(
                    lhs.type_ == rhs.type_,
                    node,
                    "values of different types cannot be mixed in expressions. Use cast<Type>(expr) to explicitly convert between types.",
                )

                self.state.post_instruction(
                    f"{store_id} = {node.subtype} {lhs.type_} {lhs.id_}, {rhs.id_}"
                )
                return_type = lhs.type_
            case libast.EqExpr() | libast.RelExpr():
                rhs = self._eval_expression(node.elems[1])
                # lhs, rhs = self._mutual_cast(lhs_expr=lhs, rhs_expr=rhs)
                self._assert(
                    lhs.type_ == rhs.type_,
                    node,
                    "values of different types cannot be mixed in expressions. Use cast<Type>(expr) to explicitly convert between types.",
                )

                self.state.post_instruction(
                    f"{store_id} = icmp {node.subtype} {lhs.type_} {lhs.id_}, {rhs.id_}"
                )
                return_type = "i1"
            case libast.LogicalAndExpr() | libast.LogicalOrExpr():
                lhs = self._int_to_bool(src_expr=lhs)
                lhs_label = self.state.label
                rhs_label = self.state.reserve_label("logic_rhs")
                finish_label = self.state.reserve_label("logic_finish")

                if isinstance(node, libast.LogicalAndExpr):
                    self.state.post_instruction(
                        f"br i1 {lhs.id_}, label %{rhs_label}, label %{finish_label}"
                    )
                else:
                    self.state.post_instruction(
                        f"br i1 {lhs.id_}, label %{finish_label}, label %{rhs_label}"
                    )

                self.state.switch_label(rhs_label)
                rhs = self._eval_expression(node.elems[1])
                rhs = self._int_to_bool(src_expr=rhs)
                # Nested logical expressions can finish in a different block.
                rhs_end_label = self.state.label

                self.state.branch_if_open(finish_label)
                self.state.switch_label(finish_label)

                self.state.post_instruction(
                    f"{store_id} = phi i1 [ {lhs.id_}, %{lhs_label} ], [ {rhs.id_}, %{rhs_end_label} ]"
                )
                return_type = "i1"
            case _:
                raise RuntimeError(f"Unknown node for binary expression parser: {node}")

        assert return_type is not None
        return EvalExprResult(
            id_=store_id,
            type_=return_type,
        )

    def _eval_expression(
        self, node: libast.ExpressionStatement, auto_literal_type: str = None
    ) -> EvalExprResult:
        match node:
            case libast.BinaryOperationExpr():
                return self._eval_binary_expression(node)
            case libast.IntLiteral():
                return EvalExprResult(
                    id_=str(node.value),
                    type_=(
                        node.subtype if auto_literal_type not in EXTENTION_ORDER else auto_literal_type
                    ),
                )
            case libast.BoolLiteral():
                return EvalExprResult(
                    id_=str(int(node.value)),
                    type_=(
                        node.subtype if auto_literal_type not in EXTENTION_ORDER else auto_literal_type
                    ),
                )
            case libast.StringLiteral():
                return EvalExprResult(
                    id_=self.state.add_string_literal(node.value),
                    type_="ptr",
                )
            case libast.Ident():
                symbol = self.state.symbols[node.value]
                if symbol.subtype == "VAR":
                    store_id = self.state.reserve_id()
                    self.state.post_instruction(
                        f"{store_id} = load {symbol.type_}, ptr {symbol.id_}, align 8"
                    )
                    return EvalExprResult(
                        id_=store_id,
                        type_=symbol.type_,
                    )
                return EvalExprResult(id_=symbol.id_, type_=symbol.type_)
            case libast.UnaryMinus():
                expr = self._eval_expression(node.elems[0])
                store_id = self.state.reserve_id()
                self.state.post_instruction(
                    f"{store_id} = sub {expr.type_} 0, {expr.id_}"
                )
                return EvalExprResult(
                    id_=store_id,
                    type_=expr.type_,
                )
            case libast.LogicalNegate():
                expr = self._eval_expression(node.elems[0])
                store_id = self.state.reserve_id()
                self.state.post_instruction(
                    f"{store_id} = icmp eq {expr.type_} {expr.id_}, 0"
                )

                return EvalExprResult(id_=store_id, type_="i1")
            case libast.Call():
                args = [self._eval_expression(expr) for expr in node.elems[1:]]

                parsed_args = ", ".join(f"{arg.type_} {arg.id_}" for arg in args)

                if node.subtype != "void":
                    store_id = self.state.reserve_id()
                    self.state.post_instruction(
                        f"{store_id} = call {node.subtype} @{node.elems[0].value}({parsed_args})"
                    )
                else:
                    store_id = None
                    self.state.post_instruction(
                        f"call {node.subtype} @{node.elems[0].value}({parsed_args})"
                    )

                return EvalExprResult(
                    id_=store_id,
                    type_=node.subtype,
                )
            case libast.Cast():
                expr = self._eval_expression(node.elems[0])

                self._assert(
                    node.subtype in EXTENTION_ORDER and expr.type_ in EXTENTION_ORDER,
                    node,
                    f"Trying to cast {expr.type_} to {node.subtype}, which is not possible",
                )

                return self._cast_integer(src_expr=expr, dst_type=node.subtype)

        self._assert(False, node, f"Failed to eval expression {node}")

    def _declare(self, node: libast.DeclarationStatement) -> None:

        name = node.elems[0].value
        target_type = node.elems[0].subtype

        expr = self._eval_expression(node.elems[1], auto_literal_type=target_type)

        self._assert(
            expr.type_ == target_type,
            node,
            f"Type mismatch ({target_type} != {expr.type_})",
        )

        if node.subtype == "VAR":
            alloc_id = self._allocate(expr.type_, node=node)
            self._store(alloc_id, expr.id_, expr.type_, node=node)

            self.state.symbols[name] = SymbolMeta(alloc_id, expr.type_, "VAR")
            return

        # Keep the initializer operand, since val is immutable.
        self.state.symbols[name] = SymbolMeta(expr.id_, expr.type_, "VAL")

    def _generate_if_else(self, node: libast.IfStatement):
        expr_res = self._eval_expression(node.elems[0])
        expr_res = self._int_to_bool(src_expr=expr_res)

        label_if, label_finish = self.state.reserve_label(
            "if_body"
        ), self.state.reserve_label("if_else_finish")

        if len(node.elems) == 3:
            label_else = self.state.reserve_label("else_body")

            self.state.post_instruction(
                f"br i1 {expr_res.id_}, label %{label_if}, label %{label_else}"
            )

            self.state.switch_label(label_else)
            self.generate(node.elems[2])

            else_terminated = self.state.label_terminated
            self.state.branch_if_open(label_finish)
        else:
            self.state.post_instruction(
                f"br i1 {expr_res.id_}, label %{label_if}, label %{label_finish}"
            )

        self.state.switch_label(label_if)
        self.generate(node.elems[1])

        if len(node.elems) == 3 and else_terminated and self.state.label_terminated:
            return

        self.state.branch_if_open(label_finish)
        self.state.switch_label(label_finish)

    def _generate_while_statement(self, node: libast.WhileStatement):
        label_condition = self.state.reserve_label("while_header")
        label_while = self.state.reserve_label("while_body")
        label_finish = self.state.reserve_label("while_finish")

        self.state.branch_if_open(label_condition)
        self.state.switch_label(label_condition)

        expr_res = self._eval_expression(node.elems[0])
        expr_res = self._int_to_bool(src_expr=expr_res)

        propageted_labes = (label_condition, label_finish)

        self.state.branching_nest_queue.append(propageted_labes)

        self.state.post_instruction(
            f"br i1 {expr_res.id_}, label %{label_while}, label %{label_finish}"
        )

        self.state.switch_label(label_while)

        self.generate(node.elems[1])

        assert (
            self.state.branching_nest_queue.pop() == propageted_labes
        ), "label inconsistency found, during while generation"

        self.state.branch_if_open(label_condition)
        self.state.switch_label(label_finish)

    def generate(self, node: libast.ASTNode) -> libast.ASTNode | None:

        match node:
            case libast.Program():
                self.generate_program(node)
            case libast.Block():
                for inner in node.elems:
                    if self.state.label_terminated:
                        break
                    self.generate(inner)
            case libast.DeclarationStatement():
                self._declare(node)
            case libast.ExpressionStatement():
                self._eval_expression(node)
            case libast.ReturnStatement():
                if len(node.elems) == 0:
                    self._assert(
                        self.state.function_return_type == "void",
                        node,
                        "non-void function does not return anything",
                    )
                    self.state.post_instruction(f"ret void")
                else:
                    expr = self._eval_expression(node.elems[0], auto_literal_type=self.state.function_return_type)
                    self._assert(
                        expr.type_
                        == self.state.function_return_type,  # ["i32", "i64"],
                        node,
                        f"return type {expr.type_} != function type {self.state.function_return_type}",
                    )
                    self.state.post_instruction(f"ret {expr.type_} {expr.id_}")
            case libast.AssignmentStatement():
                symbol = self.state.symbols[node.elems[0].value]
                expr = self._eval_expression(node.elems[1], auto_literal_type=symbol.type_)

                self._assert(
                    expr.type_ == symbol.type_,
                    node,
                    f"Type mismatch ({symbol.type_} != {expr.type_})",
                )
                self._assert(symbol.assinable, node, "Cannot assign to val")

                self._store(symbol.id_, expr.id_, type_=expr.type_, node=node)
            case libast.IfStatement():
                self._generate_if_else(node)
            case libast.WhileStatement():
                self._generate_while_statement(node)
            case libast.BreakStatement():
                self._assert(
                    len(self.state.branching_nest_queue),
                    node,
                    f"Break outside the loop",
                )

                while_finish = self.state.branching_nest_queue[-1][1]
                self.state.post_instruction(f"br label %{while_finish}")
            case libast.ContinueStatement():
                self._assert(
                    len(self.state.branching_nest_queue),
                    node,
                    f"Continue outside the loop",
                )

                while_header = self.state.branching_nest_queue[-1][0]
                self.state.post_instruction(f"br label %{while_header}")
            case _:
                self._assert(False, node, f"Undefined statement {node}")

    def _generate_function(self, function: libast.FuncDecl):
        self.state.switch_function(
            name=function.elems[0].value,
            ret_type=function.subtype,
            params=function.elems[1:-1],
            external=False,
        )

        self.generate(function.elems[-1])

        if function.subtype == "void" and not self.state.label_terminated:
            self.state.post_instruction("ret void")

    def generate_function(self, function: libast.ExternDecl | libast.FuncDecl):

        match function:
            case libast.ExternDecl():
                name = function.elems[0].value

                self.state.switch_function(
                    name=name,
                    ret_type=function.subtype,
                    params=function.elems[1:],
                    external=True,
                )
            case libast.FuncDecl():
                self._generate_function(function)
            case _:
                raise RuntimeError()

    def generate_program(
        self, program: libast.Program, *, state: VisitorState = None
    ) -> str:
        """Emit into an active supplied state, or build a complete main function."""

        if state is None:
            self.state = VisitorState()
        else:
            self.state = state

        for function in program:  # NOTE: grammar-4 Programm contains only functions
            self.generate_function(function)

        if self.state.function is not None:
            self._assert(
                self.state.label_terminated,
                program,
                "Function must contain a return statement",
            )

            # A supplied state leaves function wrapping to its caller.
            if state is None:
                self.state.output += "}\n"
                self.state.function = None
                self.state.label = None

        return "\n".join(
            [
                *self.state.global_const_ptrs,
                self.state.output,
            ]
        )
