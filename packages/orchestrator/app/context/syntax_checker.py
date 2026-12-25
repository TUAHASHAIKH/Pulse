"""
Lightweight static syntax checker for Python, JavaScript, JSON, etc.
Assists the Code Quality Agent by identifying deterministic parser errors.
"""

from __future__ import annotations

import ast
import json
import os
import re
import shutil
import subprocess
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

from app.utils.logger import setup_logger

logger = setup_logger("pulse.context.syntax_checker")


@dataclass
class SyntaxIssue:
    file: str
    line: int
    message: str
    evidence: str = ""
    error_type: str = "SyntaxError"
    certain: bool = True  # False: a guess, which the agent should check


# Files whose own tools allow comments and a comma after the last item
_WITH_COMMENTS = re.compile(
    r"(?:^|/)(?:(?:ts|js)config(?:\.[\w.-]+)?|\.(?:eslintrc|babelrc|jshintrc|swcrc|prettierrc|stylelintrc)|tslint|"
    r"devcontainer|deno|nx|project|turbo|biome|angular|wrangler|typedoc|renovate|lerna|\.vscode/[^/]+|\.devcontainer/.+)\.json$",
    re.IGNORECASE,
)
_NEVER_COMMENTS = {"package.json", "composer.json"}
_STRING = r'("(?:\\.|[^"\\\n])*")'


def _without_comments(text: str) -> str:
    """JSON as VS Code and TypeScript read it. Everything keeps its line and column."""
    text = re.sub(_STRING + r"|//[^\n]*|/\*.*?\*/", lambda m: m[1] or re.sub(r"[^\n]", " ", m[0]), text, flags=re.DOTALL)
    return re.sub(_STRING + r",?|,(?=\s*[}\]])", lambda m: m[0] if m[1] else " ", text)


def check_python_syntax(content: str, filename: str) -> list[SyntaxIssue]:
    """Check Python code using built-in compile / ast.parse."""
    issues: list[SyntaxIssue] = []
    try:
        compile(content, filename, "exec")
    except SyntaxError as e:
        line = e.lineno or 1
        snippet = (e.text or "").strip()
        if not snippet and content:
            lines = content.splitlines()
            if 0 < line <= len(lines):
                snippet = lines[line - 1].strip()
        issues.append(
            SyntaxIssue(
                file=filename,
                line=line,
                message=f"{type(e).__name__}: {e.msg}",
                evidence=snippet,
                error_type=type(e).__name__,
            )
        )
    except Exception as e:
        logger.debug(f"Python syntax check exception on {filename}: {e}")
    return issues


def check_json_syntax(content: str, filename: str) -> list[SyntaxIssue]:
    """Check JSON syntax using standard json.loads."""
    try:
        json.loads(content)
        return []
    except json.JSONDecodeError as e:
        error = e
    certain = True
    if Path(filename).name.lower() not in _NEVER_COMMENTS:
        try:
            json.loads(_without_comments(content))
            if _WITH_COMMENTS.search(filename.replace("\\", "/")):
                return []
            certain = False  # only comments or a last comma: some programs read that, most don't
        except json.JSONDecodeError as e:
            error = e
    lines = content.splitlines()
    snippet = lines[error.lineno - 1].strip() if 0 < error.lineno <= len(lines) else ""
    return [SyntaxIssue(
        file=filename, line=error.lineno, message=f"JSONDecodeError: {error.msg}",
        evidence=snippet, error_type="JSONDecodeError", certain=certain,
    )]


def _node_check(node: str, content: str, suffix: str) -> Optional[tuple[int, str, str]]:
    """(line, message, code) of the first error node finds, or None."""
    fd, path = tempfile.mkstemp(suffix=suffix)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="") as f:
            f.write(content)
        proc = subprocess.run(
            [node, "--check", path],
            capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=10,
        )
    finally:
        try:
            os.remove(path)
        except OSError:
            pass
    if proc.returncode == 0:
        return None
    output = proc.stderr or proc.stdout or ""
    # "<path>:12\n<code line>\n<caret>\n\nSyntaxError: ..."
    # (the code/caret lines are blank for "Unexpected end of input")
    place = re.search(re.escape(os.path.basename(path)) + r":(\d+)", output)
    error = re.search(r"^(SyntaxError:[^\r\n]+)", output, re.MULTILINE)
    if not place or not error:
        return 1, output.strip().splitlines()[-1] if output.strip() else "Syntax error", ""
    code = output[place.end():].lstrip("\r\n").splitlines()
    snippet = code[0].strip() if code else ""
    return int(place[1]), error[1].strip(), "" if snippet.startswith("SyntaxError") else snippet


def check_js_syntax(content: str, filename: str) -> list[SyntaxIssue]:
    """
    Check JavaScript syntax using `node --check` if node is available.
    """
    node = shutil.which("node")
    ext = Path(filename).suffix.lower()
    if not node or ext not in {".js", ".mjs", ".cjs"}:
        # TypeScript or JSX requires transpiler, fallback to delimiter check
        return _check_delimiters(content, filename)

    # Node 22's `--check` silently passes files it auto-detects as ES modules
    # (e.g. a .js file using `export`), even when they don't parse. Checking
    # them as .mjs forces a real ESM parse. Plain CommonJS stays .js so strict
    # mode rules don't flag valid sloppy-mode scripts.
    code = re.sub(r"/\*.*?\*/", "", content, flags=re.DOTALL)
    module = ext == ".js" and re.search(r"^\s*(?:import|export)\b", code, re.MULTILINE) is not None
    try:
        error = _node_check(node, content, ".mjs" if module else ext)
        if error and ext == ".js" and not module and not _node_check(node, content, ".mjs"):
            error = None  # a module only by its package.json
    except (OSError, subprocess.TimeoutExpired) as e:
        logger.debug(f"Node syntax check failed: {e}")
        return _check_delimiters(content, filename)
    if not error:
        return []
    line, message, snippet = error
    if "Unexpected token '<'" in message or "@flow" in content[:500]:
        # React components in a .js file, or Flow types: right for their build tool, but not for node
        return _check_delimiters(content, filename)
    return [SyntaxIssue(file=filename, line=line, message=message, evidence=snippet)]


def _check_delimiters(content: str, filename: str) -> list[SyntaxIssue]:
    """Lightweight fallback checker for unclosed/mismatched brackets and braces."""
    pairs = {"(": ")", "{": "}", "[": "]"}
    reverse_pairs = {")": "(", "}": "{", "]": "["}
    stack: list[tuple[str, int]] = []  # (char, line_no)

    in_line_comment = False
    in_block_comment = False
    in_single_quote = False
    in_double_quote = False
    in_backtick = False

    lines = content.splitlines()
    for line_idx, line in enumerate(lines, start=1):
        in_line_comment = False
        i = 0
        n = len(line)
        while i < n:
            ch = line[i]
            # Handle comments
            if not in_single_quote and not in_double_quote and not in_backtick:
                if not in_block_comment and i + 1 < n and line[i:i+2] == "//":
                    in_line_comment = True
                    break
                if not in_block_comment and i + 1 < n and line[i:i+2] == "/*":
                    in_block_comment = True
                    i += 2
                    continue
                if in_block_comment and i + 1 < n and line[i:i+2] == "*/":
                    in_block_comment = False
                    i += 2
                    continue

            if in_block_comment or in_line_comment:
                i += 1
                continue

            # Handle strings
            if ch == "\\" and (in_single_quote or in_double_quote or in_backtick):
                i += 2
                continue

            if ch == "'" and not in_double_quote and not in_backtick:
                in_single_quote = not in_single_quote
            elif ch == '"' and not in_single_quote and not in_backtick:
                in_double_quote = not in_double_quote
            elif ch == '`' and not in_single_quote and not in_double_quote:
                in_backtick = not in_backtick
            elif not in_single_quote and not in_double_quote and not in_backtick:
                if ch in pairs:
                    stack.append((ch, line_idx))
                elif ch in reverse_pairs:
                    expected = reverse_pairs[ch]
                    if not stack:
                        return [
                            SyntaxIssue(
                                file=filename,
                                line=line_idx,
                                message=f"SyntaxError: Unmatched closing delimiter '{ch}'",
                                evidence=line.strip(),
                                error_type="SyntaxError",
                                certain=False,
                            )
                        ]
                    top_ch, top_line = stack.pop()
                    if top_ch != expected:
                        return [
                            SyntaxIssue(
                                file=filename,
                                line=line_idx,
                                message=f"SyntaxError: Mismatched delimiter: expected '{pairs[top_ch]}' to match '{top_ch}' on line {top_line}, but found '{ch}'",
                                evidence=line.strip(),
                                error_type="SyntaxError",
                                certain=False,
                            )
                        ]
            i += 1

    if in_backtick:
        return [
            SyntaxIssue(
                file=filename,
                line=len(lines),
                message="SyntaxError: Unterminated template literal (unclosed backtick)",
                evidence=lines[-1].strip() if lines else "",
                error_type="SyntaxError",
                certain=False,
            )
        ]

    if stack:
        unclosed_ch, unclosed_line = stack[-1]
        line_content = lines[unclosed_line - 1].strip() if 0 < unclosed_line <= len(lines) else ""
        return [
            SyntaxIssue(
                file=filename,
                line=unclosed_line,
                message=f"SyntaxError: Unclosed delimiter '{unclosed_ch}' (missing closing '{pairs[unclosed_ch]}')",
                evidence=line_content,
                error_type="SyntaxError",
                certain=False,
            )
        ]

    return []


def check_syntax_for_file(content: str, filename: str) -> list[SyntaxIssue]:
    """Dispatch syntax check based on file extension."""
    content = content.removeprefix("\ufeff")  # the hidden mark of Windows editors is no error
    if not content.strip():
        return []

    ext = Path(filename).suffix.lower()
    if ext == ".py":
        return check_python_syntax(content, filename)
    elif ext == ".json":
        return check_json_syntax(content, filename)
    elif ext in {".js", ".mjs", ".cjs", ".jsx", ".ts", ".tsx"}:
        return check_js_syntax(content, filename)

    return []
