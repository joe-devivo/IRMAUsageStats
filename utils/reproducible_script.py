"""
reproducible_script.py
======================
Export a single, self-contained Python script that reproduces a project's
analysis-ready data files, for publishing alongside the data package.

export() reads the filled-in Data Packager .qmd and writes
data/{prefix}/5_datapackagefiles/{prefix}_data_processing.py containing:

  * retrieve_data(): the code from the section 3 (data retrieval) chunks
  * one process_<file>() function per section 4.x chunk, with that chunk's
    own code (steps 0, 2 and 5) and the standard pipeline steps written out in
    order, including only the steps switched on in that chunk
  * a copy of every function and class from datacleansing, qckit and utils
    that those steps use, and nothing else, so the script runs without this
    repository
  * the data quality rules from the project's QCRuleset.xlsx, embedded as Python lists

Data profiling, the summary data quality reports, the processing log, the
results store and project metadata updates are left out; they don't change
the analysis-ready files. The data quality and boundary checks stay in,
because their flag fields are part of those files.

With verify=True (the default), the script is run in a temporary directory
on a copy of the source files, and its output must match the files in
3_analysisready byte for byte.

The pipeline steps written out here mirror read_and_standardize(),
process_dataset() and write_dataset() in dataset_pipeline.py; keep them in step.
"""

import ast
import filecmp
import io
import re
import shutil
import subprocess
import sys
import tempfile
import textwrap
import tokenize
from datetime import date, datetime, time
from importlib import metadata
from pathlib import Path

import numpy as np
import pandas as pd

from . import dataset_pipeline
from .general_utilities import DEFAULT_SECTION_TEMPLATE, SECTIONS_BEGIN, SECTIONS_END

REPO_ROOT = Path(__file__).resolve().parent.parent
PACKAGES = ("datacleansing", "qckit", "utils")

# Library code is referenced through placeholders (valid identifiers, so the
# text still tokenizes) until the final names are known.
_SEP_MOD, _SEP = "ǀ", "ǂ"
_PLACEHOLDER = re.compile(f"{_SEP}([^{_SEP}]+){_SEP}([^{_SEP}]+){_SEP}")

_CONFIG_NAMES = {"filename", "standardize_steps", "cleansing_steps", "qc_tests", "merge_steps", "additional_steps",
                 "post_processing_steps"}

# Environment variables read by the database connection helpers.
_ENGINE_CONFIG = {"get_engine": "get_db_config", "get_engine_UTF_fix": "get_db_config_UTF_fix"}

_RULESET_SHEETS = ("ConstantComparisons", "FieldComparisons")


def _lib(module, name):
    """Placeholder for library object *name* in *module* (e.g. 'qckit.dq_evaluator')."""
    return f"{_SEP}{module.replace('.', _SEP_MOD)}{_SEP}{name}{_SEP}"


def _placeholders(text):
    return {(m.replace(_SEP_MOD, "."), n) for m, n in _PLACEHOLDER.findall(text)}


def _heading(title):
    return f"# ── {title} " + "─" * max(4, 78 - len(title))


def _comment(text, indent=""):
    return textwrap.fill(str(text), width=88, initial_indent=f"{indent}# ", subsequent_indent=f"{indent}# ")


# ─────────────────────────────────────────────────────────────────────────────
# Source text helpers
# ─────────────────────────────────────────────────────────────────────────────

class _Text:
    """Source text with ast (line, byte column) -> character offset conversion."""

    def __init__(self, text):
        self.text = text
        self.lines = text.splitlines(keepends=True)
        self.starts = [0]
        for line in self.lines:
            self.starts.append(self.starts[-1] + len(line))

    def offset(self, line, col):
        prefix = self.lines[line - 1].encode("utf-8")[:col].decode("utf-8")
        return self.starts[line - 1] + len(prefix)

    def span(self, node):
        return self.offset(node.lineno, node.col_offset), self.offset(node.end_lineno, node.end_col_offset)


def _apply_edits(text, edits):
    """Apply (start, end, replacement) character edits, which must not overlap."""
    for start, end, replacement in sorted(edits, reverse=True):
        text = text[:start] + replacement + text[end:]
    return text


def _is_bookkeeping_call(node):
    """processing_log.*() and update_project_metadata() calls: report/metadata only."""
    if not isinstance(node, ast.Call):
        return False
    func = node.func
    if isinstance(func, ast.Name):
        return func.id == "update_project_metadata"
    if isinstance(func, ast.Attribute):
        if func.attr == "update_project_metadata":
            return True
        owner = func.value
        return (isinstance(owner, ast.Name) and owner.id == "processing_log") or \
               (isinstance(owner, ast.Attribute) and owner.attr == "processing_log")
    return False


def _is_bookkeeping(stmt):
    if isinstance(stmt, (ast.Expr, ast.Assign, ast.AnnAssign)):
        return _is_bookkeeping_call(stmt.value)
    return False


def _strip_bookkeeping(text):
    """Remove bookkeeping statements; a block left empty gets a 'pass'."""
    tree = ast.parse(text)
    lines = text.splitlines(keepends=True)
    removals = []  # (first line, last line, replacement)
    for node in ast.walk(tree):
        for field in ("body", "orelse", "finalbody"):
            block = getattr(node, field, None)
            if not isinstance(block, list):
                continue
            stmts = [s for s in block if isinstance(s, ast.stmt)]
            doomed = [s for s in stmts if _is_bookkeeping(s)]
            for i, stmt in enumerate(doomed):
                keep_block = len(doomed) == len(stmts) and i == 0 and not isinstance(node, ast.Module)
                replacement = " " * stmt.col_offset + "pass\n" if keep_block else ""
                removals.append((stmt.lineno, stmt.end_lineno, replacement))
    for first, last, replacement in sorted(removals, reverse=True):
        lines[first - 1:last] = [replacement] if replacement else []
    return "".join(lines)


def _indent(text, prefix="    "):
    """Indent code, leaving the inside of multi-line strings untouched."""
    inside = _string_lines(text)
    out = []
    for number, line in enumerate(text.splitlines(), start=1):
        out.append(line if number in inside or not line.strip() else prefix + line)
    return "\n".join(out)


def _tidy(lines):
    """Join lines, dropping leading/trailing blank lines and runs of blank lines."""
    text = re.sub(r"\n{3,}", "\n\n", "\n".join(line.rstrip() for line in lines))
    return text.strip("\n")


def _dotted(node):
    """['a', 'b', 'c'] for the expression a.b.c, else None."""
    parts = []
    while isinstance(node, ast.Attribute):
        parts.append(node.attr)
        node = node.value
    if isinstance(node, ast.Name):
        return [node.id] + parts[::-1]
    return None


# ─────────────────────────────────────────────────────────────────────────────
# Name resolution
# ─────────────────────────────────────────────────────────────────────────────

def _import_bindings(node, package=None):
    """
    Map each name an import statement binds to what it refers to:
      ("pkg", "qckit")                       one of this repo's packages
      ("mod", "qckit.dq_evaluator")          one of their modules
      ("def", "qckit.dq_evaluator", "X")     an object defined in one
      ("ext", record)                        anything else (record renders the import)
    """
    bindings = {}
    if isinstance(node, ast.Import):
        for alias in node.names:
            root = alias.name.split(".")[0]
            if root in PACKAGES:
                if alias.asname is None:
                    bindings[root] = ("pkg", root)
                else:
                    bindings[alias.asname] = ("mod", alias.name) if "." in alias.name else ("pkg", root)
            else:
                bindings[alias.asname or root] = ("ext", ("import", alias.name, alias.asname))
    elif isinstance(node, ast.ImportFrom):
        if node.level:
            base = package.split(".")[: max(1, len(package.split(".")) - node.level + 1)]
            module = ".".join(base + ([node.module] if node.module else []))
        else:
            module = node.module
        if module == "__future__":
            return bindings
        if module.split(".")[0] in PACKAGES:
            for alias in node.names:
                bound = alias.asname or alias.name
                if module in PACKAGES and (REPO_ROOT / module / f"{alias.name}.py").exists():
                    bindings[bound] = ("mod", f"{module}.{alias.name}")
                else:
                    bindings[bound] = ("def", module, alias.name)
        else:
            for alias in node.names:
                bindings[alias.asname or alias.name] = ("ext", ("from", module, alias.name, alias.asname))
    return bindings


class _RefFinder(ast.NodeVisitor):
    """
    Find references to library objects (bare names defined in the module
    itself or imported from the packages, and package.module.name chains)
    and to external imports. Annotations are skipped: the script uses
    `from __future__ import annotations`, so they are never evaluated.
    """

    def __init__(self, text, bindings, module=None, local_names=()):
        self.text = _Text(text)
        self.bindings = bindings
        self.module = module
        self.local_names = set(local_names)
        self.edits = []      # (start, end, (module, name))
        self.external = set()

    def _ref(self, node, target):
        self.edits.append((*self.text.span(node), target))

    def visit_FunctionDef(self, node):
        for item in node.decorator_list:
            self.visit(item)
        self.visit(node.args)
        for stmt in node.body:
            self.visit(stmt)

    visit_AsyncFunctionDef = visit_FunctionDef

    def visit_arg(self, node):
        pass

    def visit_AnnAssign(self, node):
        self.visit(node.target)
        if node.value is not None:
            self.visit(node.value)

    def visit_Attribute(self, node):
        parts = _dotted(node)
        kind = self.bindings.get(parts[0]) if parts and parts[0] not in self.local_names else None
        if kind is None or kind[0] not in ("pkg", "mod"):
            self.generic_visit(node)
            return
        needed = 3 if kind[0] == "pkg" else 2
        if len(parts) < needed:
            raise ValueError(f"Can't export a reference to the module '{'.'.join(parts)}' itself; "
                             f"refer to the function or class in it instead.")
        target = (f"{kind[1]}.{parts[1]}", parts[2]) if kind[0] == "pkg" else (kind[1], parts[1])
        while len(_dotted(node)) > needed:
            node = node.value
        self._ref(node, target)

    def visit_Name(self, node):
        if not isinstance(node.ctx, ast.Load):
            return
        if node.id in self.local_names:
            self._ref(node, (self.module, node.id))
            return
        kind = self.bindings.get(node.id)
        if kind is None:
            return
        if kind[0] == "def":
            self._ref(node, (kind[1], kind[2]))
        elif kind[0] == "ext":
            self.external.add(kind[1])
        else:
            raise ValueError(f"Can't export a direct use of the module '{node.id}'; "
                             f"refer to the function or class in it instead.")


def _resolve_refs(text, bindings, module=None, local_names=()):
    """Replace library references with placeholders; return (text, external import records)."""
    tree = ast.parse(text)
    finder = _RefFinder(text, bindings, module, local_names)
    finder.visit(tree)
    edits = [(start, end, _lib(*target)) for start, end, target in finder.edits]
    shifts = _realign(finder, tree)
    lines = _apply_edits(text, edits).splitlines(keepends=True)
    for number, shift in shifts.items():
        lines[number - 1] = lines[number - 1][shift:]
    return "".join(lines), finder.external


def _realign(finder, tree):
    """
    Lines to dedent so continuation lines stay aligned once a long reference
    (qckit.manual_corrections.update_cell_value) becomes a bare name.
    """
    statements = [n for n in ast.walk(tree) if isinstance(n, ast.stmt)]
    strings = _string_lines(finder.text.text)
    shifts = {}
    for start, end, target in finder.edits:
        shrink = (end - start) - len(target[1])
        line = next(n for n in range(len(finder.text.starts) - 1, 0, -1) if finder.text.starts[n - 1] <= start)
        column = start - finder.text.starts[line - 1]
        enclosing = [s for s in statements if s.lineno <= line <= s.end_lineno]
        if shrink <= 0 or not enclosing:
            continue
        stmt = min(enclosing, key=lambda s: s.end_lineno - s.lineno)
        for number in range(line + 1, stmt.end_lineno + 1):
            body = finder.text.lines[number - 1]
            indent = len(body) - len(body.lstrip(" "))
            if number not in strings and body.strip() and indent - shifts.get(number, 0) > column:
                shifts[number] = shifts.get(number, 0) + min(shrink, indent - shifts.get(number, 0) - column)
    return shifts


def _string_lines(text):
    """Line numbers that are continuation lines of multi-line strings."""
    inside = set()
    fstring_start = getattr(tokenize, "FSTRING_START", None)
    fstring_end = getattr(tokenize, "FSTRING_END", None)
    open_fstrings = []
    for tok in tokenize.generate_tokens(io.StringIO(text).readline):
        if tok.type == tokenize.STRING and tok.end[0] > tok.start[0]:
            inside.update(range(tok.start[0] + 1, tok.end[0] + 1))
        elif fstring_start is not None and tok.type == fstring_start:
            open_fstrings.append(tok.start[0])
        elif fstring_end is not None and tok.type == fstring_end:
            start_line = open_fstrings.pop()
            inside.update(range(start_line + 1, tok.end[0] + 1))
    return inside


class _Module:
    """One of the repository's library modules, parsed for its top-level definitions."""

    _cache = {}

    @classmethod
    def get(cls, name):
        if name not in cls._cache:
            cls._cache[name] = cls(name)
        return cls._cache[name]

    def __init__(self, name):
        package, _, stem = name.partition(".")
        self.name = name
        self.path = REPO_ROOT / package / f"{stem}.py"
        if not self.path.exists():
            raise ValueError(f"Library module {name} not found at {self.path}")
        self.text = self.path.read_text(encoding="utf-8").replace("\r\n", "\n")
        self.lines = self.text.splitlines()
        self.defs = {}       # name -> top-level node
        self.bindings = {}
        for node in ast.parse(self.text).body:
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                self.defs[node.name] = node
            elif isinstance(node, ast.Assign):
                for target in node.targets:
                    for leaf in ast.walk(target):
                        if isinstance(leaf, ast.Name):
                            self.defs[leaf.id] = node
            elif isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name) and node.value is not None:
                self.defs[node.target.id] = node
            elif isinstance(node, (ast.Import, ast.ImportFrom)):
                self.bindings.update(_import_bindings(node, name))
            elif isinstance(node, ast.Try):
                # e.g. the `try: from qckit import processing_log` blocks
                for stmt in node.body:
                    if isinstance(stmt, (ast.Import, ast.ImportFrom)):
                        self.bindings.update(_import_bindings(stmt, name))

    def definition(self, name):
        """(node, source text) for top-level *name*, with the comment block directly above it."""
        node = self.defs.get(name)
        if node is None:
            raise ValueError(f"'{name}' is not defined at the top level of {self.path.name}")
        first = min([node.lineno] + [d.lineno for d in getattr(node, "decorator_list", [])])
        while first > 1 and self.lines[first - 2].lstrip().startswith("#"):
            first -= 1
        return node, "\n".join(self.lines[first - 1:node.end_lineno]) + "\n"


class _Definition:
    """A library definition copied into the script."""

    def __init__(self, module, node, text):
        self.module = module
        self.lineno = node.lineno
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            self.names = [node.name]
        else:
            targets = node.targets if isinstance(node, ast.Assign) else [node.target]
            self.names = [leaf.id for target in targets for leaf in ast.walk(target) if isinstance(leaf, ast.Name)]
        text = _strip_bookkeeping(text)
        text, self.external = _resolve_refs(text, module.bindings, module.name, module.defs)
        self.text = self._mark_own_names(text)
        self.deps = _placeholders(self.text) - {(module.name, n) for n in self.names}

    def _mark_own_names(self, text):
        """Placeholder the names this definition binds, so they can be renamed."""
        node = ast.parse(text).body[0]
        source = _Text(text)
        edits = []
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            line = node.lineno
            match = re.match(rf"(\s*(?:async\s+)?(?:def|class)\s+){re.escape(node.name)}\b", source.lines[line - 1])
            start = source.starts[line - 1] + match.end(1)
            edits.append((start, start + len(node.name), _lib(self.module.name, node.name)))
        else:
            for target in node.targets if isinstance(node, ast.Assign) else [node.target]:
                for leaf in ast.walk(target):
                    if isinstance(leaf, ast.Name):
                        edits.append((*source.span(leaf), _lib(self.module.name, leaf.id)))
        return _apply_edits(text, edits)


# ─────────────────────────────────────────────────────────────────────────────
# Reading the .qmd
# ─────────────────────────────────────────────────────────────────────────────

_CHUNK = re.compile(r"^```\{python\}[^\n]*\n(.*?)^```[ \t]*$", re.M | re.S)


def _read_chunks(qmd_path):
    """Return [(section number, heading, label, code, in processing region)] for the python chunks."""
    content = Path(qmd_path).read_text(encoding="utf-8").replace("\r\n", "\n")
    begin, end = content.find(SECTIONS_BEGIN), content.find(SECTIONS_END)
    if begin == -1 or end == -1 or end < begin:
        raise ValueError(f"{qmd_path} needs '{SECTIONS_BEGIN}' followed by '{SECTIONS_END}'")
    spans = [m.span() for m in _CHUNK.finditer(content)]

    def outside_chunks(match):
        return not any(start <= match.start() < end for start, end in spans)

    sections = [(m.start(), m.group(1)) for m in re.finditer(r"^# (\d+)\.", content, re.M) if outside_chunks(m)]
    headings = [(m.start(), m.group(1).strip()) for m in re.finditer(r"^##+ (.+)$", content, re.M)
                if outside_chunks(m)]
    chunks = []
    for match in _CHUNK.finditer(content):
        pos = match.start()
        section = next((num for start, num in reversed(sections) if start < pos), None)
        heading = next((text for start, text in reversed(headings) if start < pos), "")
        body = match.group(1)
        label = (re.search(r"^#\|\s*label:\s*(\S+)", body, re.M) or [None, ""])[1]
        code = "\n".join(line for line in body.splitlines() if not line.lstrip().startswith("#|"))
        chunks.append((section, heading, label, code.strip("\n") + "\n", begin < pos < end))
    return chunks


def _template_comments():
    """Comment lines from the processing section template, left out of the script."""
    lines = Path(DEFAULT_SECTION_TEMPLATE).read_text(encoding="utf-8").splitlines()
    return {line.strip() for line in lines if line.strip().startswith("#") and not line.strip().startswith("#|")}


def _call_name(stmt):
    value = getattr(stmt, "value", None)
    if isinstance(stmt, (ast.Assign, ast.Expr)) and isinstance(value, ast.Call):
        func = value.func
        return func.attr if isinstance(func, ast.Attribute) else getattr(func, "id", None)
    return None


def _assigns(stmts, name):
    return any(isinstance(n, ast.Name) and n.id == name and isinstance(n.ctx, ast.Store)
               for stmt in stmts for n in ast.walk(stmt))


class _Dataset:
    """One section 4.x processing chunk, split into its settings and its own code."""

    def __init__(self, heading, label, code, template_comments):
        self.heading = heading
        self.label = label
        lines = code.splitlines()
        stmts = ast.parse(code).body

        config, read_at, process_at, write_at = {}, None, None, None
        for i, stmt in enumerate(stmts):
            if (isinstance(stmt, ast.Assign) and len(stmt.targets) == 1 and isinstance(stmt.targets[0], ast.Name)
                    and stmt.targets[0].id in _CONFIG_NAMES):
                name = stmt.targets[0].id
                try:
                    config[name] = ast.literal_eval(stmt.value)
                except ValueError:
                    raise ValueError(f"Chunk '{label}': '{name}' must be written out as a literal value "
                                     f"(a string, list, dict, True/False) to be exported.") from None
                config.setdefault("_lines", set()).update(range(stmt.lineno, stmt.end_lineno + 1))
            elif _call_name(stmt) == "read_and_standardize" and read_at is None:
                read_at = i
            elif _call_name(stmt) == "process_dataset" and process_at is None:
                process_at = i
            elif _call_name(stmt) == "write_dataset" and write_at is None:
                write_at = i
        if read_at is None or process_at is None or process_at < read_at:
            raise ValueError(f"Chunk '{label}' must call read_and_standardize() and then process_dataset().")
        if write_at is None or write_at < process_at:
            raise ValueError(f"Chunk '{label}' must call write_dataset() after process_dataset() "
                             f"(see templates/data_processing_section.qmd).")
        if "filename" not in config:
            raise ValueError(f"Chunk '{label}' must set filename = '...'.")
        config_lines = config.pop("_lines")

        self.filename = config["filename"]
        self.stem = Path(self.filename).stem
        self.merge_steps = self._descriptions(config.get("merge_steps"))
        self.additional_steps = self._descriptions(config.get("additional_steps"))
        self.post_processing_steps = self._descriptions(config.get("post_processing_steps"))
        self.standardize = self._read_options(stmts[read_at].value, config, label)
        self.cleansing, self.qc = self._process_options(stmts[process_at].value, config, label)
        self._write_options(stmts[write_at].value, config, label)
        if stmts[write_at + 1:]:
            print(f"Note: code after write_dataset() in chunk '{label}' doesn't change the output "
                  f"and was left out of the script.")

        # Step 0: everything before the read (bar the settings and the `df = None` placeholder).
        def is_placeholder(stmt):
            return (isinstance(stmt, ast.Assign) and len(stmt.targets) == 1 and isinstance(stmt.targets[0], ast.Name)
                    and stmt.targets[0].id == "df" and isinstance(stmt.value, ast.Constant) and stmt.value.value is None)

        skip = set(config_lines)
        for stmt in stmts[:read_at]:
            if is_placeholder(stmt):
                skip.update(range(stmt.lineno, stmt.end_lineno + 1))
        step0_stmts = [s for s in stmts[:read_at] if not is_placeholder(s) and s.lineno not in config_lines]
        step2_stmts = [s for s in stmts[read_at + 1:process_at] if s.lineno not in config_lines]
        step5_stmts = [s for s in stmts[process_at + 1:write_at] if s.lineno not in config_lines]
        self.uses_step0_df = _assigns(step0_stmts, "df") and self.standardize["df_from_step0"]

        def region(first, last):
            keep = [lines[n - 1] for n in range(first, last + 1)
                    if n not in skip and lines[n - 1].strip() not in template_comments]
            return _tidy(keep)

        self.step0 = region(1, stmts[read_at].lineno - 1) if step0_stmts else ""
        self.step2 = region(stmts[read_at].end_lineno + 1, stmts[process_at].lineno - 1) if step2_stmts else ""
        self.step5 = region(stmts[process_at].end_lineno + 1, stmts[write_at].lineno - 1) if step5_stmts else ""

    @staticmethod
    def _descriptions(value):
        if isinstance(value, str):
            value = [value]
        return [str(v).strip() for v in value or [] if str(v).strip()]

    @staticmethod
    def _value(node, config, label):
        if isinstance(node, ast.Name):
            if node.id in config:
                return config[node.id]
            if node.id in ("df", "project", "results_store", "source_data_directory"):
                return node.id
            raise ValueError(f"Chunk '{label}': can't tell what '{node.id}' is; set it in the chunk as a literal.")
        try:
            return ast.literal_eval(node)
        except ValueError:
            raise ValueError(f"Chunk '{label}': arguments must be literal values or the chunk's settings.") from None

    def _read_options(self, call, config, label):
        options = {"drop_duplicates": True, "camel_case": True, "df_from_step0": False}
        for kw in call.keywords:
            if kw.arg is None:
                values = self._value(kw.value, config, label)
                unknown = set(values) - {"drop_duplicates", "camel_case"}
                if unknown:
                    raise ValueError(f"Chunk '{label}': unknown standardize step(s) {sorted(unknown)}")
                options.update(values)
            elif kw.arg in ("drop_duplicates", "camel_case"):
                options[kw.arg] = self._value(kw.value, config, label)
            elif kw.arg == "df":
                options["df_from_step0"] = isinstance(kw.value, ast.Name)
        for name in ("drop_duplicates", "camel_case"):
            if not isinstance(options[name], bool):
                raise TypeError(f"Chunk '{label}': '{name}' must be True or False (got {options[name]!r})")
        return options

    def _process_options(self, call, config, label):
        params = ["df", "filename", "cleansing_steps", "qc_tests", "project", "results_store", "additional_steps",
                  "drop_duplicates"]
        bound = dict(zip(params, call.args))
        bound.update({kw.arg: kw.value for kw in call.keywords if kw.arg})
        cleansing = self._value(bound["cleansing_steps"], config, label)
        qc = self._value(bound["qc_tests"], config, label)
        if "additional_steps" in bound:
            self.additional_steps = self._descriptions(self._value(bound["additional_steps"], config, label))
        self.post_cleansing_drop_duplicates = (self._value(bound["drop_duplicates"], config, label)
                                               if "drop_duplicates" in bound else True)
        if not isinstance(self.post_cleansing_drop_duplicates, bool):
            raise TypeError(f"Chunk '{label}': process_dataset's 'drop_duplicates' must be True or False")
        dataset_pipeline._check_keys(cleansing, set(dataset_pipeline.CLEANSING_DEFAULTS) | dataset_pipeline.LIST_CLEANSING_STEPS,
                                     "cleansing step(s)")
        dataset_pipeline._check_keys(qc, set(dataset_pipeline.QC_DEFAULTS) | dataset_pipeline.LIST_QC_TESTS, "QC test(s)")
        return cleansing, qc

    def _write_options(self, call, config, label):
        params = ["df", "filename", "project", "results_store", "post_processing_steps"]
        bound = dict(zip(params, call.args))
        bound.update({kw.arg: kw.value for kw in call.keywords if kw.arg})
        if "post_processing_steps" in bound:
            self.post_processing_steps = self._descriptions(
                self._value(bound["post_processing_steps"], config, label))


# ─────────────────────────────────────────────────────────────────────────────
# Writing the pipeline steps out
# ─────────────────────────────────────────────────────────────────────────────

def _kwargs(options):
    return ", ".join(f"{k}={v!r}" for k, v in options.items())


def _function_name(stem, taken):
    name = "process_" + (re.sub(r"\W+", "_", stem).strip("_") or "data")
    base, n = name, 2
    while name in taken:
        name, n = f"{base}_{n}", n + 1
    taken.add(name)
    return name


def _steps(ds, rulesets, external):
    """The code for one dataset's pipeline, as (comment, code) pairs and raw text blocks."""
    from datacleansing import data_cleanser, datatype_fixer, geography, taxonomic_cleanser, text_cleaner
    from qckit import geography_checker, taxonomic_handling

    resolve = dataset_pipeline._resolve
    out = []

    def step(comment, code):
        out.append(_comment(comment) + "\n" + code)

    if ds.merge_steps or ds.step0:
        lines = [_heading("0. Merge the source data with other data assets")] + [_comment(f"- {text}") for text in ds.merge_steps]
        out.append("\n".join(lines) + ("\n" + ds.step0 if ds.step0 else ""))

    out.append(_heading("1. Read and standardize"))
    if not ds.uses_step0_df:
        ext = Path(ds.filename).suffix.lower()
        if ext == ".parquet":
            read = 'df = pd.read_parquet(f"{source_data_directory}/{filename}")'
        elif ext == ".csv":
            read = ('# Every value is read as text so the data type step infers the types\n'
                    'df = pd.read_csv(f"{source_data_directory}/{filename}", dtype=str)')
        else:
            raise ValueError(f"Unsupported file type '{ext}' for {ds.filename}; expected .parquet or .csv")
        step(dataset_pipeline.READ_DESCRIPTION, read)
    if ds.standardize["drop_duplicates"]:
        step(dataset_pipeline.DROP_DUPLICATES_DESCRIPTION, "df = df.drop_duplicates().reset_index(drop=True)")
    if ds.standardize["camel_case"]:
        step(dataset_pipeline.CAMEL_CASE_DESCRIPTION,
             f"df = {_lib('datacleansing.data_cleanser', 'rename_to_camel_case')}(df)")

    if ds.additional_steps or ds.step2:
        lines = [_heading("2. Dataset-specific steps")] + [_comment(f"- {text}") for text in ds.additional_steps]
        out.append("\n".join(lines) + ("\n" + ds.step2 if ds.step2 else ""))

    cleansing = []
    opts = resolve(ds.cleansing.get("utm_to_decimal_degrees", False),
                   dataset_pipeline.CLEANSING_DEFAULTS["utm_to_decimal_degrees"], "utm_to_decimal_degrees")
    if opts:
        if opts["zone"] is None:
            raise ValueError(f"Chunk '{ds.label}': 'utm_to_decimal_degrees' needs a 'zone'.")
        cleansing.append((geography.UTM_TO_DECIMAL_DEGREES_DESCRIPTION,
                          f"df = {_lib('datacleansing.geography', 'utm_to_decimal_degrees')}(df, {_kwargs(opts)})"))
    opts = resolve(ds.cleansing.get("fix_types", False), dataset_pipeline.CLEANSING_DEFAULTS["fix_types"], "fix_types")
    if opts:
        cleansing.append((datatype_fixer.PROCESSING_DESCRIPTION,
                          f"df = {_lib('datacleansing.datatype_fixer', 'DataTypeFixer')}(df).fix_types({_kwargs(opts)})"))
    wkt_fields = [f for f in (ds.cleansing.get("split_wkt_points") or []) if f]
    if wkt_fields:
        cleansing.append((geography.SPLIT_WKT_POINTS_DESCRIPTION,
                          f"df = {_lib('datacleansing.geography', 'split_wkt_points')}(df, {wkt_fields!r})"))
    opts = resolve(ds.cleansing.get("fill_from_units", False), dataset_pipeline.CLEANSING_DEFAULTS["fill_from_units"],
                   "fill_from_units")
    if opts and opts["fields"]:
        cleansing.append((geography.FILL_FROM_UNITS_DESCRIPTION,
                          f"df = {_lib('datacleansing.geography', 'fill_from_units')}"
                          f"(df, f\"{{source_data_directory}}/{opts['units_file']}\", "
                          f"{opts['unit_col']!r}, {opts['fields']!r})"))
    opts = resolve(ds.cleansing.get("taxonomy", False), dataset_pipeline.CLEANSING_DEFAULTS["taxonomy"], "taxonomy")
    if opts:
        cleansing.append((taxonomic_cleanser.PROCESSING_DESCRIPTION,
                          f"df = {_lib('datacleansing.taxonomic_cleanser', 'TaxonomicCleanser')}"
                          f"(df, tsns_path=f\"{{source_data_directory}}/{opts['tsns_file']}\""
                          + (f", kingdom={opts['kingdom']!r}" if opts["kingdom"] != "All" else "") + ")"
                          f".add_taxonomic_info({opts['name_col']!r})"))
    note_fields = ds.cleansing.get("clean_text", [])
    if note_fields is not False:
        note_fields = [f for f in note_fields if f]
        clean = f"df = {_lib('datacleansing.text_cleaner', 'TextCleaner')}(df).clean_all({{'description': {note_fields!r}}})"
        description = text_cleaner.BASELINE_DESCRIPTION
        if note_fields:
            description += f". {text_cleaner.PROCESSING_DESCRIPTIONS['description']} ({', '.join(note_fields)})"
        else:
            external.add(("import", "warnings", None))
            clean = ("with warnings.catch_warnings():\n"
                     "    # No note fields: only the baseline whitespace pass runs\n"
                     "    warnings.filterwarnings(\"ignore\", message=\"clean_all\\\\(\\\\): no columns matched\")\n"
                     f"    {clean}")
        cleansing.append((description, clean))
    if ds.post_cleansing_drop_duplicates:
        cleansing.append((dataset_pipeline.POST_CLEANSING_DUPLICATES_DESCRIPTION,
                          "df = df.drop_duplicates().reset_index(drop=True)"))
    out.append(_heading("3. Cleansing"))
    for comment, code in cleansing:
        step(comment, code)

    qc = []
    taxon = dataset_pipeline.taxonomy_corrections_options(ds.qc.get("taxonomy_corrections"), ds.cleansing)
    if taxon:
        taxon_fields, kingdom = taxon
        # The validated corrections from the ruleset's Taxonomy sheet, embedded so the script needs no workbook
        corrections = getattr(ds, "taxonomy_corrections", {})
        qc.append((taxonomic_handling.PROCESSING_DESCRIPTION,
                   f"df = {_lib('qckit.taxonomic_handling', 'fill_taxonomy')}(df, {taxon_fields!r}, "
                   f"{corrections!r}, f\"{{source_data_directory}}/{dataset_pipeline.tsns_file(ds.cleansing)}\", "
                   f"{kingdom!r})"))
    opts = resolve(ds.qc.get("dq_rules", False), dataset_pipeline.QC_DEFAULTS["dq_rules"], "dq_rules")
    if opts:
        constants = rulesets[opts.pop("ruleset_path")]
        defaults = {"timeseries": False, "date_time_col": None, "interval": "D"}
        extra = {k: v for k, v in opts.items() if defaults.get(k, object()) != v}
        args = ", ".join(["df", "source_file=filename"] + [f"{k}={v!r}" for k, v in extra.items()])
        qc.append(("Each field is evaluated against the data quality rules above; fields with any Rejected (R) "
                   "or Suspect (S) values get a [FieldName]_flag field, with flag codes and annotations where "
                   "defined",
                   f"results = {_lib('qckit.dq_evaluator', 'DQEvaluator')}({constants[0]}, {constants[1]})"
                   f".evaluate({args})\n"
                   "df = results.df_flagged"))
    geo = resolve(ds.qc.get("geography", False), dataset_pipeline.QC_DEFAULTS["geography"], "geography")
    if geo:
        if not opts:
            raise ValueError(f"Chunk '{ds.label}': the 'geography' test needs 'dq_rules' enabled.")
        qc.append((geography_checker.processing_description(geo.get("buffer_m")),
                   f"{_lib('qckit.geography_checker', 'run_boundary_check')}(df, results=results, "
                   f"source_file=filename, output_map=None, {_kwargs(geo)})\n"
                   "df = results.df_flagged"))
    if qc:
        out.append(_heading("4. Quality control"))
        for comment, code in qc:
            step(comment, code)

    if ds.post_processing_steps or ds.step5:
        lines = [_heading("5. Post-processing")] + [_comment(f"- {text}") for text in ds.post_processing_steps]
        out.append("\n".join(lines) + ("\n" + ds.step5 if ds.step5 else ""))

    out.append(_heading("6. Write the analysis-ready file"))
    step(data_cleanser.CONVERT_TO_STRING_DESCRIPTION,
         f"df = {_lib('datacleansing.data_cleanser', 'convert_all_to_string')}(df)\n"
         f'df.to_csv(f"{{final_data_directory}}/{ds.stem}.csv", index=False)\n'
         f'print(f"Wrote {{final_data_directory}}/{ds.stem}.csv ({{len(df)}} rows)")')
    return out


# ─────────────────────────────────────────────────────────────────────────────
# Ruleset
# ─────────────────────────────────────────────────────────────────────────────

def _literal(value):
    """Python source for a ruleset cell value."""
    if isinstance(value, np.generic):
        value = value.item()
    if value is None or (isinstance(value, float) and np.isnan(value)) or value is pd.NaT:
        return "None"
    if isinstance(value, (bool, int, float, str)):
        return repr(value)
    if isinstance(value, pd.Timestamp):
        return f"pd.Timestamp({value.isoformat()!r})"
    if isinstance(value, datetime):
        return f"pd.Timestamp({value.isoformat()!r}).to_pydatetime()"
    if isinstance(value, date):
        return f"pd.Timestamp({value.isoformat()!r}).date()"
    if isinstance(value, time):
        return f"pd.Timestamp('1900-01-01T{value.isoformat()}').time()"
    raise ValueError(f"Can't embed ruleset value {value!r} ({type(value).__name__})")


def _ruleset_code(path, columns, names):
    """Source for the CONSTANT/FIELD comparison lists, keeping only rules that can apply."""
    from qckit import dq_evaluator

    rows = dq_evaluator.read_ruleset(path)
    # Closed on exit; left open, it locks the workbook and Excel can't save over it
    with pd.ExcelFile(path) as xls:
        headers = {sheet: [str(c) for c in pd.read_excel(xls, sheet_name=sheet, nrows=0).columns]
                   for sheet in _RULESET_SHEETS if sheet in xls.sheet_names}

    def present(value):
        return columns is None or (pd.notna(value) and str(value).strip() in columns)

    kept = (
        [r for r in rows[0] if present(r[1] if len(r) > 1 else None)],
        [r for r in rows[1] if present(r[1] if len(r) > 1 else None) or present(r[4] if len(r) > 4 else None)],
    )
    blocks = []
    for sheet, name, sheet_rows in zip(_RULESET_SHEETS, names, kept):
        header = headers.get(sheet, [])
        lines = [_comment(f"{sheet} rules from {Path(path).name}"
                          + ("" if columns is None else ", limited to the fields in these data")
                          + (f". Columns: {', '.join(header)}" if header else ""))]
        lines.append(f"{name} = [")
        lines += [f"    [{', '.join(_literal(v) for v in row)}]," for row in sheet_rows]
        lines.append("]")
        blocks.append("\n".join(lines))
    uses_today = any(isinstance(r[4] if len(r) > 4 else None, str) and r[4].strip().lower() in ("today", "now")
                     for r in kept[0])
    return "\n\n".join(blocks), uses_today


# ─────────────────────────────────────────────────────────────────────────────
# Header information
# ─────────────────────────────────────────────────────────────────────────────

def _git_commit():
    try:
        commit = subprocess.run(["git", "-C", str(REPO_ROOT), "rev-parse", "--short", "HEAD"],
                                capture_output=True, text=True, check=True).stdout.strip()
        dirty = subprocess.run(["git", "-C", str(REPO_ROOT), "status", "--porcelain"],
                               capture_output=True, text=True, check=True).stdout.strip()
        return commit + (" plus uncommitted changes" if dirty else "")
    except (OSError, subprocess.CalledProcessError):
        return "unknown"


def _project_metadata(project):
    path = Path(project["project_data_directory"]) / "project_metadata.csv"
    if not path.exists():
        return {}
    df = pd.read_csv(path, dtype=str)
    return {f: v for f, v in zip(df["field"], df["value"]) if isinstance(v, str) and v.strip()}


def _requirements(records, text):
    """'package version' strings for the third-party packages the script needs."""
    roots = {r[1].split(".")[0] for r in records}
    if "parquet" in text:
        # whichever engine pandas uses here
        engine = type(pd.io.parquet.get_engine("auto")).__name__
        roots.add("fastparquet" if "FastParquet" in engine else "pyarrow")
    if "get_engine" in text:
        roots.add("pyodbc")
    roots -= set(sys.stdlib_module_names)
    distributions = metadata.packages_distributions()
    out = []
    for root in sorted(roots, key=str.lower):
        for dist in distributions.get(root, [root])[:1]:
            try:
                out.append(f"{dist} {metadata.version(dist)}")
            except metadata.PackageNotFoundError:
                out.append(dist)
    return out


def _environment_variables(section3_code):
    """Names of the environment variables the database connections read."""
    general = _Module.get("utils.general_utilities")
    names = []
    for match in re.finditer(r"\b(get_engine(?:_UTF_fix)?)\(\s*['\"]([^'\"]+)['\"]", section3_code):
        config_fn = general.definition(_ENGINE_CONFIG[match.group(1)])[1]
        for suffix in re.findall(r"\{prefix\}_(\w+)", config_fn):
            name = f"{match.group(2)}_{suffix}"
            if name not in names:
                names.append(name)
    return names


def _render_imports(records):
    def is_std(record):
        return record[1].split(".")[0] in sys.stdlib_module_names

    groups = ["\n".join(f"from __future__ import {r[2]}" for r in sorted(records) if r[1] == "__future__")]
    records = [r for r in records if r[1] != "__future__"]
    for std in (True, False):
        plain = sorted({f"import {r[1]}" + (f" as {r[2]}" if r[2] else "")
                        for r in records if r[0] == "import" and is_std(r) == std})
        froms = {}
        for r in records:
            if r[0] == "from" and is_std(r) == std:
                froms.setdefault(r[1], set()).add(r[2] + (f" as {r[3]}" if r[3] else ""))
        plain += [f"from {m} import {', '.join(sorted(names))}" for m, names in sorted(froms.items())]
        if plain:
            groups.append("\n".join(plain))
    return "\n\n".join(g for g in groups if g)


def _binding_identity(record):
    if record[0] == "import":
        return ("module", record[1]) if record[2] else ("module", record[1].split(".")[0])
    return ("attr", record[1], record[2])


def _bound_name(record):
    if record[0] == "import":
        return record[2] or record[1].split(".")[0]
    return record[3] or record[2]


# ─────────────────────────────────────────────────────────────────────────────
# Export
# ─────────────────────────────────────────────────────────────────────────────

def export(qmd_path, project, verify=True):
    """
    Write a self-contained script that reproduces the analysis-ready data
    files from sections 3 (data retrieval) and 4.x (data processing) of
    *qmd_path*.

    Parameters:
        qmd_path (str): The filled-in Data Packager .qmd.
        project (dict): Directory paths returned by write_project_metadata().
        verify (bool): Run the script on a copy of the source files and check
            that it reproduces the files in 3_analysisready byte for byte.

    Returns:
        Path: The script, data/{prefix}/5_datapackagefiles/{prefix}_data_processing.py.
    """
    chunks = _read_chunks(qmd_path)
    template_comments = _template_comments()
    meta = _project_metadata(project)
    data_dir = Path(project["project_data_directory"]).parent
    prefix = meta.get("data_package_file_prefix", data_dir.name)
    out_dir = Path(project["dpkg_data_directory"])
    out_path = out_dir / f"{prefix}_data_processing.py"
    directories = {k: Path(v).relative_to(data_dir).as_posix() for k, v in project.items()
                   if k.endswith("_directory") and isinstance(v, str)}

    # The setup chunk's imports name what the chunks' own code refers to.
    user_bindings = {p: ("pkg", p) for p in PACKAGES}
    setup = next((c for c in chunks if c[0] == "1"), None)
    if setup:
        for node in ast.parse(setup[3]).body:
            if isinstance(node, (ast.Import, ast.ImportFrom)):
                user_bindings.update(_import_bindings(node))

    external = {("from", "__future__", "annotations", None), ("import", "argparse", None),
                ("import", "pandas", "pd")}

    def user_code(code):
        code, ext = _resolve_refs(_strip_bookkeeping(code), user_bindings)
        external.update(ext)
        return code

    section3 = [c for c in chunks if c[0] == "3"]
    retrieval = "\n\n".join(user_code(c[3]).strip("\n") for c in section3 if c[3].strip())
    if retrieval and not ast.parse(retrieval).body:
        retrieval = ""

    datasets = [_Dataset(c[1], c[2], c[3], template_comments) for c in chunks if c[0] == "4" and c[4]]
    if not datasets:
        raise ValueError(f"No data processing sections found in {qmd_path}")
    for ds in datasets:
        ds.step0 = user_code(ds.step0) if ds.step0 else ""
        ds.step2 = user_code(ds.step2) if ds.step2 else ""
        ds.step5 = user_code(ds.step5) if ds.step5 else ""
        taxon = dataset_pipeline.taxonomy_corrections_options(ds.qc.get("taxonomy_corrections"), ds.cleansing)
        if taxon:
            from qckit import taxonomic_handling
            ds.taxonomy_corrections = taxonomic_handling.read_corrections(
                dataset_pipeline.chunk_ruleset_path(ds.qc, project), taxon[0])

    # Data quality rules: one pair of lists per ruleset, limited to the fields in the data
    ruleset_users = {}
    for ds in datasets:
        opts = dataset_pipeline._resolve(ds.qc.get("dq_rules", False), dataset_pipeline.QC_DEFAULTS["dq_rules"],
                                         "dq_rules")
        if opts:
            ruleset_users.setdefault(opts["ruleset_path"], []).append(ds)
    rulesets, ruleset_blocks, uses_today = {}, [], False
    for n, (path, users) in enumerate(ruleset_users.items(), start=1):
        suffix = "" if len(ruleset_users) == 1 else f"_{n}"
        names = (f"CONSTANT_COMPARISONS{suffix}", f"FIELD_COMPARISONS{suffix}")
        columns = set()
        for ds in users:
            snapshot = Path(project["qc_data_directory"]) / f"{ds.stem}.parquet"
            if not snapshot.exists():
                columns = None
                break
            columns.update(pd.read_parquet(snapshot).columns.astype(str))
        code, today = _ruleset_code(dataset_pipeline.ruleset_path(path, project), columns, names)
        rulesets[path], uses_today = names, uses_today or today
        ruleset_blocks.append(code)

    taken = {"main", "retrieve_data"}
    functions = []
    for ds in datasets:
        name = _function_name(ds.stem, taken)
        body = "\n\n".join(_steps(ds, rulesets, external))
        functions.append((name, ds,
                          f"def {name}():\n"
                          f'    """{ds.heading}: {ds.filename} -> {ds.stem}.csv"""\n'
                          f"    filename = {ds.filename!r}\n\n"
                          f"{_indent(body)}\n"))

    script_code = "\n".join([retrieval] + [f[2] for f in functions])

    # Copy in the library code, following references until nothing new turns up
    definitions = {}   # (module, top-level line) -> _Definition
    owner = {}         # (module, name) -> key into definitions
    queue = sorted(_placeholders(script_code))
    while queue:
        module_name, name = queue.pop()
        if (module_name, name) in owner:
            continue
        module = _Module.get(module_name)
        node, text = module.definition(name)
        key = (module_name, node.lineno)
        if key not in definitions:
            definition = _Definition(module, node, text)
            definitions[key] = definition
            external.update(definition.external)
            queue.extend(sorted(definition.deps))
        for n in definitions[key].names:
            owner[(module_name, n)] = key

    # External imports must not bind one name two different ways
    bound = {}
    for record in external:
        bound.setdefault(_bound_name(record), set()).add(_binding_identity(record))
    clashes = {name for name, ids in bound.items() if len(ids) > 1}
    if clashes:
        raise ValueError(f"Imports bind {sorted(clashes)} to different things in different modules; "
                         f"use one import style for them.")

    # Final names: keep each library name unless two modules (or the script) use it
    module_order = []

    def visit(module_name, seen):
        if module_name in seen:
            return
        seen.add(module_name)
        for key, definition in definitions.items():
            if key[0] == module_name:
                for dep in definition.deps:
                    if dep[0] != module_name:
                        visit(dep[0], seen)
        module_order.append(module_name)

    seen = set()
    for module_name in dict.fromkeys(k[0] for k in sorted(definitions, key=lambda k: k[0])):
        visit(module_name, seen)

    reserved = set(taken) | set(bound) | set(directories) | {"project", "DEFAULT_DATA_DIR"} | \
        {name for names in rulesets.values() for name in names}
    final, used = {}, set(reserved)
    for module_name in module_order:
        for (mod, name), key in sorted(owner.items()):
            if mod != module_name:
                continue
            new = name
            if new in used:
                base = module_name.split(".")[-1]
                new = f"_{base}{name}" if name.startswith("_") else f"{base}_{name}"
                while new in used:
                    new += "_"
            used.add(new)
            final[(mod, name)] = new

    def render(text):
        return _PLACEHOLDER.sub(lambda m: final[(m.group(1).replace(_SEP_MOD, "."), m.group(2))], text)

    # Assemble the script
    library_blocks = []
    for module_name in module_order:
        defs = sorted((d for k, d in definitions.items() if k[0] == module_name), key=lambda d: d.lineno)
        rel = Path(_Module.get(module_name).path).relative_to(REPO_ROOT).as_posix()
        banner = f"# {'─' * 77}\n# From {rel}\n# {'─' * 77}"
        library_blocks.append(banner + "\n\n" + "\n\n".join(render(d.text).rstrip("\n") for d in defs))

    referenced = {name for name in directories if re.search(rf"\b{name}\b", render(script_code))}
    referenced |= {"source_data_directory", "final_data_directory"}
    uses_project = bool(re.search(r"\bproject\b", render(retrieval + "".join(d.step0 + d.step2 + d.step5 for d in datasets))))
    dir_names = [name for name in directories if name in referenced]

    main_lines = [
        "def main():",
        f"    global {', '.join(dir_names + (['project'] if uses_project else []))}",
        "    parser = argparse.ArgumentParser(description=__doc__.strip().splitlines()[0],",
        "                                     formatter_class=argparse.RawDescriptionHelpFormatter)",
        '    parser.add_argument("--data-dir", default=DEFAULT_DATA_DIR,',
        f'                        help="working directory (default: %(default)s); source files are read from '
        f'DATA_DIR/{directories["source_data_directory"]} and analysis-ready files written to '
        f'DATA_DIR/{directories["final_data_directory"]}")',
    ]
    if retrieval:
        main_lines.append('    parser.add_argument("--skip-retrieval", action="store_true",\n'
                          '                        help="use the source files already in the source directory")')
    main_lines.append("    args = parser.parse_args()\n")
    main_lines += ["    # Progress messages use symbols some consoles can't show; replace rather than fail",
                   "    for stream in (sys.stdout, sys.stderr):",
                   '        stream.reconfigure(errors="replace")\n']
    external.add(("import", "sys", None))
    for name in dir_names:
        main_lines.append(f'    {name} = f"{{args.data_dir}}/{directories[name]}"')
    if uses_project:
        main_lines.append("    project = {" + ", ".join(f"{n!r}: {n}" for n in dir_names) + "}")
    external.add(("import", "os", None))
    main_lines += ["    os.makedirs(source_data_directory, exist_ok=True)",
                   "    os.makedirs(final_data_directory, exist_ok=True)\n"]
    if retrieval:
        main_lines.append("    if not args.skip_retrieval:\n        retrieve_data()")
    main_lines += [f"    {name}()" for name, _, _ in functions]

    retrieval_function = ""
    if retrieval:
        retrieval_function = ('def retrieve_data():\n'
                              '    """Get the source data (data retrieval, section 3)."""\n'
                              f"{_indent(render(retrieval))}\n")

    all_code = render(script_code) + "".join(library_blocks)
    env_vars = _environment_variables(all_code) if retrieval else []
    access = {f: v for f, v in meta.items() if re.search(r"access_?date$", f, re.I)}
    web = [label for needle, label in (("itis.gov", "ITIS taxonomy"), ("irmaservices.nps.gov/Unit", "NPS park boundaries"))
           if needle in all_code]
    requirements = _requirements(external, all_code)

    title = meta.get("script_title", f"{prefix}: Data Processing Script")
    doc = [title, "=" * len(title), ""]
    if meta.get("script_reference_code"):
        doc += [f"DataStore reference code: {meta['script_reference_code']}", ""]
    doc += ["Reproduces the analysis-ready data files of this data package from their sources.", ""]
    if retrieval:
        doc.append("  retrieve_data()      gets the source data")
    width = max(len(name) + 2 for name, _, _ in functions)
    if retrieval:
        doc[-1] = f"  {'retrieve_data()':<{width}}  gets the source data"
    for name, ds, _ in functions:
        doc.append(f"  {name + '()':<{width}}  {ds.filename} -> {ds.stem}.csv")
    doc += ["",
            textwrap.fill(f"Generated {date.today().isoformat()} by utils/reproducible_script.py from "
                          f"\"{Path(qmd_path).name}\" (DataPackagerTemplate commit {_git_commit()}). "
                          "Every function and class from the template's packages that the processing used is "
                          "copied in below, so the script needs only the packages listed under Software.", 79),
            "", "Data access", "-----------"]
    if retrieval:
        doc.append(textwrap.fill("retrieve_data() needs access to the source systems."
                                 + (f" Database connections are read from these environment variables: "
                                    f"{', '.join(env_vars)}." if env_vars else ""), 79))
    else:
        doc.append(textwrap.fill(f"Put the source files in DATA_DIR/{directories['source_data_directory']} "
                                 f"and any project files the processing reads (such as lookup tables) in "
                                 f"DATA_DIR/{directories['project_data_directory']}.", 79))
    if access:
        doc += ["", "The source data for the published files were accessed on:"]
        doc += [f"  {f}: {v}" for f, v in access.items()]
    notes = []
    if web:
        notes.append(f"Web services ({', '.join(web)}) return current data, so results can differ from the "
                     "published files if those sources have changed.")
    if uses_today:
        notes.append("Data quality rules with a criteria of 'today' are evaluated against the date the script runs.")
    for note in notes:
        doc += ["", textwrap.fill(note, 79)]
    usage = f"python {out_path.name} [--data-dir DATA_DIR]" + (" [--skip-retrieval]" if retrieval else "")
    doc += ["", "Usage", "-----", f"  {usage}", "", "Software", "--------",
            f"  Python {sys.version.split()[0]}"] + [f"  {r}" for r in requirements]

    parts = ['"""\n' + "\n".join(doc) + '\n"""',
             _render_imports(external),
             f"DEFAULT_DATA_DIR = {data_dir.as_posix()!r}"]
    parts += ruleset_blocks
    parts += library_blocks
    banner = f"# {'─' * 77}\n# Processing\n# {'─' * 77}"
    parts.append(banner + "\n\n" + "\n\n".join(([retrieval_function] if retrieval_function else [])
                                                + [render(f[2]) for f in functions]).rstrip("\n"))
    parts.append("\n".join(main_lines))
    parts.append('if __name__ == "__main__":\n    main()')
    script = "\n\n\n".join(p.strip("\n") for p in parts if p.strip()) + "\n"

    compile(script, str(out_path), "exec")
    out_dir.mkdir(parents=True, exist_ok=True)
    out_path.write_text(script, encoding="utf-8", newline="\n")
    print(f"Wrote {out_path} ({len(script.splitlines())} lines)")

    if verify:
        _verify(out_path, project, directories, [ds.stem for ds in datasets])
    return out_path


def _verify(script_path, project, directories, stems):
    """Run the script on a copy of the source files; its output must match 3_analysisready."""
    work = Path(tempfile.mkdtemp(prefix="reproduce_"))
    data_dir = work / "data"
    shutil.copytree(project["source_data_directory"], data_dir / directories["source_data_directory"])
    # Inputs the processing reads from the project directory (lookup tables, the QC ruleset)
    if Path(project["project_data_directory"]).is_dir():
        shutil.copytree(project["project_data_directory"], data_dir / directories["project_data_directory"],
                        ignore=shutil.ignore_patterns("results_store.json*"))
    print(f"Verifying: running {script_path.name} on a copy of the source files...")
    # -I: isolated from this repository and the user's site-packages/PYTHONPATH
    command = [sys.executable, "-I", "-X", "utf8", str(Path(script_path).resolve()), "--data-dir", str(data_dir)]
    if "--skip-retrieval" in Path(script_path).read_text(encoding="utf-8"):
        command.append("--skip-retrieval")
    run = subprocess.run(command, cwd=work, capture_output=True, text=True, encoding="utf-8", errors="replace")
    if run.returncode != 0:
        raise RuntimeError(f"The script failed (files kept in {work}):\n{run.stdout[-3000:]}\n{run.stderr[-3000:]}")
    mismatched = []
    for stem in stems:
        expected = Path(project["final_data_directory"]) / f"{stem}.csv"
        actual = data_dir / directories["final_data_directory"] / f"{stem}.csv"
        if not expected.exists() or not actual.exists() or not filecmp.cmp(expected, actual, shallow=False):
            mismatched.append(f"  {stem}.csv: {_describe_difference(expected, actual)}")
    if mismatched:
        raise RuntimeError(f"The script's output differs from {project['final_data_directory']} "
                           f"(files kept in {work}):\n" + "\n".join(mismatched) + "\n"
                           f"The script is built from the saved .qmd, so save it, rerun section 4 so the "
                           f"analysis-ready files match its settings, then export again.")
    shutil.rmtree(work, ignore_errors=True)
    print(f"Verified: the script reproduces all {len(stems)} analysis-ready file(s) exactly.")


def _describe_difference(expected, actual):
    """A short account of how the script's output differs from the analysis-ready file."""
    if not expected.exists():
        return "not in the analysis-ready directory"
    if not actual.exists():
        return "the script didn't write it"
    want = expected.read_text(encoding="utf-8").splitlines()
    got = actual.read_text(encoding="utf-8").splitlines()
    if want[:1] != got[:1]:
        want_cols = pd.read_csv(io.StringIO(want[0]), dtype=str).columns.tolist() if want else []
        got_cols = pd.read_csv(io.StringIO(got[0]), dtype=str).columns.tolist() if got else []
        only_want = [c for c in want_cols if c not in got_cols]
        only_got = [c for c in got_cols if c not in want_cols]
        if not only_want and not only_got:
            return "same fields in a different order"
        parts = []
        if only_want:
            parts.append(f"fields only in the analysis-ready file: {', '.join(only_want[:8])}"
                         + (" ..." if len(only_want) > 8 else ""))
        if only_got:
            parts.append(f"fields only in the script's output: {', '.join(only_got[:8])}"
                         + (" ..." if len(only_got) > 8 else ""))
        return "; ".join(parts)
    if len(want) != len(got):
        return f"{len(want) - 1} rows in the analysis-ready file, {len(got) - 1} in the script's output"
    line = next(n for n, (a, b) in enumerate(zip(want, got), start=1) if a != b) if want != got else None
    if line is None:
        return "line endings or encoding differ"
    return f"first difference on line {line}:\n    analysis-ready: {want[line - 1][:150]}\n    script:         {got[line - 1][:150]}"
