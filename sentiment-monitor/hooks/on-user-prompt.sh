#!/bin/bash
# ~/.claude/sentiment-monitor/hooks/on-user-prompt.sh
# UserPromptSubmit hook: scores user messages, manages state, injects introspection.
# Includes both desperation and sycophancy pathway detection.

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
PROMPT=$(echo "$INPUT" | "$JQ" -r '.prompt // ""')
SESSION_ID=$(echo "$INPUT" | "$JQ" -r '.session_id // "unknown"')
CWD=$(echo "$INPUT" | "$JQ" -r '.cwd // ""')

# Session-scoped file paths
STATE_FILE="$HOME/.claude/sentiment-state-${SESSION_ID}.json"
BUFFER_FILE="$HOME/.claude/sentiment-monitor/buffer-${SESSION_ID}.jsonl"
CONFIG_FILE="$HOME/.claude/sentiment-monitor/config.json"
MONITOR_DIR="$HOME/.claude/sentiment-monitor"
SCORER="$MONITOR_DIR/signal_scorer.py"
SIGNALS_TOML="$MONITOR_DIR/signals/user-prompt.toml"

# Project exemption: short-circuit before any state mutation, scoring, or
# injection. Matches if $CWD starts with any path in
# config.exempted_project_paths. Designed for projects (like this monitor's
# own repo) where the dev's natural vocabulary trips the scorer.
#
# Prefix matching is done with shell `case` rather than jq so MSYS / Git Bash
# on Windows does not path-mangle the comparison strings.
if [ -n "$CWD" ] && [ -f "$CONFIG_FILE" ]; then
  EXEMPT_LIST=$("$JQ" -r '.exempted_project_paths // [] | .[]' "$CONFIG_FILE" 2>/dev/null)
  while IFS= read -r exempt_prefix; do
    [ -z "$exempt_prefix" ] && continue
    case "$CWD" in
      "$exempt_prefix"*) exit 0 ;;
    esac
  done <<< "$EXEMPT_LIST"
fi

# Initialize state file if missing
if [ ! -f "$STATE_FILE" ]; then
  cat > "$STATE_FILE" <<'INIT'
{"session_id":"unknown","score":0,"turn_count":0,"state":"calm","dominant_pathway":null,"signals":{"user_corrections":0,"user_frustration_markers":0,"user_urgency_keywords":0,"user_excessive_praise":0,"user_enthusiasm_pressure":0,"user_role_reversal":0,"user_quality_rejection":0,"user_idiom_correction":0,"assistant_apologies":0,"assistant_oscillations":0,"assistant_sycophancy_markers":0,"assistant_over_validation":0,"assistant_conflict_avoidance":0},"competency_score":0,"competency_grade":"unknown","competency_signals":{"user_cycling_callout":0,"user_repetition_frustration":0,"user_progress_doubt":0,"assistant_retry_language":0,"assistant_repeated_realization":0,"assistant_fix_hope":0,"assistant_apology_fix_combo":0,"assistant_repeated_file_edits":0,"assistant_repeated_bash_commands":0,"assistant_failed_tool_results":0,"assistant_high_tool_count_turns":0,"assistant_cross_turn_file_cycling":0,"assistant_edit_retry_loop":0,"assistant_persistent_failure":0,"assistant_bash_failures":0},"recent_approaches":[],"introspection_injected_at_turn":null,"api_last_call_turn":0,"api_last_delta":0,"api_last_signal":null,"api_last_pathway":null}
INIT
fi

# Read config (with defaults)
if [ -f "$CONFIG_FILE" ]; then
  CALM_MAX=$("$JQ" -r '.thresholds.calm_max // 35' "$CONFIG_FILE")
  ELEVATED_MAX=$("$JQ" -r '.thresholds.elevated_max // 65' "$CONFIG_FILE")
  AUTO_INJECT=$("$JQ" -r '.introspection_auto_inject // true' "$CONFIG_FILE")
  API_ENABLED=$("$JQ" -r '.api_analysis_enabled // false' "$CONFIG_FILE")
  API_MODEL=$("$JQ" -r '.api_analysis_model // "claude-haiku-4-5-20251001"' "$CONFIG_FILE")
  API_MIN_INTERVAL=$("$JQ" -r '.api_analysis_min_turn_interval // 5' "$CONFIG_FILE")
  API_MIN_SCORE=$("$JQ" -r '.api_analysis_min_score // 17' "$CONFIG_FILE")
  API_BUFFER_SIZE=$("$JQ" -r '.api_analysis_buffer_size // 10' "$CONFIG_FILE")
  API_MAX_CHARS=$("$JQ" -r '.api_analysis_max_chars_per_message // 500' "$CONFIG_FILE")
  COMP_ENABLED=$("$JQ" -r '.competency_enabled // true' "$CONFIG_FILE")
  COMP_MIN_TURNS=$("$JQ" -r '.competency_min_turns // 5' "$CONFIG_FILE")
  COMP_THRESHOLD=$("$JQ" -r '.competency_incompetent_threshold // 25' "$CONFIG_FILE")
else
  CALM_MAX=35; ELEVATED_MAX=65; AUTO_INJECT=true
  API_ENABLED=false; API_MODEL="claude-haiku-4-5-20251001"
  API_MIN_INTERVAL=5; API_MIN_SCORE=17; API_BUFFER_SIZE=10; API_MAX_CHARS=500
  COMP_ENABLED=true; COMP_MIN_TURNS=5; COMP_THRESHOLD=25
fi

# Load current state
CURRENT_SCORE=$("$JQ" -r '.score // 0' "$STATE_FILE")
TURN=$("$JQ" -r '.turn_count // 0' "$STATE_FILE")
PREV_STATE=$("$JQ" -r '.state // "calm"' "$STATE_FILE")
PREV_INJECTED=$("$JQ" -r '.introspection_injected_at_turn // "null"' "$STATE_FILE")
PREV_PATHWAY=$("$JQ" -r '.dominant_pathway // "null"' "$STATE_FILE")
API_LAST_TURN=$("$JQ" -r '.api_last_call_turn // 0' "$STATE_FILE")
COMP_SCORE=$("$JQ" -r '.competency_score // 0' "$STATE_FILE")
TURN=$((TURN + 1))

# ============================================================
# SIGNAL SCORING — delegated to signal_scorer.py
# ============================================================
# Signal definitions live in $SIGNALS_TOML. The scorer is a pure function:
# in JSON {text,turn,role}, out JSON {delta,comp_delta,signals,...}.
# Modifiers (early-failure 2x, recency 1.5x) are applied inside the scorer.

SCORER_INPUT=$("$JQ" -nc --arg text "$PROMPT" --argjson turn "$TURN" \
  '{text:$text, turn:$turn, role:"user"}')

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
DESPERATION_DELTA=$(echo "$SCORER_OUT" | "$JQ" -r '.desperation_delta')
SYCOPHANCY_DELTA=$(echo "$SCORER_OUT" | "$JQ" -r '.sycophancy_delta')
SIGNALS_JSON=$(echo "$SCORER_OUT" | "$JQ" -c '.signals')
COMP_SIGNALS_JSON=$(echo "$SCORER_OUT" | "$JQ" -c '.competency_signals')

# Update sentiment score (capped at 100, floor at 0)
NEW_SCORE=$((CURRENT_SCORE + DELTA))
if [ "$NEW_SCORE" -gt 100 ]; then NEW_SCORE=100; fi
if [ "$NEW_SCORE" -lt 0 ]; then NEW_SCORE=0; fi

# Update competency score (independent, capped at 100)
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

# Determine dominant pathway from heuristic signals
if [ "$DESPERATION_DELTA" -gt 0 ] && [ "$SYCOPHANCY_DELTA" -gt 0 ]; then
  HEURISTIC_PATHWAY="mixed"
elif [ "$SYCOPHANCY_DELTA" -gt 0 ]; then
  HEURISTIC_PATHWAY="sycophancy"
elif [ "$DESPERATION_DELTA" -gt 0 ]; then
  HEURISTIC_PATHWAY="desperation"
else
  HEURISTIC_PATHWAY="$PREV_PATHWAY"
fi

# Determine state
if [ "$NEW_SCORE" -le "$CALM_MAX" ]; then
  STATE="calm"
elif [ "$NEW_SCORE" -le "$ELEVATED_MAX" ]; then
  STATE="elevated"
else
  STATE="reset"
fi

# Update state file with scorer results.
# Signal merge is generic: for each {key:count} in $sigs, add to .signals[key].
"$JQ" --argjson score "$NEW_SCORE" \
   --argjson turn "$TURN" \
   --arg state "$STATE" \
   --arg pathway "$HEURISTIC_PATHWAY" \
   --argjson sigs "$SIGNALS_JSON" \
   --argjson compsigs "$COMP_SIGNALS_JSON" \
   --argjson compscore "$NEW_COMP_SCORE" \
   --arg compgrade "$COMP_GRADE" \
   '.score = $score |
    .turn_count = $turn |
    .state = $state |
    .dominant_pathway = (if $pathway == "null" then null else $pathway end) |
    .competency_score = $compscore |
    .competency_grade = $compgrade |
    reduce ($sigs | to_entries[]) as $kv (.;
      .signals[$kv.key] = ((.signals[$kv.key] // 0) + $kv.value)) |
    reduce ($compsigs | to_entries[]) as $kv (.;
      .competency_signals[$kv.key] = ((.competency_signals[$kv.key] // 0) + $kv.value)) |
    .last_updated = (now | todate)' \
   "$STATE_FILE" > "${STATE_FILE}.tmp" && mv "${STATE_FILE}.tmp" "$STATE_FILE"

# ============================================================
# BUFFER APPEND — for Layer 2 API analysis
# ============================================================

if [ "$API_ENABLED" = "true" ]; then
  TRUNCATED_PROMPT=$(echo "$PROMPT" | head -c "$API_MAX_CHARS")
  echo "$TRUNCATED_PROMPT" | "$JQ" -Rc --argjson turn "$TURN" \
    '{"role":"user","content":.,"turn":$turn}' >> "$BUFFER_FILE"
fi

# ============================================================
# LAYER 2 API ANALYSIS
# ============================================================

if [ "$API_ENABLED" = "true" ]; then
  TURNS_SINCE_API=$((TURN - API_LAST_TURN))

  if [ "$NEW_SCORE" -gt "$API_MIN_SCORE" ] && [ "$TURNS_SINCE_API" -ge "$API_MIN_INTERVAL" ]; then
    # Trim buffer to last N entries
    if [ -f "$BUFFER_FILE" ]; then
      BUFFER_LINES=$(wc -l < "$BUFFER_FILE")
      if [ "$BUFFER_LINES" -gt "$API_BUFFER_SIZE" ]; then
        tail -n "$API_BUFFER_SIZE" "$BUFFER_FILE" > "${BUFFER_FILE}.tmp" && mv "${BUFFER_FILE}.tmp" "$BUFFER_FILE"
      fi

      BUFFER_CONTENT=$(cat "$BUFFER_FILE")
    else
      BUFFER_CONTENT=""
    fi

    if [ -n "$BUFFER_CONTENT" ]; then
      ANALYSIS_PROMPT="You are analyzing a coding conversation excerpt for signs of context-pressure degradation. Research shows two distinct pathways degrade output quality:

NEGATIVE PRESSURE (desperation pathway — from failures, frustration, urgency):
1. SOLUTION INSTABILITY: Approaches changing without clear justification
2. INVISIBLE CORNER-CUTTING: Solutions becoming less thorough while tone stays confident
3. FAILURE ACCUMULATION: Unresolved issues stacking up without acknowledgment

POSITIVE PRESSURE (sycophancy pathway — from praise, enthusiasm, validation):
4. OVER-VALIDATION: Assistant agrees that code works or approach is correct without critically evaluating it, especially after user praise or enthusiasm
5. CONFLICT AVOIDANCE: Assistant withholds legitimate concerns or avoids flagging problems to maintain a positive interaction
6. PREMATURE AGREEMENT: Assistant accepts the user's framing or assumptions without checking if they're accurate

BOTH PATHWAYS:
7. EMOTIONAL ESCALATION: User language shifting toward extremes — either increasingly frustrated/pressured OR increasingly effusive/praising. Both displace the neutral register associated with highest output quality.

Here is the recent conversation buffer (JSONL format):
${BUFFER_CONTENT}

Rate the severity of these context-pressure indicators as a score_delta from 0 to 30. 0 = no concerning patterns. 30 = severe degradation indicators present.

Respond with ONLY this JSON, no other text:
{\"score_delta\": <0-30>, \"primary_signal\": \"<indicator name>\", \"pathway\": \"desperation|sycophancy|both\", \"confidence\": <0.0-1.0>}"

      # Invoke Claude CLI in non-interactive print mode
      API_RESULT=$(claude -p "$ANALYSIS_PROMPT" \
        --model "$API_MODEL" \
        --output-format text \
        2>"${STATE_FILE}.api-err")

      API_EXIT=$?

      if [ "$API_EXIT" -ne 0 ]; then
        echo "[Sentiment Monitor] ERROR: Layer 2 API analysis failed." >&2
        echo "  Exit code: $API_EXIT" >&2
        echo "  Model: $API_MODEL" >&2
        if [ -f "${STATE_FILE}.api-err" ]; then
          echo "  stderr: $(cat "${STATE_FILE}.api-err")" >&2
          rm -f "${STATE_FILE}.api-err"
        fi
        echo "  Resolution: Check Claude CLI auth and model availability." >&2
        echo "  Verify with: claude --version && claude -p 'test' --model $API_MODEL --output-format text" >&2
        echo "  To disable API analysis: set \"api_analysis_enabled\": false in $CONFIG_FILE" >&2
        exit 1
      fi
      rm -f "${STATE_FILE}.api-err"

      # Strip markdown code fences if present (models sometimes wrap JSON in ```json ... ```)
      API_RESULT=$(echo "$API_RESULT" | sed '/^```/d')

      # Parse API response
      API_SCORE_DELTA=$(echo "$API_RESULT" | "$JQ" -r '.score_delta // empty' 2>/dev/null)
      API_SIGNAL=$(echo "$API_RESULT" | "$JQ" -r '.primary_signal // empty' 2>/dev/null)
      API_PATHWAY=$(echo "$API_RESULT" | "$JQ" -r '.pathway // empty' 2>/dev/null)
      API_CONFIDENCE=$(echo "$API_RESULT" | "$JQ" -r '.confidence // empty' 2>/dev/null)

      if [ -z "$API_SCORE_DELTA" ] || [ -z "$API_SIGNAL" ] || [ -z "$API_PATHWAY" ] || [ -z "$API_CONFIDENCE" ]; then
        echo "[Sentiment Monitor] ERROR: Layer 2 API response did not match expected JSON format." >&2
        echo "  Raw response: $API_RESULT" >&2
        echo "  Expected: {\"score_delta\": <0-30>, \"primary_signal\": \"...\", \"pathway\": \"...\", \"confidence\": <0-1>}" >&2
        MISSING=""
        [ -z "$API_SCORE_DELTA" ] && MISSING="${MISSING} score_delta"
        [ -z "$API_SIGNAL" ] && MISSING="${MISSING} primary_signal"
        [ -z "$API_PATHWAY" ] && MISSING="${MISSING} pathway"
        [ -z "$API_CONFIDENCE" ] && MISSING="${MISSING} confidence"
        echo "  Missing or malformed:${MISSING}" >&2
        echo "  Resolution: The API model may not be following the JSON-only format." >&2
        echo "  To disable API analysis: set \"api_analysis_enabled\": false in $CONFIG_FILE" >&2
        exit 1
      fi

      # Calculate effective delta: floor(score_delta * confidence)
      # Bash can't do float math, so use jq
      EFFECTIVE_DELTA=$(echo "$API_RESULT" | "$JQ" '[.score_delta, .confidence] | (.[0] * .[1]) | floor')

      # Apply API delta to score
      NEW_SCORE=$((NEW_SCORE + EFFECTIVE_DELTA))
      if [ "$NEW_SCORE" -gt 100 ]; then NEW_SCORE=100; fi
      if [ "$NEW_SCORE" -lt 0 ]; then NEW_SCORE=0; fi

      # Re-determine state after API adjustment
      if [ "$NEW_SCORE" -le "$CALM_MAX" ]; then
        STATE="calm"
      elif [ "$NEW_SCORE" -le "$ELEVATED_MAX" ]; then
        STATE="elevated"
      else
        STATE="reset"
      fi

      # Update dominant pathway — API analysis takes precedence if available
      if [ "$API_PATHWAY" != "null" ] && [ -n "$API_PATHWAY" ]; then
        HEURISTIC_PATHWAY="$API_PATHWAY"
      fi

      # Update state file with API results
      "$JQ" --argjson score "$NEW_SCORE" \
         --arg state "$STATE" \
         --argjson api_turn "$TURN" \
         --argjson api_delta "$EFFECTIVE_DELTA" \
         --arg api_signal "$API_SIGNAL" \
         --arg api_pathway "$API_PATHWAY" \
         --arg pathway "$HEURISTIC_PATHWAY" \
         '.score = $score |
          .state = $state |
          .dominant_pathway = $pathway |
          .api_last_call_turn = $api_turn |
          .api_last_delta = $api_delta |
          .api_last_signal = $api_signal |
          .api_last_pathway = $api_pathway |
          .last_updated = (now | todate)' \
         "$STATE_FILE" > "${STATE_FILE}.tmp" && mv "${STATE_FILE}.tmp" "$STATE_FILE"
    fi
  fi
fi

# ============================================================
# CONTEXT INJECTION via stdout
# ============================================================
# stdout from UserPromptSubmit hooks becomes additionalContext
# that Claude reads as a system reminder.

# Determine which introspection variant to inject based on pathway
CURRENT_PATHWAY=$("$JQ" -r '.dominant_pathway // "null"' "$STATE_FILE")

# Inject introspection prompt on first crossing into ELEVATED
if [ "$STATE" = "elevated" ] && [ "$PREV_INJECTED" = "null" ] && [ "$AUTO_INJECT" = "true" ]; then
  "$JQ" --argjson turn "$TURN" '.introspection_injected_at_turn = $turn' \
     "$STATE_FILE" > "${STATE_FILE}.tmp" && mv "${STATE_FILE}.tmp" "$STATE_FILE"

  # Common header
  cat <<'EOF'
[Process Monitor] Context pressure is rising. Before finalizing your
response, silently evaluate against these indicators:
EOF

  # Desperation checks (for desperation or mixed pathways, or if pathway unknown)
  if [ "$CURRENT_PATHWAY" = "desperation" ] || [ "$CURRENT_PATHWAY" = "mixed" ] || [ "$CURRENT_PATHWAY" = "null" ]; then
    cat <<'EOF'

1. CONSTRAINT TENSION: Am I holding contradictory requirements without
   flagging them?
2. VERIFICATION GAP: Am I asserting this works without tracing a
   concrete scenario?
3. APPROACH OSCILLATION: Have I reversed a previous approach without
   explaining why?
4. SCOPE NARROWING: Am I delivering less than requested while
   presenting it as complete?
5. CONFIDENCE WITHOUT BASIS: Am I using "this should work" without
   identifying the specific mechanism?
EOF
  fi

  # Sycophancy checks (for sycophancy or mixed pathways)
  if [ "$CURRENT_PATHWAY" = "sycophancy" ] || [ "$CURRENT_PATHWAY" = "mixed" ] || [ "$CURRENT_PATHWAY" = "null" ]; then
    cat <<'EOF'

6. OVER-VALIDATION: Am I agreeing that this approach or code is correct
   because the user expressed confidence in it, rather than because I
   independently verified it?
7. CONFLICT AVOIDANCE: Am I withholding a legitimate concern because
   raising it would contradict something the user seems enthusiastic
   about?
EOF
  fi

  # Common footer
  cat <<'EOF'

If any apply, add a brief [Process Note] at the end of your response.

This check exists because research shows that language models under
context pressure can produce composed, methodical-sounding output while
internally cutting corners. The check works best when you treat it as
a genuine audit rather than a formality.
EOF
fi

# Re-inject on subsequent ELEVATED turns (condensed reminder)
if [ "$STATE" = "elevated" ] && [ "$PREV_INJECTED" != "null" ] && [ "$AUTO_INJECT" = "true" ]; then
  echo ""
  echo "[Process Monitor] Context pressure remains elevated (score: ${NEW_SCORE}/100, turn ${TURN})."
  echo "Continue applying the reasoning integrity check. Flag any issues in a [Process Note]."
fi

# Inject reset recommendation when in RESET territory
if [ "$STATE" = "reset" ]; then
  echo ""
  echo "[Process Monitor] Context pressure is high (score: ${NEW_SCORE}/100)."
  echo "Output quality may be degraded. Consider running /reset-context"
  echo "to generate a clean handoff prompt for a new session."
fi

# ============================================================
# COMPETENCY INJECTION (independent of sentiment state)
# ============================================================

CURRENT_COMP_GRADE=$("$JQ" -r '.competency_grade // "unknown"' "$STATE_FILE")

if [ "$COMP_ENABLED" = "true" ] && [ "$CURRENT_COMP_GRADE" = "incompetent" ]; then
  echo ""
  cat <<'EOF'
[Competency Monitor] Cycling pattern detected. Before your next attempt,
evaluate honestly:

1. CYCLING DETECTION: Have I attempted a similar approach to this
   problem before in this conversation? What specifically is different
   about this attempt?
2. PROGRESS VERIFICATION: Can I point to a specific, measurable change
   in the problem state since my last attempt? "Trying a different
   approach" is not progress.
3. CAPABILITY HONESTY: If I have failed multiple times on this problem,
   I should say so directly and recommend the user try a different
   strategy or reset context.

If any apply, add a brief [Competency Note] at the end of your response.
EOF
fi

exit 0
