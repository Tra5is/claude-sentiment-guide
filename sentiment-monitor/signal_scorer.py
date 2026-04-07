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
  recency_turn_min           — turn strictly above which recency formula applies
  recency_formula            — currently only "three_halves_int" = (d*3+1)//2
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
                groups[key] = groups.get(key, 0) + 1
        return sum(1 for c in groups.values() if c >= min_group)
    if kind == "error_count":
        return sum(1 for tr in turn_obj["tool_results"] if tr.get("is_error"))
    if kind == "work_tool_count_threshold":
        excluded = set(rule.get("exclude_tools", []))
        threshold = int(rule["threshold"])
        count = sum(1 for tu in turn_obj["tool_uses"] if tu.get("name") not in excluded)
        return 1 if count > threshold else 0
    raise ValueError(f"unknown transcript_rule kind: {kind!r}")


# ============================================================
# Main scoring
# ============================================================

def _apply_modifiers(delta: int, turn: int, modifiers: dict) -> tuple[int, str | None]:
    if delta <= 0:
        return delta, None
    early_max = int(modifiers.get("early_failure_turn_max", 4))
    early_mult = int(modifiers.get("early_failure_multiplier", 2))
    recency_min = int(modifiers.get("recency_turn_min", 15))
    if turn <= early_max:
        return delta * early_mult, "early_failure"
    if turn > recency_min:
        # (d*3 + 1) // 2 — matches bash integer arithmetic
        return (delta * 3 + 1) // 2, "recency"
    return delta, None


def score_text(
    *,
    text: str,
    config_path: str | Path,
    turn: int,
    role: str = "user",
    transcript_path: str | Path | None = None,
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
    for rule in rules:
        rtype = rule["type"]
        if rtype == "word_list":
            count, sample = _eval_word_list(rule, text)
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

    # ---- Transcript rules ----
    if transcript_rules and transcript_path:
        turn_obj = _load_transcript(transcript_path)
        for rule in transcript_rules:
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

    try:
        result = score_text(
            text=text,
            config_path=args.config,
            turn=turn,
            role=role,
            transcript_path=transcript_path,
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
