"""Keep table-header selections editable inside the saved Filter expression."""

import ast
from dataclasses import dataclass, field
from .filtering import (
    ANNOTATION, is_annotation, _and_terms, _column_name, _condition_ast, _condition_text, _is_group_ranking, _quoted_columns,
    column_expression, filter_parentheses, remove_unmatched_parentheses,
)


@dataclass(frozen=True)
class HeaderChoice:
    kind: str
    value: object = None

    @property
    def key(self):
        return self.kind, self.value if self.kind == "category" else None

    def expression(self, column):
        if self.kind == "category":
            return f"{column} == {self.value!r}"
        if self.kind == "missing":
            return f"{column} is None"
        if self.kind == "other":
            return "(" + " and ".join([f"{column} is not None"] +
                                      [f"{column} != {label!r}" for label in self.value]) + ")"
        low, high = self.value
        return f"{low!r} <= {column} <= {high!r}"


@dataclass(frozen=True)
class HeaderFilters:
    base: str = ""
    selections: dict = field(default_factory=dict)

    def change(self, column, choice):
        current = self.selections.get(column, ())
        remaining = tuple(item for item in current if item.key != choice.key)
        if choice.kind == "range" or len(remaining) == len(current):
            remaining += (choice,)
        return self.set_choices(column, remaining)

    def set_choices(self, column, choices):
        selections = dict(self.selections)
        if choices:
            selections[column] = tuple(choices)
        else:
            selections.pop(column, None)
        return HeaderFilters(self.base, selections)

    def query(self, *, without=None):
        clauses = []
        for name, choices in self.selections.items():
            if name != without:
                column = "annotation()" if name is ANNOTATION else column_expression(name)
                clauses.append("header_filter(" + " or ".join(choice.expression(column) for choice in choices) + ")")
        if not clauses:
            return self.base
        if self.base:
            source = self.base[6:] if self.base.startswith("where:") else f"text_search({self.base!r})"
            if source.strip():
                clauses.insert(0, f"({source})")
        return "where:" + " and ".join(clauses)


def _header_column(node):
    return ANNOTATION if is_annotation(node) else _column_name(node)


def _read_comparison(node, aliases):
    if not isinstance(node, ast.Compare):
        raise ValueError("Expected a header comparison")
    if len(node.ops) == 2 and all(isinstance(op, ast.LtE) for op in node.ops):
        column = _column_name(node.comparators[0])
        limits = (ast.literal_eval(node.left), ast.literal_eval(node.comparators[1]))
        if all(type(value) in (int, float) for value in limits):
            return aliases.get(column, column), HeaderChoice("range", limits)
    if len(node.ops) != 1:
        raise ValueError("Expected one header comparison")
    column = _header_column(node.left)
    operator, value = node.ops[0], ast.literal_eval(node.comparators[0])
    if isinstance(operator, ast.Eq) and isinstance(value, str):
        return aliases.get(column, column), HeaderChoice("category", value)
    if isinstance(operator, ast.Is) and value is None:
        return aliases.get(column, column), HeaderChoice("missing")
    raise ValueError("Unsupported header comparison")


def _read_choice(node, aliases):
    if not isinstance(node, ast.BoolOp) or not isinstance(node.op, ast.And):
        return _read_comparison(node, aliases)
    missing, *excluded = node.values
    if (not isinstance(missing, ast.Compare) or len(missing.ops) != 1
            or not isinstance(missing.ops[0], ast.IsNot) or ast.literal_eval(missing.comparators[0]) is not None):
        raise ValueError("Expected the Other category")
    name = _header_column(missing.left)
    column = aliases.get(name, name)
    labels = []
    for value in excluded:
        if not isinstance(value, ast.Compare) or len(value.ops) != 1 or not isinstance(value.ops[0], ast.NotEq):
            raise ValueError("Expected an excluded category")
        name = _header_column(value.left)
        if aliases.get(name, name) != column:
            raise ValueError("Expected an excluded category from the same column")
        label = ast.literal_eval(value.comparators[0])
        if not isinstance(label, str):
            raise ValueError("Expected a text category")
        labels.append(label)
    return column, HeaderChoice("other", tuple(labels))


def _read_group(node, aliases):
    if (not isinstance(node, ast.Call) or not isinstance(node.func, ast.Name) or node.func.id != "header_filter"
            or len(node.args) != 1 or node.keywords):
        return None
    value = node.args[0]
    parts = value.values if isinstance(value, ast.BoolOp) and isinstance(value.op, ast.Or) else [value]
    try:
        choices = [_read_choice(part, aliases) for part in parts]
    except ValueError:
        return None
    column = choices[0][0]
    return (column, tuple(choice for _, choice in choices)) if all(name == column for name, _ in choices) else None


def _manual_query(nodes, aliases):
    if not nodes:
        return ""
    if len(nodes) == 1:
        node = nodes[0]
        if (isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id == "text_search"
                and len(node.args) == 1 and isinstance(node.args[0], ast.Constant)):
            text = node.args[0].value
            if isinstance(text, str) and not text.startswith("where:"):
                return text
    node = nodes[0] if len(nodes) == 1 else ast.BoolOp(op=ast.And(), values=nodes)
    return "where:" + _condition_text(node, aliases)


def with_group_ranking(query, clause):
    """Replace the ranking clause while retaining manual and header conditions."""
    filters = read_header_filters(query)
    base = filters.base
    if base.startswith("where:"):
        node, aliases = _condition_ast(base[6:])
        base = _manual_query([term for term in _and_terms(node) if not _is_group_ranking(term)], aliases)
    if clause:
        if base:
            condition = base[6:] if base.startswith("where:") else f"text_search({base!r})"
            clause = f"({condition}) and {clause}"
        base = "where:" + clause
    return HeaderFilters(base, filters.selections).query()


def _add_choices(groups, column, choices):
    unique = {choice.key: choice for choice in (*groups.get(column, ()), *choices)}
    groups[column] = tuple(unique.values())


def _legacy_choice(source):
    try:
        translated, aliases = _quoted_columns(source.strip())
        return _read_choice(ast.parse(translated, mode="eval").body, aliases)
    except (SyntaxError, ValueError):
        return None


def _read_legacy_groups(source):
    """Recover the earlier '(filter) and (header condition)' pattern."""
    pairs, extra = filter_parentheses(source)
    if extra:
        return None
    start, end = 0, len(source)
    suffix = []
    while start in pairs:
        close = pairs[start]
        right = close + len(" and (")
        if source[close + 1:right + 1] != " and (" or pairs.get(right) != end - 1:
            break
        choice = _legacy_choice(source[right + 1:end - 1])
        if choice is None:
            break
        suffix.append(choice)
        start, end = start + 1, close
    if not suffix:
        return None
    base = source[start:end].strip()
    first = _legacy_choice(base)
    if first is not None:
        suffix.append(first)
        base = ""
    groups = {}
    for column, choice in reversed(suffix):
        _add_choices(groups, column, (choice,))
    return HeaderFilters("where:" + base if base else "", groups)


def read_header_filters(query):
    """Separate generated top-level header groups from the user's base Filter."""
    if not query.startswith("where:"):
        return HeaderFilters(query)
    source = query[6:].strip()
    legacy = _read_legacy_groups(source) if source.startswith("(") and " and (" in source else None
    if legacy:
        return legacy
    if "header_filter" not in source:
        return HeaderFilters(query)
    expression, aliases = _quoted_columns(source)
    parsed = ast.parse(expression, mode="eval").body
    parts = parsed.values if isinstance(parsed, ast.BoolOp) and isinstance(parsed.op, ast.And) else [parsed]
    manual, selections = [], {}
    for part in parts:
        group = _read_group(part, aliases)
        if group is None:
            manual.append(part)
        else:
            _add_choices(selections, *group)
    return HeaderFilters(_manual_query(manual, aliases), selections) if selections else HeaderFilters(query)


def normalize_filter_query(query, *, restore=False):
    """Repair the condition text and normalize old or repeated header clauses."""
    query = str(query or "")
    if not query.startswith("where:"):
        return query
    expression = remove_unmatched_parentheses(query[6:]).strip()
    if not expression:
        return ""
    cleaned = "where:" + expression
    try:
        filters = read_header_filters(cleaned)
        if restore and not filters.selections:
            legacy = _legacy_choice(expression)
            if legacy and legacy[0] is not ANNOTATION and legacy[1].expression(column_expression(legacy[0])) == expression:
                return HeaderFilters().change(*legacy).query()
        return filters.query()
    except (SyntaxError, ValueError):
        # Leave other syntax errors to the validator so it can explain them.
        return cleaned
