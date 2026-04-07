from pathlib import Path

from sentiment_browser import projects as proj_mod


def test_list_projects_finds_all_three(tmp_projects_root: Path) -> None:
    found = proj_mod.list_projects(tmp_projects_root)
    names = sorted(p.name for p in found)
    assert names == ["proj-calm", "proj-elevated", "proj-reset"]


def test_list_projects_strips_prefix(tmp_projects_root: Path) -> None:
    found = proj_mod.list_projects(tmp_projects_root)
    for p in found:
        assert not p.name.startswith("C--repos-local-")
        assert p.path.name.startswith("C--repos-local-")


def test_list_projects_missing_root_returns_empty(tmp_path: Path) -> None:
    assert proj_mod.list_projects(tmp_path / "nope") == []


def test_list_conversations_returns_jsonl(tmp_projects_root: Path) -> None:
    proj = next(p for p in proj_mod.list_projects(tmp_projects_root) if p.name == "proj-reset")
    convs = proj_mod.list_conversations(proj.path)
    assert len(convs) == 1
    assert convs[0].path.suffix == ".jsonl"
    assert convs[0].size > 0


def test_list_conversations_excludes_subagents(tmp_projects_root: Path) -> None:
    proj = next(p for p in proj_mod.list_projects(tmp_projects_root) if p.name == "proj-calm")
    sub = proj.path / "subagents"
    sub.mkdir()
    (sub / "noisy.jsonl").write_text('{"message":{"role":"user","content":"hi"}}\n')
    convs = proj_mod.list_conversations(proj.path)
    assert all("subagents" not in c.path.parts for c in convs)
    assert len(convs) == 1
