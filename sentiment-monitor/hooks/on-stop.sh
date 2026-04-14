#!/bin/bash
# ~/.claude/sentiment-monitor/hooks/on-stop.sh
# Stop hook: scores assistant responses for degradation indicators.
# Includes reweighted sycophancy detection and buffer append.

# --- jq preamble ---
JQ=$(command -v jq 2>/dev/null || echo "$HOME/.claude/sentiment-monitor/bin/jq")
if ! "$JQ" --version >/dev/null 2>&1; then
  echo "[Sentiment Monitor] ERROR: jq not found." >&2
  echo "  Checked: $(command -v jq 2>/dev/null || echo 'not on PATH') and $HOME/.claude/sentiment-monitor/bin/jq" >&2
  echo "  Resolution: Run ~/.claude/sentiment-monitor/setup.sh to install jq" >&2
  exit 1
fi

# --- python preamble ---
PYTHON=$(command -v python3 2>/dev/null || command -v python 2>/dev/null || command -v py 2>/dev/null)
if [ -z "$PYTHON" ] || ! "$PYTHON" -c 'import sys; sys.exit(0 if sys.version_info >= (3,11) else 1)' 2>/dev/null; then
  echo "[Sentiment Monitor] ERROR: Python >= 3.11 not found." >&2
  echo "  signal_scorer.py requires the stdlib tomllib module (Python 3.11+)." >&2
  echo "  Resolution: Install Python 3.11 or later and ensure 'python3' / 'python' is on PATH." >&2
  exit 1
fi

# Read hook input from stdin
INPUT=$(cat)
SESSION_ID=$(echo "$INPUT" | "$JQ" -r '.session_id // "unknown"')
CWD=$(echo "$INPUT" | "$JQ" -r '.cwd // ""')

# Session-scoped file paths
STATE_FILE="$HOME/.claude/sentiment-state-${SESSION_ID}.json"
BUFFER_FILE="$HOME/.claude/sentiment-monitor/buffer-${SESSION_ID}.jsonl"
CONFIG_FILE="$HOME/.claude/sentiment-monitor/config.json"
MONITOR_DIR="$HOME/.claude/sentiment-monitor"
SCORER="$MONITOR_DIR/signal_scorer.py"
SIGNALS_TOML="$MONITOR_DIR/signals/stop.toml"
TURNLOG_FILE="$HOME/.claude/sentiment-turnlog-${SESSION_ID}.jsonl"

# Project exemption: see on-user-prompt.sh for rationale.
if [ -n "$CWD" ] && [ -f "$CONFIG_FILE" ]; then
  EXEMPT_LIST=$("$JQ" -r '.exempted_project_paths // [] | .[]' "$CONFIG_FILE" 2>/dev/null)
  while IFS= read -r exempt_prefix; do
    [ -z "$exempt_prefix" ] && continue
    case "$CWD" in
      "$exempt_prefix"*) exit 0 ;;
    esac
  done <<< "$EXEMPT_LIST"
fi

if [ ! -f "$STATE_FILE" ]; then
  echo "[Sentiment Monitor] ERROR: State file not found for session ${SESSION_ID}." >&2
  echo "  Expected: $STATE_FILE" >&2
  echo "  Resolution: Ensure the SessionStart hook ran successfully." >&2
  exit 1
fi

# Extract the assistant's response text (Stop hook provides .last_assistant_message)
RESPONSE=$(echo "$INPUT" | "$JQ" -r '.last_assistant_message // ""')
TRANSCRIPT_PATH=$(echo "$INPUT" | "$JQ" -r '.transcript_path // ""')

# If both response and transcript are unavailable, nothing to score
if { [ -z "$RESPONSE" ] || [ "$RESPONSE" = "null" ]; } && [ -z "$TRANSCRIPT_PATH" ]; then
  exit 0
fi
if [ "$RESPONSE" = "null" ]; then
  RESPONSE=""
fi

# Read config
if [ -f "$CONFIG_FILE" ]; then
  CALM_MAX=$("$JQ" -r '.thresholds.calm_max // 35' "$CONFIG_FILE")
  ELEVATED_MAX=$("$JQ" -r '.thresholds.elevated_max // 65' "$CONFIG_FILE")
  API_ENABLED=$("$JQ" -r '.api_analysis_enabled // false' "$CONFIG_FILE")
  API_MAX_CHARS=$("$JQ" -r '.api_analysis_max_chars_per_message // 500' "$CONFIG_FILE")
  COMP_ENABLED=$("$JQ" -r '.competency_enabled // true' "$CONFIG_FILE")
  COMP_MIN_TURNS=$("$JQ" -r '.competency_min_turns // 5' "$CONFIG_FILE")
  COMP_THRESHOLD=$("$JQ" -r '.competency_incompetent_threshold // 25' "$CONFIG_FILE")
else
  CALM_MAX=35; ELEVATED_MAX=65; API_ENABLED=false; API_MAX_CHARS=500
  COMP_ENABLED=true; COMP_MIN_TURNS=5; COMP_THRESHOLD=25
fi

# ============================================================
# SIGNAL SCORING — delegated to signal_scorer.py
# ============================================================
# Text rules run on $RESPONSE; transcript rules run on $TRANSCRIPT_PATH if set.
# Modifiers (early-failure 2x, recency 1.5x) are applied inside the scorer.

CURRENT_SCORE=$("$JQ" -r '.score // 0' "$STATE_FILE")
TURN=$("$JQ" -r '.turn_count // 0' "$STATE_FILE")
COMP_SCORE=$("$JQ" -r '.competency_score // 0' "$STATE_FILE")

SCORER_INPUT=$("$JQ" -nc \
  --arg text "$RESPONSE" \
  --argjson turn "$TURN" \
  --arg tpath "$TRANSCRIPT_PATH" \
  --arg tlpath "$TURNLOG_FILE" \
  '{text:$text, turn:$turn, role:"assistant", transcript_path:(if $tpath == "" then null else $tpath end), turn_log_path:(if $tlpath == "" then null else $tlpath end)}')

SCORER_OUT=$(echo "$SCORER_INPUT" | "$PYTHON" "$SCORER" --config "$SIGNALS_TOML" 2>"${STATE_FILE}.scorer-err")
SCORER_EXIT=$?

if [ "$SCORER_EXIT" -ne 0 ]; then
  echo "[Sentiment Monitor] ERROR: signal_scorer.py failed (exit $SCORER_EXIT)." >&2
  if [ -s "${STATE_FILE}.scorer-err" ]; then
    cat "${STATE_FILE}.scorer-err" >&2
  fi
  echo "  Scorer: $SCORER" >&2
  echo "  Config: $SIGNALS_TOML" >&2
  echo "  Resolution: Verify Python >= 3.11 and that the TOML file parses." >&2
  rm -f "${STATE_FILE}.scorer-err"
  exit 1
fi
rm -f "${STATE_FILE}.scorer-err"

DELTA=$(echo "$SCORER_OUT" | "$JQ" -r '.delta')
COMP_DELTA=$(echo "$SCORER_OUT" | "$JQ" -r '.comp_delta')
SIGNALS_JSON=$(echo "$SCORER_OUT" | "$JQ" -c '.signals')
COMP_SIGNALS_JSON=$(echo "$SCORER_OUT" | "$JQ" -c '.competency_signals')

# Update competency score
if [ "$COMP_ENABLED" = "true" ]; then
  NEW_COMP_SCORE=$((COMP_SCORE + COMP_DELTA))
  if [ "$NEW_COMP_SCORE" -gt 100 ]; then NEW_COMP_SCORE=100; fi
  if [ "$NEW_COMP_SCORE" -lt 0 ]; then NEW_COMP_SCORE=0; fi

  # Determine competency grade
  if [ "$NEW_COMP_SCORE" -ge "$COMP_THRESHOLD" ]; then
    COMP_GRADE="incompetent"
  elif [ "$TURN" -ge "$COMP_MIN_TURNS" ]; then
    COMP_GRADE="competent"
  else
    COMP_GRADE="unknown"
  fi
else
  NEW_COMP_SCORE=0
  COMP_GRADE="disabled"
fi

NEW_SCORE=$((CURRENT_SCORE + DELTA))
if [ "$NEW_SCORE" -gt 100 ]; then NEW_SCORE=100; fi
if [ "$NEW_SCORE" -lt 0 ]; then NEW_SCORE=0; fi

# Determine state
if [ "$NEW_SCORE" -le "$CALM_MAX" ]; then STATE="calm"
elif [ "$NEW_SCORE" -le "$ELEVATED_MAX" ]; then STATE="elevated"
else STATE="reset"; fi

# Update state file with scorer results.
# Signal merge is generic: for each {key:count} in $sigs, add to .signals[key].
"$JQ" --argjson score "$NEW_SCORE" \
   --arg state "$STATE" \
   --argjson sigs "$SIGNALS_JSON" \
   --argjson compsigs "$COMP_SIGNALS_JSON" \
   --argjson compscore "$NEW_COMP_SCORE" \
   --arg compgrade "$COMP_GRADE" \
   '.score = $score |
    .state = $state |
    .competency_score = $compscore |
    .competency_grade = $compgrade |
    reduce ($sigs | to_entries[]) as $kv (.;
      .signals[$kv.key] = ((.signals[$kv.key] // 0) + $kv.value)) |
    reduce ($compsigs | to_entries[]) as $kv (.;
      .competency_signals[$kv.key] = ((.competency_signals[$kv.key] // 0) + $kv.value)) |
    .last_updated = (now | todate)' \
   "$STATE_FILE" > "${STATE_FILE}.tmp" && mv "${STATE_FILE}.tmp" "$STATE_FILE"

# ============================================================
# TURN LOG — append structural summary for cross-turn analysis
# ============================================================

TURN=$("$JQ" -r '.turn_count // 0' "$STATE_FILE")

# Extract files modified from transcript (Edit/Write tool_use inputs)
FILES_MODIFIED="[]"
BASH_RUNS="[]"
TOOL_ERRORS=0

if [ -n "$TRANSCRIPT_PATH" ] && [ -f "$TRANSCRIPT_PATH" ]; then
  FILES_MODIFIED=$("$JQ" -s '
    [.[] | select(.type == "assistant") | .message.content // [] | .[]
     | select(.type == "tool_use" and (.name == "Edit" or .name == "Write"))
     | .input.file_path // empty] | unique' "$TRANSCRIPT_PATH" 2>/dev/null || echo "[]")

  BASH_RUNS=$("$JQ" -s '
    # Build a map of tool_use_id -> command for Bash calls
    [.[] | select(.type == "assistant") | .message.content // [] | .[]
     | select(.type == "tool_use" and .name == "Bash")
     | {id: .id, command: .input.command}] as $cmds |
    # Build a map of tool_use_id -> is_error for all tool_results
    [.[] | select(.type == "user") | .message // [] | .[]
     | select(.type == "tool_result")
     | {id: .tool_use_id, is_error: (.is_error // false)}]
     | map({(.id): .is_error}) | add // {} | . as $results |
    # Join by tool_use_id
    [$cmds[] | {command: .command, exit_code: (if $results[.id] then 1 else 0 end)}]
  ' "$TRANSCRIPT_PATH" 2>/dev/null || echo "[]")

  TOOL_ERRORS=$("$JQ" -s '
    [.[] | select(.type == "user") | .message // [] | .[]
     | select(.type == "tool_result" and .is_error == true)] | length
  ' "$TRANSCRIPT_PATH" 2>/dev/null || echo "0")
fi

"$JQ" -nc \
  --argjson turn "$TURN" \
  --argjson files "$FILES_MODIFIED" \
  --argjson bash_runs "$BASH_RUNS" \
  --argjson errors "$TOOL_ERRORS" \
  '{turn: $turn, files_modified: $files, bash_runs: $bash_runs, tool_error_count: $errors, timestamp: (now | todate)}' \
  >> "$TURNLOG_FILE"

# ============================================================
# BUFFER APPEND — for Layer 2 API analysis
# ============================================================

if [ "$API_ENABLED" = "true" ]; then
  TRUNCATED_RESPONSE=$(echo "$RESPONSE" | head -c "$API_MAX_CHARS")
  echo "$TRUNCATED_RESPONSE" | "$JQ" -Rc --argjson turn "$TURN" \
    '{"role":"assistant","content":.,"turn":$turn}' >> "$BUFFER_FILE"
fi

exit 0
