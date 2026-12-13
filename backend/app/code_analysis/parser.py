"""
RepoMind Code Analysis – Tree-sitter Parser & Code Unit Extractor
==================================================================
Parses source files across all seven approved languages:
  Python, JavaScript, TypeScript, Java, Go, C, C++

Extracts structured AST units (function, class, method, import, docstring)
with exact UTF-8 byte slicing, accurate 1-based line numbers, and syntax-error resilience.
"""

from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Set, Tuple
import tree_sitter as ts
import tree_sitter_c
import tree_sitter_cpp
import tree_sitter_go
import tree_sitter_java
import tree_sitter_javascript
import tree_sitter_python
import tree_sitter_typescript

from app.code_analysis.language_detector import is_tsx_file
from app.core.logging import get_logger

logger = get_logger(__name__)

# Cached compiled Language objects per dialect
_LANGUAGE_REGISTRY: Dict[str, ts.Language] = {
    "python": ts.Language(tree_sitter_python.language()),
    "javascript": ts.Language(tree_sitter_javascript.language()),
    "typescript": ts.Language(tree_sitter_typescript.language_typescript()),
    "tsx": ts.Language(tree_sitter_typescript.language_tsx()),
    "java": ts.Language(tree_sitter_java.language()),
    "go": ts.Language(tree_sitter_go.language()),
    "c": ts.Language(tree_sitter_c.language()),
    "cpp": ts.Language(tree_sitter_cpp.language()),
}


@dataclass
class ExtractedCodeUnit:
    """In-memory representation of a single AST-extracted code unit."""
    unit_type: str  # function | class | method | import | docstring
    name: Optional[str]
    qualified_name: Optional[str]
    start_line: int
    end_line: int
    source_text: str
    docstring: Optional[str] = None
    metadata: Dict[str, Any] = field(default_factory=dict)


@dataclass
class ParseResult:
    """Structured result of parsing a single source file."""
    language: str
    units: List[ExtractedCodeUnit]
    has_errors: bool
    error_summary: Optional[str] = None


def _get_parser(language: str, file_path: str = "") -> ts.Parser:
    """Create a configured Tree-sitter parser instance for the given language."""
    dialect = "tsx" if language == "typescript" and is_tsx_file(file_path) else language
    lang_obj = _LANGUAGE_REGISTRY.get(dialect)
    if lang_obj is None:
        raise ValueError(f"Unsupported language for Tree-sitter parser: '{language}'")
    return ts.Parser(lang_obj)


def _node_text(node: ts.Node, source_bytes: bytes) -> str:
    """Extract UTF-8 text corresponding to a Tree-sitter node using byte offsets."""
    return source_bytes[node.start_byte:node.end_byte].decode("utf-8", errors="replace")


def _node_span(node: ts.Node, source_bytes: bytes) -> Tuple[int, int, str]:
    """
    Compute 1-based (start_line, end_line, source_text) accurately, handling nodes
    that terminate at column 0 of the following line (such as C/C++ preprocessor directives).
    """
    start_line = node.start_point.row + 1
    end_line = node.end_point.row + 1
    raw = _node_text(node, source_bytes)
    if node.end_point.column == 0 and end_line > start_line and raw.endswith("\n"):
        end_line -= 1
        raw = raw.rstrip("\r\n")
    return start_line, end_line, raw


def _unquote_string(raw: str) -> str:
    """Clean leading/trailing Python quotes or JS/Java comment delimiters for readable docstrings."""
    text = raw.strip()
    for delim in ('"""', "'''", '"', "'"):
        if text.startswith(delim) and text.endswith(delim) and len(text) >= 2 * len(delim):
            return text[len(delim):-len(delim)].strip()
    return text


def _leading_doc_comment(node: ts.Node, source_bytes: bytes) -> Optional[Tuple[ts.Node, str]]:
    """
    Check if the immediately preceding named sibling is a doc comment (/** ... */ or /// ...).
    Returns (comment_node, raw_comment_text) if contiguous within 1 blank line or adjacent.
    """
    prev = node.prev_named_sibling
    if prev is None:
        return None
    if prev.type not in ("comment", "block_comment", "line_comment"):
        return None
    if (node.start_point.row - prev.end_point.row) > 1:
        return None
    raw = _node_text(prev, source_bytes).strip()
    if raw.startswith("/**") or raw.startswith("///") or raw.startswith("/*") or raw.startswith("//"):
        return prev, raw
    return None


def _collect_error_summary(root: ts.Node) -> Optional[str]:
    """Collect brief summary of syntax error line positions if AST contains ERROR/MISSING nodes."""
    if not root.has_error:
        return None
    error_lines: List[int] = []
    stack = [root]
    while stack and len(error_lines) < 5:
        cur = stack.pop()
        if cur.type == "ERROR" or cur.is_missing:
            error_lines.append(cur.start_point.row + 1)
        for ch in reversed(cur.children):
            if ch.has_error or ch.type == "ERROR" or ch.is_missing:
                stack.append(ch)
    if not error_lines:
        return "Syntax errors detected during parsing."
    lines_str = ", ".join(str(line) for line in sorted(set(error_lines)))
    return f"Partial parse: syntax errors near line(s) {lines_str}."


# ---------------------------------------------------------------------------
# Language-Specific AST Extractors
# ---------------------------------------------------------------------------

def _extract_python_docstring(block_node: Optional[ts.Node], source_bytes: bytes) -> Optional[Tuple[ts.Node, str]]:
    """Extract first-statement string literal docstring from a Python module or block."""
    if block_node is None:
        return None
    for child in block_node.named_children:
        if child.type == "comment":
            continue
        if child.type == "expression_statement" and child.named_children:
            first_expr = child.named_children[0]
            if first_expr.type == "string":
                return first_expr, _unquote_string(_node_text(first_expr, source_bytes))
        break
    return None


def _extract_python(root: ts.Node, source_bytes: bytes) -> List[ExtractedCodeUnit]:
    units: List[ExtractedCodeUnit] = []
    seen_docstring_bytes: Set[Tuple[int, int]] = set()

    # Module docstring
    mod_doc = _extract_python_docstring(root, source_bytes)
    if mod_doc is not None:
        doc_node, doc_text = mod_doc
        s_line, e_line, raw = _node_span(doc_node, source_bytes)
        seen_docstring_bytes.add((doc_node.start_byte, doc_node.end_byte))
        units.append(ExtractedCodeUnit(
            unit_type="docstring",
            name="module",
            qualified_name="module",
            start_line=s_line,
            end_line=e_line,
            source_text=raw,
            docstring=doc_text,
        ))

    def visit(node: ts.Node, scope_stack: List[Tuple[str, str]]) -> None:
        node_type = node.type

        if node_type == "import_statement":
            s_line, e_line, raw = _node_span(node, source_bytes)
            names = [
                _node_text(c, source_bytes)
                for c in node.named_children
                if c.type in ("dotted_name", "aliased_import")
            ]
            units.append(ExtractedCodeUnit(
                unit_type="import",
                name=", ".join(names) if names else raw.replace("import ", "", 1).strip(),
                qualified_name=None,
                start_line=s_line,
                end_line=e_line,
                source_text=raw,
            ))
            return

        if node_type == "import_from_statement":
            s_line, e_line, raw = _node_span(node, source_bytes)
            mod_node = node.child_by_field_name("module_name")
            mod_name = _node_text(mod_node, source_bytes) if mod_node else None
            units.append(ExtractedCodeUnit(
                unit_type="import",
                name=mod_name or raw,
                qualified_name=None,
                start_line=s_line,
                end_line=e_line,
                source_text=raw,
            ))
            return

        if node_type == "decorated_definition":
            definition = node.child_by_field_name("definition")
            if definition is not None and definition.type in ("function_definition", "class_definition"):
                _handle_py_def(definition, outer_node=node, scope_stack=scope_stack)
                return

        if node_type in ("function_definition", "class_definition"):
            _handle_py_def(node, outer_node=node, scope_stack=scope_stack)
            return

        for child in node.named_children:
            visit(child, scope_stack)

    def _handle_py_def(def_node: ts.Node, outer_node: ts.Node, scope_stack: List[Tuple[str, str]]) -> None:
        name_node = def_node.child_by_field_name("name")
        name = _node_text(name_node, source_bytes) if name_node else None
        body_node = def_node.child_by_field_name("body")

        s_line, e_line, raw = _node_span(outer_node, source_bytes)
        doc_res = _extract_python_docstring(body_node, source_bytes)
        doc_clean = doc_res[1] if doc_res else None

        parent_classes = [n for kind, n in scope_stack if kind == "class" and n]

        if def_node.type == "class_definition":
            qname = ".".join(parent_classes + [name]) if name else None
            units.append(ExtractedCodeUnit(
                unit_type="class",
                name=name,
                qualified_name=qname,
                start_line=s_line,
                end_line=e_line,
                source_text=raw,
                docstring=doc_clean,
            ))
            if doc_res is not None:
                doc_node, _ = doc_res
                key = (doc_node.start_byte, doc_node.end_byte)
                if key not in seen_docstring_bytes:
                    seen_docstring_bytes.add(key)
                    ds, de, draw = _node_span(doc_node, source_bytes)
                    units.append(ExtractedCodeUnit(
                        unit_type="docstring",
                        name=name,
                        qualified_name=qname,
                        start_line=ds,
                        end_line=de,
                        source_text=draw,
                        docstring=doc_clean,
                    ))
            if body_node is not None and name:
                visit(body_node, scope_stack + [("class", name)])
            elif body_node is not None:
                visit(body_node, scope_stack)
        else:
            is_method = len(scope_stack) > 0 and scope_stack[-1][0] == "class"
            unit_type = "method" if is_method else "function"
            if is_method and parent_classes and name:
                qname = f"{'.'.join(parent_classes)}.{name}"
            else:
                qname = name
            units.append(ExtractedCodeUnit(
                unit_type=unit_type,
                name=name,
                qualified_name=qname,
                start_line=s_line,
                end_line=e_line,
                source_text=raw,
                docstring=doc_clean,
            ))
            if doc_res is not None:
                doc_node, _ = doc_res
                key = (doc_node.start_byte, doc_node.end_byte)
                if key not in seen_docstring_bytes:
                    seen_docstring_bytes.add(key)
                    ds, de, draw = _node_span(doc_node, source_bytes)
                    units.append(ExtractedCodeUnit(
                        unit_type="docstring",
                        name=name,
                        qualified_name=qname,
                        start_line=ds,
                        end_line=de,
                        source_text=draw,
                        docstring=doc_clean,
                    ))
            if body_node is not None:
                visit(body_node, scope_stack + [("function", name or "")])

    for child in root.named_children:
        visit(child, [])
    return units


def _extract_js_ts(root: ts.Node, source_bytes: bytes) -> List[ExtractedCodeUnit]:
    units: List[ExtractedCodeUnit] = []
    seen_comments: Set[Tuple[int, int]] = set()

    def _record_doc(target_node: ts.Node, comment_owner: ts.Node, name: Optional[str], qname: Optional[str]) -> Optional[str]:
        doc_hit = _leading_doc_comment(comment_owner, source_bytes)
        if doc_hit is None:
            return None
        c_node, c_raw = doc_hit
        if not c_raw.startswith("/**"):
            return None
        key = (c_node.start_byte, c_node.end_byte)
        if key not in seen_comments:
            seen_comments.add(key)
            ds, de, draw = _node_span(c_node, source_bytes)
            units.append(ExtractedCodeUnit(
                unit_type="docstring",
                name=name,
                qualified_name=qname,
                start_line=ds,
                end_line=de,
                source_text=draw,
                docstring=c_raw,
            ))
        return c_raw

    def visit(node: ts.Node, class_stack: List[str], comment_anchor: Optional[ts.Node] = None) -> None:
        anchor = comment_anchor or node
        nt = node.type

        if nt == "import_statement":
            s_line, e_line, raw = _node_span(node, source_bytes)
            src_node = node.child_by_field_name("source")
            mod_name = _unquote_string(_node_text(src_node, source_bytes)) if src_node else raw
            units.append(ExtractedCodeUnit(
                unit_type="import",
                name=mod_name,
                qualified_name=None,
                start_line=s_line,
                end_line=e_line,
                source_text=raw,
            ))
            return

        if nt == "export_statement":
            decl = node.child_by_field_name("declaration")
            if decl is not None:
                visit(decl, class_stack, comment_anchor=node)
                return

        if nt in ("class_declaration", "abstract_class_declaration"):
            name_node = node.child_by_field_name("name")
            name = _node_text(name_node, source_bytes) if name_node else None
            qname = ".".join(class_stack + [name]) if name else None
            doc = _record_doc(node, anchor, name, qname)
            span_node = anchor if anchor.type == "export_statement" else node
            s_line, e_line, raw = _node_span(span_node, source_bytes)
            units.append(ExtractedCodeUnit(
                unit_type="class",
                name=name,
                qualified_name=qname,
                start_line=s_line,
                end_line=e_line,
                source_text=raw,
                docstring=doc,
            ))
            body = node.child_by_field_name("body")
            if body is not None:
                for ch in body.named_children:
                    visit(ch, class_stack + ([name] if name else []))
            return

        if nt == "method_definition":
            name_node = node.child_by_field_name("name")
            name = _node_text(name_node, source_bytes) if name_node else None
            qname = f"{'.'.join(class_stack)}.{name}" if class_stack and name else name
            doc = _record_doc(node, anchor, name, qname)
            s_line, e_line, raw = _node_span(node, source_bytes)
            units.append(ExtractedCodeUnit(
                unit_type="method",
                name=name,
                qualified_name=qname,
                start_line=s_line,
                end_line=e_line,
                source_text=raw,
                docstring=doc,
            ))
            return

        if nt in ("function_declaration", "generator_function_declaration"):
            name_node = node.child_by_field_name("name")
            name = _node_text(name_node, source_bytes) if name_node else None
            doc = _record_doc(node, anchor, name, name)
            span_node = anchor if anchor.type == "export_statement" else node
            s_line, e_line, raw = _node_span(span_node, source_bytes)
            units.append(ExtractedCodeUnit(
                unit_type="function",
                name=name,
                qualified_name=name,
                start_line=s_line,
                end_line=e_line,
                source_text=raw,
                docstring=doc,
            ))
            return

        if nt in ("lexical_declaration", "variable_declaration"):
            for child in node.named_children:
                if child.type == "variable_declarator":
                    val = child.child_by_field_name("value")
                    if val is not None and val.type in ("arrow_function", "function_expression", "function"):
                        name_node = child.child_by_field_name("name")
                        name = _node_text(name_node, source_bytes) if name_node else None
                        doc = _record_doc(child, anchor, name, name)
                        span_node = anchor if anchor.type == "export_statement" else node
                        s_line, e_line, raw = _node_span(span_node, source_bytes)
                        units.append(ExtractedCodeUnit(
                            unit_type="function",
                            name=name,
                            qualified_name=name,
                            start_line=s_line,
                            end_line=e_line,
                            source_text=raw,
                            docstring=doc,
                        ))
            return

        for child in node.named_children:
            visit(child, class_stack)

    for child in root.named_children:
        visit(child, [])
    return units


def _extract_java(root: ts.Node, source_bytes: bytes) -> List[ExtractedCodeUnit]:
    units: List[ExtractedCodeUnit] = []
    seen_comments: Set[Tuple[int, int]] = set()

    def _record_doc(node: ts.Node, name: Optional[str], qname: Optional[str]) -> Optional[str]:
        doc_hit = _leading_doc_comment(node, source_bytes)
        if doc_hit is None:
            return None
        c_node, c_raw = doc_hit
        if not c_raw.startswith("/**"):
            return None
        key = (c_node.start_byte, c_node.end_byte)
        if key not in seen_comments:
            seen_comments.add(key)
            ds, de, draw = _node_span(c_node, source_bytes)
            units.append(ExtractedCodeUnit(
                unit_type="docstring",
                name=name,
                qualified_name=qname,
                start_line=ds,
                end_line=de,
                source_text=draw,
                docstring=c_raw,
            ))
        return c_raw

    def visit(node: ts.Node, class_stack: List[str]) -> None:
        nt = node.type

        if nt == "import_declaration":
            s_line, e_line, raw = _node_span(node, source_bytes)
            imp_name = raw.replace("import", "", 1).replace("static", "", 1).strip().rstrip(";").strip()
            units.append(ExtractedCodeUnit(
                unit_type="import",
                name=imp_name or raw,
                qualified_name=None,
                start_line=s_line,
                end_line=e_line,
                source_text=raw,
            ))
            return

        if nt in ("class_declaration", "interface_declaration", "enum_declaration", "record_declaration"):
            name_node = node.child_by_field_name("name")
            name = _node_text(name_node, source_bytes) if name_node else None
            qname = ".".join(class_stack + [name]) if name else None
            doc = _record_doc(node, name, qname)
            s_line, e_line, raw = _node_span(node, source_bytes)
            units.append(ExtractedCodeUnit(
                unit_type="class",
                name=name,
                qualified_name=qname,
                start_line=s_line,
                end_line=e_line,
                source_text=raw,
                docstring=doc,
                metadata={"java_kind": nt.replace("_declaration", "")},
            ))
            body = node.child_by_field_name("body")
            if body is not None:
                for ch in body.named_children:
                    visit(ch, class_stack + ([name] if name else []))
            return

        if nt in ("method_declaration", "constructor_declaration"):
            name_node = node.child_by_field_name("name")
            name = _node_text(name_node, source_bytes) if name_node else None
            qname = f"{'.'.join(class_stack)}.{name}" if class_stack and name else name
            doc = _record_doc(node, name, qname)
            s_line, e_line, raw = _node_span(node, source_bytes)
            units.append(ExtractedCodeUnit(
                unit_type="method",
                name=name,
                qualified_name=qname,
                start_line=s_line,
                end_line=e_line,
                source_text=raw,
                docstring=doc,
            ))
            return

        for child in node.named_children:
            visit(child, class_stack)

    for child in root.named_children:
        visit(child, [])
    return units


def _extract_go(root: ts.Node, source_bytes: bytes) -> List[ExtractedCodeUnit]:
    units: List[ExtractedCodeUnit] = []
    seen_comments: Set[Tuple[int, int]] = set()

    def _record_doc(node: ts.Node, name: Optional[str], qname: Optional[str]) -> Optional[str]:
        doc_hit = _leading_doc_comment(node, source_bytes)
        if doc_hit is None:
            return None
        c_node, c_raw = doc_hit
        key = (c_node.start_byte, c_node.end_byte)
        if key not in seen_comments:
            seen_comments.add(key)
            ds, de, draw = _node_span(c_node, source_bytes)
            units.append(ExtractedCodeUnit(
                unit_type="docstring",
                name=name,
                qualified_name=qname,
                start_line=ds,
                end_line=de,
                source_text=draw,
                docstring=c_raw,
            ))
        return c_raw

    for node in root.named_children:
        nt = node.type

        if nt == "import_declaration":
            # Single or grouped imports
            specs = [ch for ch in node.named_children if ch.type == "import_spec"]
            spec_list = [ch for ch in node.named_children if ch.type == "import_spec_list"]
            for sl in spec_list:
                specs.extend([ch for ch in sl.named_children if ch.type == "import_spec"])

            if specs:
                for spec in specs:
                    path_node = spec.child_by_field_name("path")
                    pkg_name = _unquote_string(_node_text(path_node, source_bytes)) if path_node else _node_text(spec, source_bytes)
                    s_line, e_line, raw = _node_span(spec, source_bytes)
                    units.append(ExtractedCodeUnit(
                        unit_type="import",
                        name=pkg_name,
                        qualified_name=None,
                        start_line=s_line,
                        end_line=e_line,
                        source_text=raw,
                    ))
            else:
                s_line, e_line, raw = _node_span(node, source_bytes)
                units.append(ExtractedCodeUnit(
                    unit_type="import",
                    name=raw,
                    qualified_name=None,
                    start_line=s_line,
                    end_line=e_line,
                    source_text=raw,
                ))

        elif nt == "type_declaration":
            for spec in node.named_children:
                if spec.type == "type_spec":
                    type_node = spec.child_by_field_name("type")
                    if type_node is not None and type_node.type in ("struct_type", "interface_type"):
                        name_node = spec.child_by_field_name("name")
                        name = _node_text(name_node, source_bytes) if name_node else None
                        doc = _record_doc(node, name, name)
                        s_line, e_line, raw = _node_span(node, source_bytes)
                        units.append(ExtractedCodeUnit(
                            unit_type="class",
                            name=name,
                            qualified_name=name,
                            start_line=s_line,
                            end_line=e_line,
                            source_text=raw,
                            docstring=doc,
                            metadata={"go_kind": type_node.type.replace("_type", "")},
                        ))

        elif nt == "function_declaration":
            name_node = node.child_by_field_name("name")
            name = _node_text(name_node, source_bytes) if name_node else None
            doc = _record_doc(node, name, name)
            s_line, e_line, raw = _node_span(node, source_bytes)
            units.append(ExtractedCodeUnit(
                unit_type="function",
                name=name,
                qualified_name=name,
                start_line=s_line,
                end_line=e_line,
                source_text=raw,
                docstring=doc,
            ))

        elif nt == "method_declaration":
            name_node = node.child_by_field_name("name")
            name = _node_text(name_node, source_bytes) if name_node else None
            receiver_node = node.child_by_field_name("receiver")
            receiver_name = None
            if receiver_node is not None:
                for pdecl in receiver_node.named_children:
                    ptype = pdecl.child_by_field_name("type")
                    if ptype is not None:
                        receiver_name = _node_text(ptype, source_bytes).lstrip("*").strip()
                        break
            qname = f"{receiver_name}.{name}" if receiver_name and name else name
            doc = _record_doc(node, name, qname)
            s_line, e_line, raw = _node_span(node, source_bytes)
            units.append(ExtractedCodeUnit(
                unit_type="method",
                name=name,
                qualified_name=qname,
                start_line=s_line,
                end_line=e_line,
                source_text=raw,
                docstring=doc,
            ))

    return units


def _extract_c_declarator_name(decl_node: Optional[ts.Node], source_bytes: bytes) -> Optional[str]:
    """Recursively unwrap C/C++ pointer/reference declarators to locate the function identifier."""
    cur = decl_node
    for _ in range(10):
        if cur is None:
            return None
        if cur.type in ("identifier", "field_identifier", "type_identifier", "qualified_identifier", "destructor_name", "operator_name"):
            return _node_text(cur, source_bytes)
        inner = cur.child_by_field_name("declarator")
        if inner is not None:
            cur = inner
            continue
        break
    return None


def _extract_c_cpp(root: ts.Node, source_bytes: bytes, is_cpp: bool) -> List[ExtractedCodeUnit]:
    units: List[ExtractedCodeUnit] = []
    seen_comments: Set[Tuple[int, int]] = set()

    def _record_doc(node: ts.Node, name: Optional[str], qname: Optional[str]) -> Optional[str]:
        doc_hit = _leading_doc_comment(node, source_bytes)
        if doc_hit is None:
            return None
        c_node, c_raw = doc_hit
        if not (c_raw.startswith("/**") or c_raw.startswith("///")):
            return None
        key = (c_node.start_byte, c_node.end_byte)
        if key not in seen_comments:
            seen_comments.add(key)
            ds, de, draw = _node_span(c_node, source_bytes)
            units.append(ExtractedCodeUnit(
                unit_type="docstring",
                name=name,
                qualified_name=qname,
                start_line=ds,
                end_line=de,
                source_text=draw,
                docstring=c_raw,
            ))
        return c_raw

    def visit(node: ts.Node, class_stack: List[str]) -> None:
        nt = node.type

        if nt == "preproc_include":
            s_line, e_line, raw = _node_span(node, source_bytes)
            path_node = node.child_by_field_name("path")
            inc_name = _node_text(path_node, source_bytes) if path_node else raw
            units.append(ExtractedCodeUnit(
                unit_type="import",
                name=inc_name,
                qualified_name=None,
                start_line=s_line,
                end_line=e_line,
                source_text=raw,
            ))
            return

        if is_cpp and nt == "using_declaration":
            s_line, e_line, raw = _node_span(node, source_bytes)
            units.append(ExtractedCodeUnit(
                unit_type="import",
                name=raw.replace("using ", "", 1).rstrip(";").strip(),
                qualified_name=None,
                start_line=s_line,
                end_line=e_line,
                source_text=raw,
            ))
            return

        if nt in ("struct_specifier", "class_specifier"):
            body = node.child_by_field_name("body")
            if body is not None:
                name_node = node.child_by_field_name("name")
                name = _node_text(name_node, source_bytes) if name_node else None
                qname = "::".join(class_stack + [name]) if name else None
                doc = _record_doc(node, name, qname)
                s_line, e_line, raw = _node_span(node, source_bytes)
                units.append(ExtractedCodeUnit(
                    unit_type="class",
                    name=name,
                    qualified_name=qname,
                    start_line=s_line,
                    end_line=e_line,
                    source_text=raw,
                    docstring=doc,
                    metadata={"kind": "struct" if nt == "struct_specifier" else "class"},
                ))
                for ch in body.named_children:
                    visit(ch, class_stack + ([name] if name else []))
                return

        if nt == "function_definition":
            declarator = node.child_by_field_name("declarator")
            full_name = _extract_c_declarator_name(declarator, source_bytes)
            is_method = len(class_stack) > 0 or (is_cpp and full_name is not None and "::" in full_name)
            short_name = full_name.split("::")[-1] if full_name and "::" in full_name else full_name
            if class_stack and short_name:
                qname = f"{'::'.join(class_stack)}::{short_name}"
            else:
                qname = full_name
            doc = _record_doc(node, short_name, qname)
            s_line, e_line, raw = _node_span(node, source_bytes)
            units.append(ExtractedCodeUnit(
                unit_type="method" if is_method else "function",
                name=short_name,
                qualified_name=qname,
                start_line=s_line,
                end_line=e_line,
                source_text=raw,
                docstring=doc,
            ))
            return

        for child in node.named_children:
            visit(child, class_stack)

    for child in root.named_children:
        visit(child, [])
    return units


# ---------------------------------------------------------------------------
# Public Parser Entry Point
# ---------------------------------------------------------------------------

def parse_source_code(source_text: str, language: str, file_path: str = "") -> ParseResult:
    """
    Parse source_text using Tree-sitter for one of the 7 supported languages.
    Handles empty files and syntax errors gracefully without crashing.
    """
    if not source_text or not source_text.strip():
        return ParseResult(language=language, units=[], has_errors=False, error_summary=None)

    parser = _get_parser(language, file_path=file_path)
    source_bytes = source_text.encode("utf-8", errors="replace")
    tree = parser.parse(source_bytes)
    root = tree.root_node
    has_errors = bool(root.has_error)
    err_summary = _collect_error_summary(root) if has_errors else None

    if language == "python":
        units = _extract_python(root, source_bytes)
    elif language in ("javascript", "typescript"):
        units = _extract_js_ts(root, source_bytes)
    elif language == "java":
        units = _extract_java(root, source_bytes)
    elif language == "go":
        units = _extract_go(root, source_bytes)
    elif language == "c":
        units = _extract_c_cpp(root, source_bytes, is_cpp=False)
    elif language == "cpp":
        units = _extract_c_cpp(root, source_bytes, is_cpp=True)
    else:
        raise ValueError(f"Unsupported language: '{language}'")

    return ParseResult(
        language=language,
        units=units,
        has_errors=has_errors,
        error_summary=err_summary,
    )
