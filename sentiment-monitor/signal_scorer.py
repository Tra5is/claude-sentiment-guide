"""
Signal scorer for sentiment-monitor hooks.

Single source of truth for sentiment/competency signal detection.
Both the bash hooks and sa.py call score_text() — bash via the CLI entry
point at the bottom, sa.py via direct import.

Configs are TOML files under sentiment-monitor/signals/ that describe
named rules. Supported rule types:

  word_list             — list of regex fragments; weight per non-overlapping match
  caps_ratio_threshold  — counts sentences whose words are >= caps_ratio uppercase
  punct_run             — counts non-overlapping matches of a punctuation regex
  compound              — fires once if all (op="and") or any (op="or") refs matched

Plus [[transcript_rule]] entries (only meaningful for the stop hook) operating
on parsed tool_uses / tool_results from the current turn:

  repeat_tool_input            — group_by(tool[field]) for tools in `tools`,
                                 count groups of size >= min_group_size
  error_count                  — count of tool_results where is_error == true
  work_tool_count_threshold    — fires once (count=1) if non-excluded tool_use
                                 count > threshold

Modifiers (per-config [modifiers] table):
  early_failure_turn_max     — turn at or below which delta is multiplied
  early_failure_multiplier   — integer multiplier
  ramp_start_turn            — turn at or above which graduated recency ramp applies
  ramp_rate                  — per-turn increment; multiplier = 1.0 + ramp_rate * (turn - ramp_start_turn + 1)
"""

from __future__ import annotations

import json
import re
import sys
import tomllib
from functools import lru_cache
from pathlib import Path
from typing import Any

# ============================================================
# Fuzzy command normalization
# ============================================================

_FLAG_RE = re.compile(r"(?:^|\s)(?:-[a-zA-Z]|--[a-zA-Z][a-zA-Z0-9_=-]*)(?=\s|$)")


def _normalize_bash_cmd(cmd: str) -> str:
    """Normalize a bash command string for fuzzy matching.

    Pipeline:
    1. Remove flag tokens (-x, --long, --key=val).
    2. Remove all whitespace.
    3. Normalize path separators (backslash -> forward slash).
    """
    normalized = _FLAG_RE.sub("", cmd)
    normalized = re.sub(r"\s+", "", normalized)
    normalized = normalized.replace("\\", "/")
    return normalized


# ============================================================
# Config loading
# ============================================================

def _mtime(p: Path) -> float:
    try:
        return p.stat().st_mtime
    except OSError:
        return 0.0


@lru_cache(maxsize=8)
def _load_compiled(path_str: str, _mtime_key: float) -> dict:
    """Load TOML and pre-compile rules. Cache key includes mtime so edits invalidate."""
    with open(path_str, "rb") as f:
        cfg = tomllib.load(f)

    rules = cfg.get("rule", [])
    transcript_rules = cfg.get("transcript_rule", [])
    modifiers = cfg.get("modifiers", {})

    compiled_rules = []
    by_name = {}
    for r in rules:
        cr = _compile_rule(r)
        compiled_rules.append(cr)
        by_name[cr["name"]] = cr

    # Topological sort: compound rules must run after their refs.
    ordered = _topo_sort(compiled_rules, by_name)

    return {
        "rules": ordered,
        "transcript_rules": transcript_rules,
        "modifiers": modifiers,
    }


def load_config(path: str | Path) -> dict:
    p = Path(path)
    return _load_compiled(str(p), _mtime(p))


def load_turn_log(path: str | Path, window: int = 10) -> list[dict]:
    """Read the last `window` entries from a turn-log JSONL file."""
    entries: list[dict] = []
    try:
        with open(path, "r", encoding="utf-8", errors="replace") as f:
            for line in f:
                line = line.strip()
                if not line:
                    continue
                try:
                    entries.append(json.loads(line))
                except json.JSONDecodeError:
                    continue
    except OSError:
        return []
    return entries[-window:]


def _compile_rule(r: dict) -> dict:
    rtype = r.get("type")
    out: dict[str, Any] = {
        "name": r["name"],
        "type": rtype,
        "weight": int(r.get("weight", 0)),
        "target": r.get("target", "sentiment"),
        "pathway": r.get("pathway"),
        "state_key": r.get("state_key", r["name"]),
    }
    if rtype == "word_list":
        out["compiled_patterns"] = [
            (p, re.compile(p, re.IGNORECASE)) for p in r["patterns"]
        ]
    elif rtype == "caps_ratio_threshold":
        out["sentence_split"] = re.compile(r.get("sentence_split", r"[.!?\n]+"))
        out["min_sentence_chars"] = int(r.get("min_sentence_chars", 10))
        out["min_word_count"] = int(r.get("min_word_count", 3))
        out["min_caps_word_len"] = int(r.get("min_caps_word_len", 2))
        out["caps_ratio"] = float(r.get("caps_ratio", 0.6))
    elif rtype == "punct_run":
        out["compiled_pattern"] = re.compile(r["pattern"])
    elif rtype == "token_overlap":
        out["threshold"] = float(r.get("threshold", 0.5))
        out["seeds"] = list(r["seeds"])
    elif rtype == "compound":
        out["op"] = r.get("op", "and")
        out["refs"] = list(r["refs"])
    else:
        raise ValueError(f"Unknown rule type: {rtype!r} for rule {r.get('name')!r}")
    return out


def _topo_sort(rules: list[dict], by_name: dict[str, dict]) -> list[dict]:
    """Compound rules sorted after their refs; otherwise file order preserved."""
    ordered = []
    seen = set()

    def visit(rule):
        if rule["name"] in seen:
            return
        if rule["type"] == "compound":
            for ref in rule["refs"]:
                if ref not in by_name:
                    raise ValueError(f"compound rule {rule['name']!r} references unknown rule {ref!r}")
                visit(by_name[ref])
        seen.add(rule["name"])
        ordered.append(rule)

    for r in rules:
        visit(r)
    return ordered


# ============================================================
# Rule evaluators
# ============================================================

def _eval_word_list(rule: dict, text: str) -> tuple[int, str | None]:
    count = 0
    sample = None
    for raw, cre in rule["compiled_patterns"]:
        matches = cre.findall(text)
        if matches:
            if sample is None:
                m = matches[0]
                # findall may return tuple if pattern has groups
                if isinstance(m, tuple):
                    m = next((x for x in m if x), "")
                sample = m if isinstance(m, str) else None
            count += len(matches)
    return count, sample


def _eval_caps_ratio(rule: dict, text: str) -> tuple[int, str | None]:
    sentences = rule["sentence_split"].split(text)
    min_chars = rule["min_sentence_chars"]
    min_words = rule["min_word_count"]
    min_caps_len = rule["min_caps_word_len"]
    threshold = rule["caps_ratio"]
    count = 0
    for sent in sentences:
        s = sent.strip()
        if len(s) < min_chars:
            continue
        words = re.findall(r"[A-Za-z]+", s)
        if len(words) < min_words:
            continue
        caps_words = [w for w in words if w.isupper() and len(w) >= min_caps_len]
        if len(caps_words) / len(words) >= threshold:
            count += 1
    return count, None


def _eval_punct_run(rule: dict, text: str) -> tuple[int, str | None]:
    matches = rule["compiled_pattern"].findall(text)
    return len(matches), None


_STOPWORDS = frozenset(
    "a an the is am are was were be been being have has had do does did "
    "will would shall should may might can could must need dare ought "
    "i me my mine we us our ours you your yours he him his she her hers "
    "it its they them their theirs this that these those what which who "
    "whom whose when where why how all each every both few many much "
    "some any no not nor or and but if then else for of to in on at by "
    "with from up out off over under about into through during before "
    "after above below between so very just also still already too quite "
    "really very".split()
)

_SENTENCE_SPLIT_RE = re.compile(r"[.!?\n]+")


def _tokenize_for_overlap(text: str) -> set[str]:
    tokens = re.findall(r"[a-z]+", text.lower())
    return {t for t in tokens if t not in _STOPWORDS and len(t) > 1}


def _jaccard(a: set[str], b: set[str]) -> float:
    if not a or not b:
        return 0.0
    return len(a & b) / len(a | b)


def _eval_token_overlap(rule: dict, text: str, matched_sentences: set[int]) -> tuple[int, str | None]:
    threshold = float(rule.get("threshold", 0.5))
    seed_sets = [_tokenize_for_overlap(s) for s in rule["seeds"]]
    sentences = _SENTENCE_SPLIT_RE.split(text)
    count = 0
    for i, sent in enumerate(sentences):
        if i in matched_sentences:
            continue
        sent_tokens = _tokenize_for_overlap(sent)
        if len(sent_tokens) < 2:
            continue
        for seed_set in seed_sets:
            if _jaccard(sent_tokens, seed_set) >= threshold:
                count += 1
                break
    return count, None


def _eval_compound(rule: dict, results: dict[str, int]) -> tuple[int, str | None]:
    op = rule["op"]
    ref_counts = [results.get(name, 0) for name in rule["refs"]]
    if op == "and":
        fired = all(c > 0 for c in ref_counts)
    elif op == "or":
        fired = any(c > 0 for c in ref_counts)
    else:
        raise ValueError(f"unknown compound op: {op!r}")
    return (1 if fired else 0), None


# ============================================================
# Transcript evaluators
# ============================================================

def _slice_current_turn(entries: list[dict]) -> dict:
    """Find the index of the last user-text message; return tool_uses and
    tool_results from entries strictly after that index."""
    last_user = -1
    for i, e in enumerate(entries):
        if e.get("type") != "user":
            continue
        msg = e.get("message")
        if not isinstance(msg, dict):
            continue
        content = msg.get("content")
        if isinstance(content, str):
            last_user = i

    tool_uses = []
    tool_results = []
    for e in entries[last_user + 1:]:
        et = e.get("type")
        if et == "assistant":
            msg = e.get("message", {})
            content = msg.get("content") if isinstance(msg, dict) else None
            if isinstance(content, list):
                for block in content:
                    if isinstance(block, dict) and block.get("type") == "tool_use":
                        tool_uses.append({
                            "name": block.get("name"),
                            "input": block.get("input", {}),
                        })
        elif et == "user":
            msg = e.get("message")
            if isinstance(msg, list):
                for block in msg:
                    if isinstance(block, dict) and block.get("type") == "tool_result":
                        tool_results.append({"is_error": bool(block.get("is_error", False))})
    return {"tool_uses": tool_uses, "tool_results": tool_results}


def _load_transcript(path: str | Path) -> dict:
    entries = []
    try:
        with open(path, "r", encoding="utf-8", errors="replace") as f:
            for line in f:
                line = line.strip()
                if not line:
                    continue
                try:
                    entries.append(json.loads(line))
                except json.JSONDecodeError:
                    continue
    except OSError:
        return {"tool_uses": [], "tool_results": []}
    return _slice_current_turn(entries)


def _eval_transcript_rule(rule: dict, turn_obj: dict) -> int:
    kind = rule["kind"]
    if kind == "repeat_tool_input":
        tools = set(rule["tools"])
        field = rule["field"]
        min_group = int(rule["min_group_size"])
        normalize = bool(rule.get("normalize", False))
        groups: dict[Any, int] = {}
        for tu in turn_obj["tool_uses"]:
            if tu.get("name") in tools:
                key = tu.get("input", {}).get(field)
                if key is None:
                    continue
                # input may be unhashable (dict); coerce to JSON string
                if not isinstance(key, (str, int, float, bool)):
                    try:
                        key = json.dumps(key, sort_keys=True)
                    except TypeError:
                        continue
                if normalize and isinstance(key, str):
                    key = _normalize_bash_cmd(key)
                groups[key] = groups.get(key, 0) + 1
        return sum(1 for c in groups.values() if c >= min_group)
    if kind == "error_count":
        return sum(1 for tr in turn_obj["tool_results"] if tr.get("is_error"))
    if kind == "work_tool_count_threshold":
        excluded = set(rule.get("exclude_tools", []))
        threshold = int(rule["threshold"])
        count = sum(1 for tu in turn_obj["tool_uses"] if tu.get("name") not in excluded)
        return 1 if count > threshold else 0
    if kind == "exit_code_failure":
        # Count Bash failures in the current turn that are NEW (not already
        # seen in the turn log). This avoids stacking with error_count (which
        # already catches all is_error=true results) and with cross-turn
        # signals (which catch repeated failures across turns).
        #
        # Practically: this signal fires for the FIRST occurrence of a Bash
        # command failure. If the same command failed in a prior turn, the
        # cross-turn signal handles it instead.
        prior_failed_cmds: set[str] = set()
        turn_log = turn_obj.get("_turn_log", [])
        for entry in turn_log:
            for run in entry.get("bash_runs", []):
                if run.get("exit_code", 0) != 0:
                    prior_failed_cmds.add(_normalize_bash_cmd(run.get("command", "")))

        # Pair Bash tool_uses with their tool_results by position
        bash_indices: list[tuple[int, str]] = []
        tool_idx = 0
        for tu in turn_obj["tool_uses"]:
            if tu.get("name") == "Bash":
                bash_indices.append((tool_idx, _normalize_bash_cmd(tu.get("input", {}).get("command", ""))))
            tool_idx += 1

        count = 0
        for idx, cmd in bash_indices:
            if idx < len(turn_obj["tool_results"]):
                is_err = turn_obj["tool_results"][idx].get("is_error", False)
                if is_err and cmd not in prior_failed_cmds:
                    count += 1
        return count
    raise ValueError(f"unknown transcript_rule kind: {kind!r}")


# ============================================================
# Cross-turn evaluators
# ============================================================

def _eval_cross_turn_rule(rule: dict, turn_log: list[dict]) -> int:
    """Evaluate a cross-turn rule against the turn log. Returns signal count."""
    kind = rule.get("kind")

    if kind == "cross_turn_file_revisit":
        min_turns = int(rule.get("min_turns", 3))
        window = int(rule.get("window", 10))
        recent = turn_log[-window:]
        # Track per-file: count of consecutive revisit turns (no success reset).
        # A file revisit is only counted if there is no intervening turn where
        # all bash runs for that file exited 0 (success resets the counter).
        file_counts: dict[str, int] = {}
        for entry in recent:
            files = entry.get("files_modified", [])
            bash_runs = entry.get("bash_runs", [])
            seen_files_this_turn: set[str] = set()
            for f in files:
                seen_files_this_turn.add(f)
                # Check if all bash runs in this turn exited 0 (success resets)
                all_success = bash_runs and all(
                    int(br.get("exit_code", 1)) == 0 for br in bash_runs
                )
                if all_success:
                    file_counts[f] = 0
                else:
                    file_counts[f] = file_counts.get(f, 0) + 1
        return sum(1 for c in file_counts.values() if c >= min_turns)

    if kind == "cross_turn_edit_retry_loop":
        min_consecutive = int(rule.get("min_consecutive", 2))
        # For each file, find consecutive turns where it was modified AND had a
        # non-zero bash exit.
        file_streaks: dict[str, int] = {}
        file_max: dict[str, int] = {}
        for entry in turn_log:
            files = entry.get("files_modified", [])
            bash_runs = entry.get("bash_runs", [])
            has_failure = any(int(br.get("exit_code", 0)) != 0 for br in bash_runs)
            active_files: set[str] = set()
            if has_failure:
                for f in files:
                    active_files.add(f)
                    file_streaks[f] = file_streaks.get(f, 0) + 1
                    file_max[f] = max(file_max.get(f, 0), file_streaks[f])
            # Reset streaks for files not in this turn's active set
            for f in list(file_streaks):
                if f not in active_files:
                    file_streaks[f] = 0
        return 1 if any(v >= min_consecutive for v in file_max.values()) else 0

    if kind == "cross_turn_persistent_failure":
        min_turns = int(rule.get("min_turns", 2))
        # Group bash runs by normalized command string; count turns with non-zero exit.
        cmd_fail_turns: dict[str, int] = {}
        for entry in turn_log:
            bash_runs = entry.get("bash_runs", [])
            seen_cmds: set[str] = set()
            for br in bash_runs:
                cmd = _normalize_bash_cmd(br.get("command", ""))
                exit_code = int(br.get("exit_code", 0))
                if exit_code != 0 and cmd not in seen_cmds:
                    seen_cmds.add(cmd)
                    cmd_fail_turns[cmd] = cmd_fail_turns.get(cmd, 0) + 1
        return sum(1 for c in cmd_fail_turns.values() if c >= min_turns)

    raise ValueError(f"unknown cross-turn rule kind: {kind!r}")


# ============================================================
# Main scoring
# ============================================================

def _apply_modifiers(delta: int, turn: int, modifiers: dict) -> tuple[int, str | None]:
    if delta <= 0:
        return delta, None
    early_max = int(modifiers.get("early_failure_turn_max", 4))
    early_mult = int(modifiers.get("early_failure_multiplier", 2))
    ramp_start = int(modifiers.get("ramp_start_turn", 11))
    ramp_rate = float(modifiers.get("ramp_rate", 0.03))
    if turn <= early_max:
        return delta * early_mult, "early_failure"
    if turn >= ramp_start:
        multiplier = 1.0 + ramp_rate * (turn - (ramp_start - 1))
        result = int(delta * multiplier)
        result = max(result, delta)
        return result, f"recency({multiplier:.2f}x)"
    return delta, None


def score_text(
    *,
    text: str,
    config_path: str | Path,
    turn: int,
    role: str = "user",
    transcript_path: str | Path | None = None,
    turn_log_path: str | Path | None = None,
) -> dict:
    """
    Score `text` against the rules in `config_path` and return per-bucket
    deltas plus signal counts and trace strings.

    Returns:
      {
        "delta": int,                       # post-modifier sentiment delta
        "comp_delta": int,                  # post-modifier competency delta
        "desperation_delta": int,           # post-modifier
        "sycophancy_delta": int,            # post-modifier
        "signals":           {key: count},  # state field bumps for sentiment
        "competency_signals":{key: count},  # state field bumps for competency
        "trace": [str, ...],                # human-readable per-rule traces
        "comp_trace": [str, ...],
        "modifier_applied": str | None,
      }
    """
    cfg = load_config(config_path)
    rules = cfg["rules"]
    transcript_rules = cfg["transcript_rules"]
    modifiers = cfg["modifiers"]

    # Per-rule resolved match counts (used for compound refs)
    counts: dict[str, int] = {}

    sent_delta = 0
    comp_delta = 0
    desp_delta = 0
    syco_delta = 0

    signals: dict[str, int] = {}
    comp_signals: dict[str, int] = {}
    trace: list[str] = []
    comp_trace: list[str] = []

    def emit(rule, count, sample):
        nonlocal sent_delta, comp_delta, desp_delta, syco_delta
        if count <= 0:
            return
        weight = rule["weight"]
        points = count * weight
        target = rule["target"]
        pathway = rule.get("pathway")
        if target == "competency":
            comp_delta += points
            label = rule["name"] if sample is None else f"{rule['name']}({sample})"
            comp_trace.append(f"{label}:+{points}")
            sk = rule["state_key"]
            if sk:
                comp_signals[sk] = comp_signals.get(sk, 0) + count
        else:
            sent_delta += points
            if pathway == "desperation":
                desp_delta += points
            elif pathway == "sycophancy":
                syco_delta += points
            label = rule["name"] if sample is None else f"{rule['name']}({sample})"
            trace.append(f"{label}:+{points}")
            sk = rule["state_key"]
            if sk:
                signals[sk] = signals.get(sk, 0) + count

    # ---- Text rules ----
    _word_list_matched: dict[str, set[int]] = {}

    for rule in rules:
        rtype = rule["type"]
        if rtype == "word_list":
            count, sample = _eval_word_list(rule, text)
            if count > 0:
                sk = rule["state_key"]
                if sk:
                    matched = _word_list_matched.setdefault(sk, set())
                    for j, sent in enumerate(_SENTENCE_SPLIT_RE.split(text)):
                        for _, cre in rule["compiled_patterns"]:
                            if cre.search(sent):
                                matched.add(j)
                                break
        elif rtype == "token_overlap":
            sk = rule["state_key"]
            matched_sents = _word_list_matched.get(sk, set())
            count, sample = _eval_token_overlap(rule, text, matched_sents)
        elif rtype == "caps_ratio_threshold":
            count, sample = _eval_caps_ratio(rule, text)
        elif rtype == "punct_run":
            count, sample = _eval_punct_run(rule, text)
        elif rtype == "compound":
            count, sample = _eval_compound(rule, counts)
        else:
            continue
        counts[rule["name"]] = count
        emit(rule, count, sample)

    # ---- Turn log (loaded early so transcript rules can access prior failures) ----
    turn_log: list[dict] = []
    if turn_log_path:
        turn_log = load_turn_log(turn_log_path)

    # ---- Transcript rules ----
    cross_turn_kinds = {"cross_turn_file_revisit", "cross_turn_edit_retry_loop", "cross_turn_persistent_failure"}
    if transcript_rules and transcript_path:
        turn_obj = _load_transcript(transcript_path)
        turn_obj["_turn_log"] = turn_log
        for rule in transcript_rules:
            if rule.get("kind") in cross_turn_kinds:
                continue
            count = _eval_transcript_rule(rule, turn_obj)
            if count <= 0:
                continue
            weight = int(rule["weight"])
            points = count * weight
            target = rule.get("target", "competency")
            sk = rule.get("state_key", rule["name"])
            if target == "competency":
                comp_delta += points
                comp_trace.append(f"{rule['name']}:+{points}")
                if sk:
                    comp_signals[sk] = comp_signals.get(sk, 0) + count
            else:
                sent_delta += points
                trace.append(f"{rule['name']}:+{points}")
                if sk:
                    signals[sk] = signals.get(sk, 0) + count

    if turn_log:
        for rule in transcript_rules:
            if rule.get("kind") not in cross_turn_kinds:
                continue
            count = _eval_cross_turn_rule(rule, turn_log)
            if count <= 0:
                continue
            weight = int(rule["weight"])
            points = count * weight
            target = rule.get("target", "competency")
            sk = rule.get("state_key", rule["name"])
            if target == "competency":
                comp_delta += points
                comp_trace.append(f"{rule['name']}:+{points}")
                if sk:
                    comp_signals[sk] = comp_signals.get(sk, 0) + count
            else:
                sent_delta += points
                trace.append(f"{rule['name']}:+{points}")
                if sk:
                    signals[sk] = signals.get(sk, 0) + count

    # ---- Modifiers ----
    sent_delta_post, mod_label = _apply_modifiers(sent_delta, turn, modifiers)
    comp_delta_post, _ = _apply_modifiers(comp_delta, turn, modifiers)
    desp_delta_post, _ = _apply_modifiers(desp_delta, turn, modifiers)
    syco_delta_post, _ = _apply_modifiers(syco_delta, turn, modifiers)

    return {
        "delta": sent_delta_post,
        "comp_delta": comp_delta_post,
        "desperation_delta": desp_delta_post,
        "sycophancy_delta": syco_delta_post,
        "signals": signals,
        "competency_signals": comp_signals,
        "trace": trace,
        "comp_trace": comp_trace,
        "modifier_applied": mod_label,
        "role": role,
    }


# ============================================================
# CLI entry point
# ============================================================

def _main() -> int:
    import argparse
    ap = argparse.ArgumentParser(description="Sentiment monitor signal scorer")
    ap.add_argument("--config", required=True, help="Path to a signals TOML file")
    args = ap.parse_args()

    raw = sys.stdin.read()
    if not raw.strip():
        sys.stderr.write("[signal_scorer] ERROR: empty stdin; expected JSON {text,turn,role,transcript_path?}\n")
        return 2
    try:
        payload = json.loads(raw)
    except json.JSONDecodeError as e:
        sys.stderr.write(f"[signal_scorer] ERROR: stdin is not valid JSON: {e}\n")
        return 2

    text = payload.get("text", "")
    turn = int(payload.get("turn", 0))
    role = payload.get("role", "user")
    transcript_path = payload.get("transcript_path") or None
    turn_log_path = payload.get("turn_log_path") or None

    try:
        result = score_text(
            text=text,
            config_path=args.config,
            turn=turn,
            role=role,
            transcript_path=transcript_path,
            turn_log_path=turn_log_path,
        )
    except FileNotFoundError as e:
        sys.stderr.write(f"[signal_scorer] ERROR: config file not found: {e}\n")
        return 1
    except Exception as e:
        sys.stderr.write(f"[signal_scorer] ERROR: scoring failed: {type(e).__name__}: {e}\n")
        return 1

    sys.stdout.write(json.dumps(result))
    return 0


if __name__ == "__main__":
    sys.exit(_main())
