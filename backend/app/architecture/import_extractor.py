"""
RepoMind Architecture – Import Extraction & Repository-Scoped Path Resolution
==============================================================================
Extracts structured import/include relationships from stored Phase 3 Tree-sitter
`CodeUnit` rows (`unit_type == "import"`) and resolves internal module targets
strictly within the indexed repository file set.

Security & Isolation Guarantees:
- Never imports, loads, or executes analyzed repository source code.
- Never reads host filesystem paths; operates exclusively on stored PostgreSQL
  `RepositoryFile` and `CodeUnit` records for a single repository.
- Rejects drive prefixes, UNC paths, null bytes, leading slashes, and relative
  `..` traversals that attempt to climb above the repository root.
"""

from dataclasses import dataclass, field
import posixpath
import re
from typing import Dict, Iterable, List, Optional, Sequence, Set, Tuple

from app.code_analysis.language_detector import SUPPORTED_LANGUAGES
from app.code_analysis.parser import _get_parser, _node_text

SUPPORTED_GRAPH_LANGUAGES: Tuple[str, ...] = tuple(sorted(SUPPORTED_LANGUAGES))

EXTRACTION_LIMITATIONS: Tuple[str, ...] = (
    "Reflects import units extracted during Phase 3 Tree-sitter parsing (re-analyze repository if files changed).",
    "JavaScript/TypeScript CommonJS require(), dynamic import(), and bare re-exports without import declarations are not emitted as Phase 3 import CodeUnits.",
    "C++ 'using' namespace declarations are excluded from file/header edges; quoted #include \"...\" and angled #include <...> are included.",
)

_DRIVE_PREFIX_RE = re.compile(r"^[A-Za-z]:")
_GO_MODULE_RE = re.compile(r"^\s*module\s+([^\s]+)", re.MULTILINE)
_JS_IMPORT_FROM_RE = re.compile(r"""(?:from\s+|import\s+)(['"])([^'"]+)\1""")
_C_INCLUDE_RE = re.compile(r"""#\s*include\s*(?:"([^"]+)"|<([^>]+)>)""")
_JAVA_IMPORT_RE = re.compile(r"""^\s*import\s+(?:static\s+)?([A-Za-z0-9_$.*]+)\s*;?""")

_TS_JS_EXTENSIONS: Tuple[str, ...] = (
    ".ts",
    ".tsx",
    ".mts",
    ".cts",
    ".js",
    ".jsx",
    ".mjs",
    ".cjs",
)
_TS_JS_INDEX_FILES: Tuple[str, ...] = tuple(f"/index{ext}" for ext in _TS_JS_EXTENSIONS)
_PYTHON_EXTENSIONS: Tuple[str, ...] = (".py", ".pyw")


@dataclass(frozen=True)
class RepoFileSnapshot:
    """Minimal read-only metadata needed for graph construction and resolution."""

    path: str
    language: Optional[str]
    parse_status: str = "parsed"
    is_ignored: bool = False
    is_binary: bool = False
    size_bytes: int = 0
    content: Optional[str] = None


@dataclass(frozen=True)
class ImportUnitSnapshot:
    """Minimal read-only projection of a Phase 3 `CodeUnit` import record."""

    file_path: str
    language: str
    name: Optional[str]
    source_text: str
    start_line: int
    end_line: int


@dataclass(frozen=True)
class ExtractedImportDependency:
    """Normalized single import relationship originating in `source_file`."""

    source_file: str
    language: str
    specifier: str
    raw_statement: str
    line_number: int
    target_file: Optional[str]
    target_module: Optional[str]
    relationship_type: str  # imports_file | imports_module | unresolved_import
    resolved: bool
    is_relative: bool = False
    resolution_note: Optional[str] = None
    symbols: Tuple[str, ...] = field(default_factory=tuple)


def normalize_repo_relative_path(raw_path: str, *, allow_empty: bool = False) -> Optional[str]:
    """
    Normalize a repository-relative POSIX path cleanly, returning None if unsafe.

    Rejects null bytes, control chars, drive letters, leading slashes, UNC paths,
    and `.` or `..` segments that would undermine repository root confinement.
    """
    if raw_path is None:
        return None
    cleaned = raw_path.strip().replace("\\", "/")
    if not cleaned:
        return "" if allow_empty else None
    if "\x00" in cleaned or any(ord(ch) < 32 for ch in cleaned):
        return None
    if cleaned.startswith("/") or _DRIVE_PREFIX_RE.match(cleaned):
        return None
    parts = [p for p in cleaned.split("/") if p]
    if not parts:
        return "" if allow_empty else None
    if any(seg in (".", "..") for seg in parts):
        return None
    normalized = "/".join(parts)
    if normalized.startswith("/") or _DRIVE_PREFIX_RE.match(normalized):
        return None
    return normalized


def _safe_join_relative(base_dir: str, rel_specifier: str) -> Tuple[Optional[str], bool]:
    """
    Resolve `rel_specifier` relative to `base_dir` inside repository root.
    Returns `(normalized_path, escaped_root)` where `escaped_root=True` means
    the specifier climbed above the repository root or used an unsafe pattern.
    """
    raw = (rel_specifier or "").strip().replace("\\", "/")
    if not raw or "\x00" in raw or any(ord(ch) < 32 for ch in raw):
        return None, True
    if raw.startswith("/") or _DRIVE_PREFIX_RE.match(raw):
        return None, True

    stack: List[str] = [p for p in base_dir.split("/") if p] if base_dir else []
    for seg in raw.split("/"):
        if seg == "" or seg == ".":
            continue
        if seg == "..":
            if not stack:
                return None, True
            stack.pop()
        else:
            stack.append(seg)
    if not stack:
        return None, False
    return "/".join(stack), False


def _detect_python_root_prefixes(file_paths: Iterable[str]) -> Tuple[str, ...]:
    """
    Detect candidate Python source root prefixes present in the repository
    (always preferring repo root `""`, then common roots like `src`, `backend`,
    `app` containers without allowing arbitrary collisions).
    """
    prefixes: Set[str] = {""}
    for path in file_paths:
        if not path.endswith(_PYTHON_EXTENSIONS):
            continue
        parts = path.split("/")
        # If `dir/.../__init__.py` exists, its parent is a plausible source root
        if len(parts) >= 2 and parts[-1] == "__init__.py":
            parent_prefix = "/".join(parts[:-2])
            prefixes.add(parent_prefix)
        # Common layout containers (`src/...`, `backend/...`, `lib/...`)
        for idx, seg in enumerate(parts[:-1]):
            if seg in ("src", "backend", "lib", "python"):
                prefixes.add("/".join(parts[: idx + 1]))
    return tuple(sorted(prefixes, key=lambda p: (len(p), p)))


def _detect_go_module_prefix(files_by_path: Dict[str, RepoFileSnapshot]) -> Optional[str]:
    """Extract the `module` path from `go.mod` when present in stored files."""
    for candidate_path in sorted(files_by_path):
        if candidate_path == "go.mod" or candidate_path.endswith("/go.mod"):
            content = files_by_path[candidate_path].content or ""
            for line in content.splitlines():
                line_no_comment = line.split("//", 1)[0]
                match = _GO_MODULE_RE.match(line_no_comment)
                if match:
                    return match.group(1).strip().strip('"').rstrip("/")
    return None


def _detect_js_root_prefixes(file_paths: Iterable[str]) -> Tuple[str, ...]:
    """Detect common `@/` alias roots (`src`, `frontend/src`, repo root)."""
    prefixes: List[str] = ["src", "frontend/src", ""]
    seen: Set[str] = set(prefixes)
    for path in sorted(file_paths):
        parts = path.split("/")
        for idx, seg in enumerate(parts[:-1]):
            if seg == "src":
                pref = "/".join(parts[: idx + 1])
                if pref not in seen:
                    seen.add(pref)
                    prefixes.append(pref)
    return tuple(prefixes)


def _parse_python_import_text(
    source_text: str, fallback_name: Optional[str]
) -> List[Tuple[int, str, Tuple[str, ...]]]:
    """
    Safely parse a single Python import statement snippet via Tree-sitter.
    Returns list of `(level, module_name, imported_symbols)`.
    Never executes or imports any code.
    """
    text = (source_text or "").strip()
    if text:
        try:
            parser = _get_parser("python")
            source_bytes = text.encode("utf-8", errors="replace")
            tree = parser.parse(source_bytes)
            parsed: List[Tuple[int, str, Tuple[str, ...]]] = []

            for stmt in tree.root_node.named_children:
                if stmt.type == "import_statement":
                    for child in stmt.named_children:
                        if child.type == "dotted_name":
                            mod = _node_text(child, source_bytes).strip()
                            if mod:
                                parsed.append((0, mod, ()))
                        elif child.type == "aliased_import":
                            name_node = child.child_by_field_name("name")
                            mod = _node_text(name_node, source_bytes).strip() if name_node else ""
                            if mod:
                                parsed.append((0, mod, ()))
                elif stmt.type == "import_from_statement":
                    mod_node = stmt.child_by_field_name("module_name")
                    level = 0
                    module_name = ""
                    if mod_node is not None:
                        if mod_node.type == "relative_import":
                            for sub in mod_node.named_children:
                                if sub.type == "import_prefix":
                                    level = _node_text(sub, source_bytes).count(".")
                                elif sub.type == "dotted_name":
                                    module_name = _node_text(sub, source_bytes).strip()
                            if level == 0:
                                raw_mod = _node_text(mod_node, source_bytes).strip()
                                stripped = raw_mod.lstrip(".")
                                level = len(raw_mod) - len(stripped)
                                module_name = stripped
                        else:
                            module_name = _node_text(mod_node, source_bytes).strip()

                    symbols: List[str] = []
                    for child in stmt.named_children:
                        if mod_node is not None and child.id == mod_node.id:
                            continue
                        if child.type == "dotted_name":
                            symbols.append(_node_text(child, source_bytes).strip())
                        elif child.type == "aliased_import":
                            name_node = child.child_by_field_name("name")
                            if name_node is not None:
                                symbols.append(_node_text(name_node, source_bytes).strip())
                        elif child.type == "wildcard_import":
                            symbols.append("*")

                    parsed.append((level, module_name, tuple(symbols)))

            if parsed:
                return parsed
        except Exception:
            pass

    # Fallback using Phase 3 `CodeUnit.name` when statement text is partial/synthetic
    raw = (fallback_name or "").strip()
    if not raw:
        return []
    entries: List[Tuple[int, str, Tuple[str, ...]]] = []
    for part in raw.split(","):
        token = part.strip()
        if not token:
            continue
        if " as " in token:
            token = token.split(" as ", 1)[0].strip()
        if token.startswith("."):
            stripped = token.lstrip(".")
            entries.append((len(token) - len(stripped), stripped, ()))
        else:
            entries.append((0, token, ()))
    return entries


def _resolve_python_symbol_targets(
    base_dir_parts: List[str],
    module_parts: List[str],
    symbols: Tuple[str, ...],
    file_set: Set[str],
) -> List[Tuple[str, Tuple[str, ...]]]:
    """
    Resolve Python package/module + optional submodule symbols into deterministic
    `(target_file_path, matched_symbols)` pairs. Supports `from . import a, b`
    resolving each sibling submodule cleanly alongside package `__init__.py`.
    """
    sub_hits: Dict[str, List[str]] = {}
    remaining_symbols: List[str] = []

    for sym in symbols:
        if not sym or sym == "*" or "." in sym:
            remaining_symbols.append(sym)
            continue
        sub_parts = [*base_dir_parts, *module_parts, sym]
        sub_rel = "/".join(sub_parts)
        hit: Optional[str] = None
        for ext in _PYTHON_EXTENSIONS:
            cand = f"{sub_rel}{ext}"
            if cand in file_set:
                hit = cand
                break
        if hit is None:
            init_cand = f"{sub_rel}/__init__.py"
            if init_cand in file_set:
                hit = init_cand
        if hit:
            sub_hits.setdefault(hit, []).append(sym)
        else:
            remaining_symbols.append(sym)

    resolved: List[Tuple[str, Tuple[str, ...]]] = [
        (path, tuple(syms)) for path, syms in sorted(sub_hits.items())
    ]

    if remaining_symbols or not resolved:
        mod_hit: Optional[str] = None
        if module_parts:
            mod_rel = "/".join([*base_dir_parts, *module_parts])
            for ext in _PYTHON_EXTENSIONS:
                cand = f"{mod_rel}{ext}"
                if cand in file_set:
                    mod_hit = cand
                    break
            if mod_hit is None:
                init_cand = f"{mod_rel}/__init__.py"
                if init_cand in file_set:
                    mod_hit = init_cand
        elif base_dir_parts:
            init_cand = "/".join([*base_dir_parts, "__init__.py"])
            if init_cand in file_set:
                mod_hit = init_cand
        if mod_hit:
            resolved.append((mod_hit, tuple(remaining_symbols)))

    return resolved


def _extract_python_dependency(
    unit: ImportUnitSnapshot,
    source_dir: str,
    file_set: Set[str],
    python_roots: Tuple[str, ...],
) -> List[ExtractedImportDependency]:
    items = _parse_python_import_text(unit.source_text, unit.name)
    out: List[ExtractedImportDependency] = []
    source_parts = [p for p in source_dir.split("/") if p] if source_dir else []

    for level, mod_name, symbols in items:
        dot_prefix = "." * level
        specifier = f"{dot_prefix}{mod_name}" if (dot_prefix or mod_name) else (unit.name or unit.source_text)
        mod_parts = [p for p in mod_name.split(".") if p and p not in (".", "..")]

        if level > 0:
            up_steps = level - 1
            if up_steps > len(source_parts):
                out.append(
                    ExtractedImportDependency(
                        source_file=unit.file_path,
                        language="python",
                        specifier=specifier,
                        raw_statement=unit.source_text,
                        line_number=unit.start_line,
                        target_file=None,
                        target_module=specifier,
                        relationship_type="unresolved_import",
                        resolved=False,
                        is_relative=True,
                        resolution_note="relative_import_escapes_repository_root",
                        symbols=symbols,
                    )
                )
                continue

            anchor = source_parts[: len(source_parts) - up_steps]
            matches = _resolve_python_symbol_targets(anchor, mod_parts, symbols, file_set)
            if matches:
                for matched_file, matched_syms in matches:
                    out.append(
                        ExtractedImportDependency(
                            source_file=unit.file_path,
                            language="python",
                            specifier=specifier,
                            raw_statement=unit.source_text,
                            line_number=unit.start_line,
                            target_file=matched_file,
                            target_module=None,
                            relationship_type="imports_file",
                            resolved=True,
                            is_relative=True,
                            symbols=matched_syms,
                        )
                    )
            else:
                out.append(
                    ExtractedImportDependency(
                        source_file=unit.file_path,
                        language="python",
                        specifier=specifier,
                        raw_statement=unit.source_text,
                        line_number=unit.start_line,
                        target_file=None,
                        target_module=specifier,
                        relationship_type="unresolved_import",
                        resolved=False,
                        is_relative=True,
                        resolution_note="relative_module_not_found_in_repository",
                        symbols=symbols,
                    )
                )
            continue

        # Absolute Python import
        if not mod_parts:
            continue
        matches: List[Tuple[str, Tuple[str, ...]]] = []
        for root_prefix in python_roots:
            root_parts = [p for p in root_prefix.split("/") if p] if root_prefix else []
            matches = _resolve_python_symbol_targets(root_parts, mod_parts, symbols, file_set)
            if matches:
                break

        if matches:
            for matched_file, matched_syms in matches:
                out.append(
                    ExtractedImportDependency(
                        source_file=unit.file_path,
                        language="python",
                        specifier=specifier,
                        raw_statement=unit.source_text,
                        line_number=unit.start_line,
                        target_file=matched_file,
                        target_module=None,
                        relationship_type="imports_file",
                        resolved=True,
                        is_relative=False,
                        symbols=matched_syms,
                    )
                )
        else:
            out.append(
                ExtractedImportDependency(
                    source_file=unit.file_path,
                    language="python",
                    specifier=specifier,
                    raw_statement=unit.source_text,
                    line_number=unit.start_line,
                    target_file=None,
                    target_module=mod_name or specifier,
                    relationship_type="imports_module",
                    resolved=False,
                    is_relative=False,
                    resolution_note="external_or_stdlib_module",
                    symbols=symbols,
                )
            )

    return out


def _resolve_ts_js_candidate(candidate: str, file_set: Set[str]) -> Optional[str]:
    norm = normalize_repo_relative_path(candidate)
    if norm is None:
        return None
    if norm in file_set:
        return norm

    # Handle TS ESM `.js` / `.jsx` extension imports pointing to `.ts` / `.tsx` files
    stem, ext = posixpath.splitext(norm)
    if ext in (".js", ".jsx", ".mjs", ".cjs"):
        remaps = (".ts", ".tsx", ".mts", ".cts") if ext != ".jsx" else (".tsx", ".ts")
        for target_ext in remaps:
            remapped = f"{stem}{target_ext}"
            if remapped in file_set:
                return remapped

    if not ext:
        for try_ext in _TS_JS_EXTENSIONS:
            cand = f"{norm}{try_ext}"
            if cand in file_set:
                return cand
        for idx_suffix in _TS_JS_INDEX_FILES:
            cand = f"{norm}{idx_suffix}"
            if cand in file_set:
                return cand
    return None


def _extract_js_ts_dependency(
    unit: ImportUnitSnapshot,
    source_dir: str,
    file_set: Set[str],
    js_roots: Tuple[str, ...],
) -> List[ExtractedImportDependency]:
    spec = (unit.name or "").strip()
    if not spec or "import " in spec:
        match = _JS_IMPORT_FROM_RE.search(unit.source_text or "")
        spec = match.group(2).strip() if match else spec
    if not spec:
        return []

    is_rel = spec.startswith("./") or spec.startswith("../") or spec in (".", "..")
    is_alias = spec.startswith("@/")

    if is_rel:
        joined, escaped = _safe_join_relative(source_dir, spec)
        if escaped or joined is None:
            return [
                ExtractedImportDependency(
                    source_file=unit.file_path,
                    language=unit.language,
                    specifier=spec,
                    raw_statement=unit.source_text,
                    line_number=unit.start_line,
                    target_file=None,
                    target_module=spec,
                    relationship_type="unresolved_import",
                    resolved=False,
                    is_relative=True,
                    resolution_note="relative_import_escapes_repository_root",
                )
            ]
        resolved_file = _resolve_ts_js_candidate(joined, file_set)
        if resolved_file:
            return [
                ExtractedImportDependency(
                    source_file=unit.file_path,
                    language=unit.language,
                    specifier=spec,
                    raw_statement=unit.source_text,
                    line_number=unit.start_line,
                    target_file=resolved_file,
                    target_module=None,
                    relationship_type="imports_file",
                    resolved=True,
                    is_relative=True,
                )
            ]
        return [
            ExtractedImportDependency(
                source_file=unit.file_path,
                language=unit.language,
                specifier=spec,
                raw_statement=unit.source_text,
                line_number=unit.start_line,
                target_file=None,
                target_module=spec,
                relationship_type="unresolved_import",
                resolved=False,
                is_relative=True,
                resolution_note="relative_file_not_found_in_repository",
            )
        ]

    if is_alias:
        sub = spec[2:].lstrip("/")
        for root in js_roots:
            cand = f"{root}/{sub}" if root else sub
            resolved_file = _resolve_ts_js_candidate(cand, file_set)
            if resolved_file:
                return [
                    ExtractedImportDependency(
                        source_file=unit.file_path,
                        language=unit.language,
                        specifier=spec,
                        raw_statement=unit.source_text,
                        line_number=unit.start_line,
                        target_file=resolved_file,
                        target_module=None,
                        relationship_type="imports_file",
                        resolved=True,
                        is_relative=False,
                    )
                ]
        return [
            ExtractedImportDependency(
                source_file=unit.file_path,
                language=unit.language,
                specifier=spec,
                raw_statement=unit.source_text,
                line_number=unit.start_line,
                target_file=None,
                target_module=spec,
                relationship_type="unresolved_import",
                resolved=False,
                is_relative=False,
                resolution_note="alias_target_not_found_in_repository",
            )
        ]

    return [
        ExtractedImportDependency(
            source_file=unit.file_path,
            language=unit.language,
            specifier=spec,
            raw_statement=unit.source_text,
            line_number=unit.start_line,
            target_file=None,
            target_module=spec,
            relationship_type="imports_module",
            resolved=False,
            is_relative=False,
            resolution_note="external_or_package_module",
        )
    ]


def _extract_go_dependency(
    unit: ImportUnitSnapshot,
    sorted_go_files: Sequence[str],
    go_module_prefix: Optional[str],
) -> List[ExtractedImportDependency]:
    spec = (unit.name or "").strip().strip('"').strip("`")
    if not spec or "import" in spec:
        return []

    target_dir: Optional[str] = None
    if go_module_prefix and (spec == go_module_prefix or spec.startswith(f"{go_module_prefix}/")):
        sub = spec[len(go_module_prefix) :].lstrip("/")
        target_dir = sub
    elif "/" in spec:
        # Also allow matching explicit relative package suffixes if no external host segment
        parts = spec.split("/")
        if "." not in parts[0]:
            target_dir = None

    if target_dir is not None:
        prefix = f"{target_dir}/" if target_dir else ""
        candidates = [
            p
            for p in sorted_go_files
            if p.startswith(prefix)
            and "/" not in p[len(prefix) :]
            and not p.endswith("_test.go")
        ]
        if not candidates:
            candidates = [
                p
                for p in sorted_go_files
                if p.startswith(prefix) and "/" not in p[len(prefix) :]
            ]
        if candidates:
            return [
                ExtractedImportDependency(
                    source_file=unit.file_path,
                    language="go",
                    specifier=spec,
                    raw_statement=unit.source_text,
                    line_number=unit.start_line,
                    target_file=candidates[0],
                    target_module=None,
                    relationship_type="imports_file",
                    resolved=True,
                    is_relative=False,
                )
            ]
        return [
            ExtractedImportDependency(
                source_file=unit.file_path,
                language="go",
                specifier=spec,
                raw_statement=unit.source_text,
                line_number=unit.start_line,
                target_file=None,
                target_module=spec,
                relationship_type="unresolved_import",
                resolved=False,
                is_relative=False,
                resolution_note="internal_go_package_not_found",
            )
        ]

    return [
        ExtractedImportDependency(
            source_file=unit.file_path,
            language="go",
            specifier=spec,
            raw_statement=unit.source_text,
            line_number=unit.start_line,
            target_file=None,
            target_module=spec,
            relationship_type="imports_module",
            resolved=False,
            is_relative=False,
            resolution_note="external_or_stdlib_package",
        )
    ]


def _extract_java_dependency(
    unit: ImportUnitSnapshot,
    sorted_java_files: Sequence[str],
) -> List[ExtractedImportDependency]:
    spec = (unit.name or "").strip()
    if not spec or " " in spec:
        m = _JAVA_IMPORT_RE.match(unit.source_text or "")
        spec = m.group(1).strip() if m else spec
    spec = spec.rstrip(";").strip()
    if not spec:
        return []

    is_static = "static " in (unit.source_text or "")
    parts = [p for p in spec.split(".") if p]
    if is_static and len(parts) >= 2 and parts[-1] != "*":
        parts = parts[:-1]

    if parts and parts[-1] == "*":
        owner_or_pkg_parts = parts[:-1]
        if not owner_or_pkg_parts:
            matches: List[str] = []
        elif is_static:
            # Static wildcard (`import static pkg.Class.*;`): resolve owning `.java` class file(s)
            class_suffix = "/".join(owner_or_pkg_parts) + ".java"
            matches = [
                p
                for p in sorted_java_files
                if p == class_suffix or p.endswith(f"/{class_suffix}")
            ]
        else:
            # Package wildcard (`import pkg.*;`): resolve all direct `.java` classes in that package
            pkg_suffix = "/".join(owner_or_pkg_parts) + "/"
            matches = []
            for p in sorted_java_files:
                if p == unit.file_path:
                    continue
                prefixed = f"/{p}"
                marker = f"/{pkg_suffix}"
                idx = prefixed.find(marker)
                if idx != -1:
                    tail = prefixed[idx + len(marker) :]
                    if tail and "/" not in tail:
                        matches.append(p)
        if matches:
            return [
                ExtractedImportDependency(
                    source_file=unit.file_path,
                    language="java",
                    specifier=spec,
                    raw_statement=unit.source_text,
                    line_number=unit.start_line,
                    target_file=target_path,
                    target_module=None,
                    relationship_type="imports_file",
                    resolved=True,
                )
                for target_path in dict.fromkeys(matches)
            ]
    elif parts:
        class_suffix = "/".join(parts) + ".java"
        matches = [p for p in sorted_java_files if p == class_suffix or p.endswith(f"/{class_suffix}")]
        if matches:
            return [
                ExtractedImportDependency(
                    source_file=unit.file_path,
                    language="java",
                    specifier=spec,
                    raw_statement=unit.source_text,
                    line_number=unit.start_line,
                    target_file=target_path,
                    target_module=None,
                    relationship_type="imports_file",
                    resolved=True,
                )
                for target_path in dict.fromkeys(matches)
            ]

    return [
        ExtractedImportDependency(
            source_file=unit.file_path,
            language="java",
            specifier=spec,
            raw_statement=unit.source_text,
            line_number=unit.start_line,
            target_file=None,
            target_module=spec,
            relationship_type="imports_module",
            resolved=False,
            resolution_note="external_or_jdk_type",
        )
    ]


def _extract_c_cpp_dependency(
    unit: ImportUnitSnapshot,
    source_dir: str,
    file_set: Set[str],
) -> List[ExtractedImportDependency]:
    raw_stmt = (unit.source_text or "").strip()
    if unit.language == "cpp" and raw_stmt.startswith("using "):
        return []

    match = _C_INCLUDE_RE.search(raw_stmt)
    if match:
        quoted = match.group(1)
        angled = match.group(2)
    else:
        raw_name = (unit.name or "").strip()
        if raw_name.startswith("<") and raw_name.endswith(">"):
            quoted, angled = None, raw_name[1:-1]
        elif raw_name.startswith('"') and raw_name.endswith('"'):
            quoted, angled = raw_name[1:-1], None
        else:
            quoted, angled = None, raw_name or None

    if quoted is not None:
        joined, escaped = _safe_join_relative(source_dir, quoted)
        if escaped:
            return [
                ExtractedImportDependency(
                    source_file=unit.file_path,
                    language=unit.language,
                    specifier=quoted,
                    raw_statement=unit.source_text,
                    line_number=unit.start_line,
                    target_file=None,
                    target_module=quoted,
                    relationship_type="unresolved_import",
                    resolved=False,
                    is_relative=True,
                    resolution_note="relative_include_escapes_repository_root",
                )
            ]

        candidates: List[str] = []
        if joined:
            candidates.append(joined)
        norm_direct = normalize_repo_relative_path(quoted)
        if norm_direct:
            candidates.append(norm_direct)
            candidates.append(f"include/{norm_direct}")
            candidates.append(f"src/{norm_direct}")

        for cand in candidates:
            if cand in file_set:
                return [
                    ExtractedImportDependency(
                        source_file=unit.file_path,
                        language=unit.language,
                        specifier=quoted,
                        raw_statement=unit.source_text,
                        line_number=unit.start_line,
                        target_file=cand,
                        target_module=None,
                        relationship_type="imports_file",
                        resolved=True,
                        is_relative=True,
                    )
                ]

        return [
            ExtractedImportDependency(
                source_file=unit.file_path,
                language=unit.language,
                specifier=quoted,
                raw_statement=unit.source_text,
                line_number=unit.start_line,
                target_file=None,
                target_module=quoted,
                relationship_type="unresolved_import",
                resolved=False,
                is_relative=True,
                resolution_note="local_header_not_found_in_repository",
            )
        ]

    if angled:
        return [
            ExtractedImportDependency(
                source_file=unit.file_path,
                language=unit.language,
                specifier=f"<{angled}>",
                raw_statement=unit.source_text,
                line_number=unit.start_line,
                target_file=None,
                target_module=f"<{angled}>",
                relationship_type="imports_module",
                resolved=False,
                is_relative=False,
                resolution_note="system_or_external_header",
            )
        ]
    return []


def extract_repository_dependencies(
    files: Sequence[RepoFileSnapshot],
    import_units: Sequence[ImportUnitSnapshot],
) -> List[ExtractedImportDependency]:
    """
    Resolve all stored `unit_type == "import"` records against indexed files in the
    same repository, returning normalized dependencies sorted deterministically.
    """
    files_by_path: Dict[str, RepoFileSnapshot] = {}
    for rf in files:
        norm = normalize_repo_relative_path(rf.path)
        if norm is None or rf.is_ignored or rf.is_binary:
            continue
        files_by_path[norm] = RepoFileSnapshot(
            path=norm,
            language=rf.language,
            parse_status=rf.parse_status,
            is_ignored=rf.is_ignored,
            is_binary=rf.is_binary,
            size_bytes=rf.size_bytes,
            content=rf.content,
        )

    file_set = set(files_by_path.keys())
    python_roots = _detect_python_root_prefixes(file_set)
    js_roots = _detect_js_root_prefixes(file_set)
    sorted_go_files = tuple(sorted(p for p in file_set if p.endswith(".go")))
    sorted_java_files = tuple(sorted(p for p in file_set if p.endswith(".java")))
    go_module_prefix = _detect_go_module_prefix(files_by_path)

    dependencies: List[ExtractedImportDependency] = []
    for unit in import_units:
        norm_source = normalize_repo_relative_path(unit.file_path)
        if norm_source is None or norm_source not in file_set:
            continue
        source_dir = posixpath.dirname(norm_source)
        normalized_unit = ImportUnitSnapshot(
            file_path=norm_source,
            language=unit.language,
            name=unit.name,
            source_text=unit.source_text,
            start_line=unit.start_line,
            end_line=unit.end_line,
        )

        lang = (unit.language or "").lower()
        if lang == "python":
            dependencies.extend(
                _extract_python_dependency(normalized_unit, source_dir, file_set, python_roots)
            )
        elif lang in ("javascript", "typescript"):
            dependencies.extend(
                _extract_js_ts_dependency(normalized_unit, source_dir, file_set, js_roots)
            )
        elif lang == "go":
            dependencies.extend(
                _extract_go_dependency(normalized_unit, sorted_go_files, go_module_prefix)
            )
        elif lang == "java":
            dependencies.extend(_extract_java_dependency(normalized_unit, sorted_java_files))
        elif lang in ("c", "cpp"):
            dependencies.extend(_extract_c_cpp_dependency(normalized_unit, source_dir, file_set))

    dependencies.sort(
        key=lambda d: (
            d.source_file,
            d.line_number,
            d.relationship_type,
            d.target_file or "",
            d.target_module or "",
            d.specifier,
        )
    )
    return dependencies
