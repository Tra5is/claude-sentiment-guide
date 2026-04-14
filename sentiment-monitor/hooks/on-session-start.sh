#!/bin/bash
# ~/.claude/sentiment-monitor/hooks/on-session-start.sh
# SessionStart hook: resets state for new sessions, preserves on resume.
# Cleans up old session files (>7 days).

# --- jq preamble ---
JQ=$(command -v jq 2>/dev/null || echo "$HOME/.claude/sentiment-monitor/bin/jq")
if ! "$JQ" --version >/dev/null 2>&1; then
  echo "[Sentiment Monitor] ERROR: jq not found." >&2
  echo "  Checked: $(command -v jq 2>/dev/null || echo 'not on PATH') and $HOME/.claude/sentiment-monitor/bin/jq" >&2
  echo "  Resolution: Run ~/.claude/sentiment-monitor/setup.sh to install jq" >&2
  exit 1
fi

# Read hook input from stdin
INPUT=$(cat)
SESSION_ID=$(echo "$INPUT" | "$JQ" -r '.session_id // "unknown"')
TRIGGER=$(echo "$INPUT" | "$JQ" -r '.trigger // "startup"')
CWD=$(echo "$INPUT" | "$JQ" -r '.cwd // ""')

# Session-scoped file paths
STATE_FILE="$HOME/.claude/sentiment-state-${SESSION_ID}.json"
BUFFER_FILE="$HOME/.claude/sentiment-monitor/buffer-${SESSION_ID}.jsonl"
CONFIG_FILE="$HOME/.claude/sentiment-monitor/config.json"

# Project exemption: skip even state init for exempted projects.
# See on-user-prompt.sh for rationale.
if [ -n "$CWD" ] && [ -f "$CONFIG_FILE" ]; then
  EXEMPT_LIST=$("$JQ" -r '.exempted_project_paths // [] | .[]' "$CONFIG_FILE" 2>/dev/null)
  while IFS= read -r exempt_prefix; do
    [ -z "$exempt_prefix" ] && continue
    case "$CWD" in
      "$exempt_prefix"*) exit 0 ;;
    esac
  done <<< "$EXEMPT_LIST"
fi

# On resume, preserve existing state
if [ "$TRIGGER" = "resume" ] && [ -f "$STATE_FILE" ]; then
  exit 0
fi

# Clean up old session files (>7 days)
find "$HOME/.claude" -name "sentiment-state-*.json" -mtime +7 -delete 2>/dev/null
find "$HOME/.claude/sentiment-monitor" -name "buffer-*.jsonl" -mtime +7 -delete 2>/dev/null
find "$HOME/.claude" -name "sentiment-turnlog-*.jsonl" -mtime +7 -delete 2>/dev/null

# Initialize state file for new session
cat > "$STATE_FILE" <<EOF
{
  "session_id": "$SESSION_ID",
  "score": 0,
  "turn_count": 0,
  "state": "calm",
  "dominant_pathway": null,
  "last_updated": "$(date -u +%Y-%m-%dT%H:%M:%SZ)",
  "signals": {
    "user_corrections": 0,
    "user_frustration_markers": 0,
    "user_urgency_keywords": 0,
    "user_excessive_praise": 0,
    "user_enthusiasm_pressure": 0,
    "user_role_reversal": 0,
    "user_quality_rejection": 0,
    "user_idiom_correction": 0,
    "assistant_apologies": 0,
    "assistant_oscillations": 0,
    "assistant_sycophancy_markers": 0,
    "assistant_over_validation": 0,
    "assistant_conflict_avoidance": 0
  },
  "competency_score": 0,
  "competency_grade": "unknown",
  "competency_signals": {
    "user_cycling_callout": 0,
    "user_repetition_frustration": 0,
    "user_progress_doubt": 0,
    "assistant_retry_language": 0,
    "assistant_repeated_realization": 0,
    "assistant_fix_hope": 0,
    "assistant_apology_fix_combo": 0,
    "assistant_repeated_file_edits": 0,
    "assistant_repeated_bash_commands": 0,
    "assistant_failed_tool_results": 0,
    "assistant_high_tool_count_turns": 0,
    "assistant_cross_turn_file_cycling": 0,
    "assistant_edit_retry_loop": 0,
    "assistant_persistent_failure": 0,
    "assistant_bash_failures": 0
  },
  "recent_approaches": [],
  "introspection_injected_at_turn": null,
  "api_last_call_turn": 0,
  "api_last_delta": 0,
  "api_last_signal": null,
  "api_last_pathway": null
}
EOF

# Initialize empty buffer file
> "$BUFFER_FILE"

exit 0
