"""Discover Claude Code projects and their conversation files."""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

DEFAULT_ROOT = Path.home() / ".claude" / "projects"

# Claude Code rewrites the project's working directory into a directory name
# by replacing path separators and ":" with "-". On this Windows machine all
# repos live under C:\repos\local\, so the resulting project dirs all start
# with this prefix.
_DISPLAY_PREFIX = "C--repos-local-"


@dataclass(frozen=True)
class Project:
    name: str          # display name (prefix-stripped)
    path: Path         # absolute project directory


@dataclass(frozen=True)
class ConversationFile:
    cid: str           # conversation id (filename without .jsonl)
    path: Path         # absolute path to .jsonl
    mtime_ns: int
    size: int


def _display_name(dir_name: str) -> str:
    if dir_name.startswith(_DISPLAY_PREFIX):
        return dir_name[len(_DISPLAY_PREFIX):]
    return dir_name


def list_projects(root: Path | None = None) -> list[Project]:
    """Return all project directories under ``root`` (default: ~/.claude/projects)."""
    base = root if root is not None else DEFAULT_ROOT
    if not base.exists():
        return []
    out: list[Project] = []
    for entry in sorted(base.iterdir()):
        if not entry.is_dir():
            continue
        out.append(Project(name=_display_name(entry.name), path=entry))
    return out


def list_conversations(project_dir: Path) -> list[ConversationFile]:
    """Return main .jsonl conversations for a project, excluding subagents/."""
    if not project_dir.exists():
        return []
    out: list[ConversationFile] = []
    for jsonl in sorted(project_dir.rglob("*.jsonl")):
        # Skip subagent transcripts — they live in a `subagents/` subdir.
        if "subagents" in jsonl.parts:
            continue
        try:
            st = jsonl.stat()
        except OSError:
            continue
        out.append(
            ConversationFile(
                cid=jsonl.stem,
                path=jsonl,
                mtime_ns=st.st_mtime_ns,
                size=st.st_size,
            )
        )
    return out
