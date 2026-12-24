"""Find errors in an app's log: what failed, and where in the app's own code."""

from __future__ import annotations

import re

from app.sentinel.models import LogError

LogLine = tuple[float, str]  # (time, text)

_ERROR = re.compile(r"(?:^|[\s(\[])((?:[a-z_]\w*\.)*[A-Z]\w*(?:Error|Exception)|Error)(?: \[\w+\])?: (.*)$")
_BARE_ERROR = re.compile(r"^((?:[a-z_]\w*\.)*[A-Z]\w*(?:Error|Exception))$")
_ERROR_LEVEL = re.compile(r"\b(?:ERROR|FATAL|CRITICAL)\b[\s:|\]-]*(.*)$")
_HARMLESS_LEVEL = re.compile(r"\b(?:DEBUG|INFO|WARN|WARNING)\b")
_NODE_FRAME = re.compile(r"^\s+at (?:.*?\()?(?:file://)?((?:/|[A-Za-z]:\\)[^()]*?):(\d+):\d+\)?$")
_PYTHON_FRAME = re.compile(r'^\s+File "([^"]+)", line (\d+)')
_LIBRARY = ("node_modules", "site-packages", "dist-packages", "/lib/python", "<frozen")
_MISSING_SETTING = re.compile(
    r"""(?ix)
      (?:missing|undefined|unset)\b.{0,40}\b(?:env(?:ironment)?\b|config(?:uration)?\b|setting\b)
    | \b(?:env(?:ironment)?|config(?:uration)?|setting)\b.{0,60}\b(?:missing|not\ set|(?:is\ )?required|must\ be\ set|not\ defined)
    | ^KeyError:\ ['"][A-Z][A-Z0-9]*_[A-Z0-9_]+['"]    # os.environ["DATABASE_URL"]
    """
)
_VARIABLE_PARTS = re.compile(r"0x[0-9a-fA-F]+|\b[0-9a-fA-F]{8,}\b|\d+")


def normalise(message: str) -> str:
    """The message without ids and numbers, so repeats of one error look alike."""
    return _VARIABLE_PARTS.sub("#", message)[:200]


def _is_library(path: str) -> bool:
    return any(part in path for part in _LIBRARY)


def _node_frames(lines: list[LogLine], start: int) -> tuple[list[str], str, int]:
    stack: list[str] = []
    file, number = "", 0
    for _, text in lines[start:]:
        if not text.lstrip().startswith("at "):
            break
        stack.append(text)
        frame = _NODE_FRAME.match(text)
        if frame and not file and not _is_library(frame[1]):
            file, number = frame[1], int(frame[2])
    return stack, file, number


def own_files(stack: str) -> list[str]:
    """The app's own files in a stack trace, in the order they appear."""
    frames = (_NODE_FRAME.match(line) or _PYTHON_FRAME.match(line) for line in stack.splitlines())
    return list(dict.fromkeys(f[1] for f in frames if f and not _is_library(f[1])))


def _python_frames(lines: list[LogLine], end: int) -> tuple[list[str], str, int]:
    """The traceback above the error line. Its last own frame is where it failed."""
    first = end
    while first > 0 and lines[first - 1][1].startswith(" "):
        first -= 1
    if first == 0 or not lines[first - 1][1].startswith("Traceback (most recent call last)"):
        return [], "", 0
    stack = [text for _, text in lines[first - 1:end]]
    file, number = "", 0
    for text in stack:
        frame = _PYTHON_FRAME.match(text)
        if frame and not _is_library(frame[1]):
            file, number = frame[1], int(frame[2])
    return stack, file, number


def find_errors(lines: list[LogLine]) -> list[LogError]:
    errors: list[LogError] = []
    for i, (at, text) in enumerate(lines):
        if text[:1].isspace() or _HARMLESS_LEVEL.search(text):
            continue  # part of a stack trace or quoted code, or not a failure
        match = _ERROR.search(text) or _BARE_ERROR.match(text)
        if match:
            kind, message = match[1], match[2] if match.re is _ERROR else ""
            above, file, number = _python_frames(lines, i)
            below: list[str] = []
            if not above:
                below, file, number = _node_frames(lines, i + 1)
            stack = "\n".join([*above, text, *below])
            errors.append(LogError(at=at, type=kind, message=message.rstrip(" {"), file=file, line=number, stack=stack[:4000]))
            continue
        level = _ERROR_LEVEL.search(text)
        # "ERROR request failed" followed by a traceback is one error, counted at its last line
        followed = i + 1 < len(lines) and lines[i + 1][1].startswith("Traceback (")
        if level and level[1] and not followed:
            errors.append(LogError(at=at, message=level[1].strip(), stack=text[:4000]))
    return errors


def is_missing_setting(error: LogError | None) -> bool:
    return bool(error and _MISSING_SETTING.search(f"{error.type}: {error.message}"))
