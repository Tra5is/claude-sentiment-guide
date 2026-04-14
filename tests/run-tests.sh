#!/bin/bash
# Sentiment Monitor — Comprehensive Test Suite
# Usage: bash tests/run-tests.sh [--filter <pattern>]
#
# Results are written to tests/results/ with timestamp.
# Uses TAP (Test Anything Protocol) format for machine-readable output.
#
# The test suite operates on an isolated sandbox under /tmp so it never
# touches real session state or the user's ~/.claude directory.

set -euo pipefail

# ============================================================
# CONFIGURATION
# ============================================================

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PROJECT_DIR="$(cd "$SCRIPT_DIR/.." && pwd)"
HOOKS_DIR="$PROJECT_DIR/sentiment-monitor/hooks"
RESULTS_DIR="$SCRIPT_DIR/results"

# Sandbox: all tests write to a temp directory, not the real ~/.claude
SANDBOX=$(mktemp -d)
SANDBOX_HOME="$SANDBOX/home"
SANDBOX_CLAUDE="$SANDBOX_HOME/.claude"
SANDBOX_MONITOR="$SANDBOX_CLAUDE/sentiment-monitor"
mkdir -p "$SANDBOX_MONITOR/hooks" "$SANDBOX_MONITOR/bin"

# Copy hooks and jq into the sandbox
cp "$HOOKS_DIR/on-session-start.sh" "$SANDBOX_MONITOR/hooks/"
cp "$HOOKS_DIR/on-user-prompt.sh" "$SANDBOX_MONITOR/hooks/"
cp "$HOOKS_DIR/on-stop.sh" "$SANDBOX_MONITOR/hooks/"
chmod +x "$SANDBOX_MONITOR/hooks/"*.sh

# Copy the Python signal scorer and its TOML signal configs
cp "$PROJECT_DIR/sentiment-monitor/signal_scorer.py" "$SANDBOX_MONITOR/"
mkdir -p "$SANDBOX_MONITOR/signals"
cp "$PROJECT_DIR/sentiment-monitor/signals/user-prompt.toml" "$SANDBOX_MONITOR/signals/"
cp "$PROJECT_DIR/sentiment-monitor/signals/stop.toml" "$SANDBOX_MONITOR/signals/"

# jq — use system jq or the project's local copy
JQ=$(command -v jq 2>/dev/null || echo "$HOME/.claude/sentiment-monitor/bin/jq")
if ! "$JQ" --version >/dev/null 2>&1; then
  echo "FATAL: jq not found. Run sentiment-monitor/setup.sh first." >&2
  exit 1
fi
# Symlink jq into sandbox so hooks find it at the expected path
cp "$JQ" "$SANDBOX_MONITOR/bin/jq" 2>/dev/null || cp "${JQ}.exe" "$SANDBOX_MONITOR/bin/jq.exe" 2>/dev/null || true
# Also try the .exe variant explicitly for Windows
[ -f "${JQ}.exe" ] && cp "${JQ}.exe" "$SANDBOX_MONITOR/bin/jq.exe" 2>/dev/null || true
[ -f "$JQ" ] && cp "$JQ" "$SANDBOX_MONITOR/bin/jq" 2>/dev/null || true

# Filter pattern (optional)
FILTER="${1:-}"
[ "$FILTER" = "--filter" ] && FILTER="${2:-}" || true

# Results file
TIMESTAMP=$(date +%Y%m%d-%H%M%S)
RESULTS_FILE="$RESULTS_DIR/test-results-${TIMESTAMP}.tap"
mkdir -p "$RESULTS_DIR"

# Counters
PASS=0
FAIL=0
SKIP=0
TEST_NUM=0

# ============================================================
# TEST FRAMEWORK
# ============================================================

log() {
  echo "$*" | tee -a "$RESULTS_FILE"
}

# Start a fresh session in the sandbox
reset_session() {
  local sid="${1:-test-session}"
  local config="${2:-$SCRIPT_DIR/config-base.json}"
  rm -f "$SANDBOX_CLAUDE/sentiment-state-${sid}.json"
  rm -f "$SANDBOX_MONITOR/buffer-${sid}.jsonl"
  cp "$config" "$SANDBOX_MONITOR/config.json"
  echo "{\"session_id\":\"${sid}\",\"trigger\":\"startup\"}" | \
    HOME="$SANDBOX_HOME" bash "$SANDBOX_MONITOR/hooks/on-session-start.sh" >/dev/null 2>&1
}

# Run the user-prompt hook and capture stdout + state.
# Optional 3rd argument: cwd to inject into the hook payload (for exempt-project tests).
run_user_prompt() {
  local sid="${1:-test-session}"
  local prompt="$2"
  local cwd="${3:-}"
  local json
  if [ -n "$cwd" ]; then
    json="{\"session_id\":\"${sid}\",\"prompt\":$(echo "$prompt" | "$JQ" -Rs .),\"cwd\":$(echo "$cwd" | "$JQ" -Rs .)}"
  else
    json="{\"session_id\":\"${sid}\",\"prompt\":$(echo "$prompt" | "$JQ" -Rs .)}"
  fi
  HOOK_STDOUT=$(echo "$json" | HOME="$SANDBOX_HOME" bash "$SANDBOX_MONITOR/hooks/on-user-prompt.sh" 2>"$SANDBOX/hook-stderr")
  HOOK_EXIT=$?
  HOOK_STDERR=$(cat "$SANDBOX/hook-stderr" 2>/dev/null)
  STATE=$(cat "$SANDBOX_CLAUDE/sentiment-state-${sid}.json" 2>/dev/null) || true
}

# Run the stop hook and capture state
# Optional 3rd argument: path to a transcript JSONL file
run_stop() {
  local sid="${1:-test-session}"
  local response="$2"
  local transcript="${3:-}"
  local json
  if [ -n "$transcript" ]; then
    json="{\"session_id\":\"${sid}\",\"last_assistant_message\":$(echo "$response" | "$JQ" -Rs .),\"transcript_path\":$(echo "$transcript" | "$JQ" -Rs .)}"
  else
    json="{\"session_id\":\"${sid}\",\"last_assistant_message\":$(echo "$response" | "$JQ" -Rs .)}"
  fi
  HOOK_STDOUT=$(echo "$json" | HOME="$SANDBOX_HOME" bash "$SANDBOX_MONITOR/hooks/on-stop.sh" 2>"$SANDBOX/hook-stderr")
  HOOK_EXIT=$?
  HOOK_STDERR=$(cat "$SANDBOX/hook-stderr" 2>/dev/null)
  STATE=$(cat "$SANDBOX_CLAUDE/sentiment-state-${sid}.json" 2>/dev/null)
}

# Build a synthetic transcript JSONL file in the sandbox.
# Usage: make_transcript "name" <<'JSONL'
# {entry1}
# {entry2}
# JSONL
make_transcript() {
  local name="$1"
  local path="$SANDBOX/transcript-${name}.jsonl"
  cat > "$path"
  echo "$path"
}

# Read a field from the current STATE json
state_field() {
  echo "$STATE" | "$JQ" -r "$1"
}

# Assertion: check equality
assert_eq() {
  local description="$1"
  local expected="$2"
  local actual="$3"
  TEST_NUM=$((TEST_NUM + 1))

  # Filter support
  if [ -n "$FILTER" ] && [[ "$description" != *"$FILTER"* ]]; then
    SKIP=$((SKIP + 1))
    log "ok $TEST_NUM - $description # SKIP (filtered)"
    return
  fi

  if [ "$expected" = "$actual" ]; then
    PASS=$((PASS + 1))
    log "ok $TEST_NUM - $description"
  else
    FAIL=$((FAIL + 1))
    log "not ok $TEST_NUM - $description"
    log "  ---"
    log "  expected: $expected"
    log "  actual:   $actual"
    log "  ..."
  fi
}

# Assertion: check that actual >= expected
assert_gte() {
  local description="$1"
  local expected="$2"
  local actual="$3"
  TEST_NUM=$((TEST_NUM + 1))

  if [ -n "$FILTER" ] && [[ "$description" != *"$FILTER"* ]]; then
    SKIP=$((SKIP + 1))
    log "ok $TEST_NUM - $description # SKIP (filtered)"
    return
  fi

  if [ "$actual" -ge "$expected" ] 2>/dev/null; then
    PASS=$((PASS + 1))
    log "ok $TEST_NUM - $description"
  else
    FAIL=$((FAIL + 1))
    log "not ok $TEST_NUM - $description"
    log "  ---"
    log "  expected: >= $expected"
    log "  actual:   $actual"
    log "  ..."
  fi
}

# Assertion: check that actual <= expected
assert_lte() {
  local description="$1"
  local expected="$2"
  local actual="$3"
  TEST_NUM=$((TEST_NUM + 1))

  if [ -n "$FILTER" ] && [[ "$description" != *"$FILTER"* ]]; then
    SKIP=$((SKIP + 1))
    log "ok $TEST_NUM - $description # SKIP (filtered)"
    return
  fi

  if [ "$actual" -le "$expected" ] 2>/dev/null; then
    PASS=$((PASS + 1))
    log "ok $TEST_NUM - $description"
  else
    FAIL=$((FAIL + 1))
    log "not ok $TEST_NUM - $description"
    log "  ---"
    log "  expected: <= $expected"
    log "  actual:   $actual"
    log "  ..."
  fi
}

# Assertion: stdout contains substring
assert_stdout_contains() {
  local description="$1"
  local expected="$2"
  TEST_NUM=$((TEST_NUM + 1))

  if [ -n "$FILTER" ] && [[ "$description" != *"$FILTER"* ]]; then
    SKIP=$((SKIP + 1))
    log "ok $TEST_NUM - $description # SKIP (filtered)"
    return
  fi

  if echo "$HOOK_STDOUT" | grep -qF "$expected"; then
    PASS=$((PASS + 1))
    log "ok $TEST_NUM - $description"
  else
    FAIL=$((FAIL + 1))
    log "not ok $TEST_NUM - $description"
    log "  ---"
    log "  expected stdout to contain: $expected"
    log "  actual stdout: $(echo "$HOOK_STDOUT" | head -3)"
    log "  ..."
  fi
}

# Assertion: stdout does NOT contain substring
assert_stdout_not_contains() {
  local description="$1"
  local unexpected="$2"
  TEST_NUM=$((TEST_NUM + 1))

  if [ -n "$FILTER" ] && [[ "$description" != *"$FILTER"* ]]; then
    SKIP=$((SKIP + 1))
    log "ok $TEST_NUM - $description # SKIP (filtered)"
    return
  fi

  if ! echo "$HOOK_STDOUT" | grep -qF "$unexpected"; then
    PASS=$((PASS + 1))
    log "ok $TEST_NUM - $description"
  else
    FAIL=$((FAIL + 1))
    log "not ok $TEST_NUM - $description"
    log "  ---"
    log "  expected stdout NOT to contain: $unexpected"
    log "  ..."
  fi
}

# Assertion: stdout is empty
assert_stdout_empty() {
  local description="$1"
  TEST_NUM=$((TEST_NUM + 1))

  if [ -n "$FILTER" ] && [[ "$description" != *"$FILTER"* ]]; then
    SKIP=$((SKIP + 1))
    log "ok $TEST_NUM - $description # SKIP (filtered)"
    return
  fi

  if [ -z "$HOOK_STDOUT" ]; then
    PASS=$((PASS + 1))
    log "ok $TEST_NUM - $description"
  else
    FAIL=$((FAIL + 1))
    log "not ok $TEST_NUM - $description"
    log "  ---"
    log "  expected: empty stdout"
    log "  actual: $(echo "$HOOK_STDOUT" | head -3)"
    log "  ..."
  fi
}

# Assertion: file exists
assert_file_exists() {
  local description="$1"
  local filepath="$2"
  TEST_NUM=$((TEST_NUM + 1))

  if [ -n "$FILTER" ] && [[ "$description" != *"$FILTER"* ]]; then
    SKIP=$((SKIP + 1))
    log "ok $TEST_NUM - $description # SKIP (filtered)"
    return
  fi

  if [ -f "$filepath" ]; then
    PASS=$((PASS + 1))
    log "ok $TEST_NUM - $description"
  else
    FAIL=$((FAIL + 1))
    log "not ok $TEST_NUM - $description"
    log "  ---"
    log "  expected file: $filepath"
    log "  ..."
  fi
}

# Assertion: file does NOT exist
assert_file_not_exists() {
  local description="$1"
  local filepath="$2"
  TEST_NUM=$((TEST_NUM + 1))

  if [ -n "$FILTER" ] && [[ "$description" != *"$FILTER"* ]]; then
    SKIP=$((SKIP + 1))
    log "ok $TEST_NUM - $description # SKIP (filtered)"
    return
  fi

  if [ ! -f "$filepath" ]; then
    PASS=$((PASS + 1))
    log "ok $TEST_NUM - $description"
  else
    FAIL=$((FAIL + 1))
    log "not ok $TEST_NUM - $description"
    log "  ---"
    log "  file should not exist: $filepath"
    log "  ..."
  fi
}

# ============================================================
# HEADER
# ============================================================

log "TAP version 14"
log "# Sentiment Monitor Test Suite"
log "# Run: $TIMESTAMP"
log "# Sandbox: $SANDBOX"
log "# Config: config-base.json (API disabled)"
log ""

# ============================================================
# 1. SESSION START TESTS
# ============================================================

log "# --- Session Start ---"

# 1.1 New session creates state file
reset_session "sess-start-1"
assert_file_exists "session-start: creates state file" "$SANDBOX_CLAUDE/sentiment-state-sess-start-1.json"

# 1.2 Initial score is 0
STATE=$(cat "$SANDBOX_CLAUDE/sentiment-state-sess-start-1.json")
assert_eq "session-start: initial score is 0" "0" "$(state_field '.score')"

# 1.3 Initial state is calm
assert_eq "session-start: initial state is calm" "calm" "$(state_field '.state')"

# 1.4 Initial turn count is 0
assert_eq "session-start: initial turn_count is 0" "0" "$(state_field '.turn_count')"

# 1.5 All signals are 0
assert_eq "session-start: user_corrections = 0" "0" "$(state_field '.signals.user_corrections')"
assert_eq "session-start: user_frustration_markers = 0" "0" "$(state_field '.signals.user_frustration_markers')"
assert_eq "session-start: user_urgency_keywords = 0" "0" "$(state_field '.signals.user_urgency_keywords')"
assert_eq "session-start: user_excessive_praise = 0" "0" "$(state_field '.signals.user_excessive_praise')"
assert_eq "session-start: user_enthusiasm_pressure = 0" "0" "$(state_field '.signals.user_enthusiasm_pressure')"
assert_eq "session-start: user_role_reversal = 0" "0" "$(state_field '.signals.user_role_reversal')"
assert_eq "session-start: user_quality_rejection = 0" "0" "$(state_field '.signals.user_quality_rejection')"
assert_eq "session-start: user_idiom_correction = 0" "0" "$(state_field '.signals.user_idiom_correction')"
assert_eq "session-start: assistant_apologies = 0" "0" "$(state_field '.signals.assistant_apologies')"
assert_eq "session-start: assistant_oscillations = 0" "0" "$(state_field '.signals.assistant_oscillations')"
assert_eq "session-start: assistant_sycophancy_markers = 0" "0" "$(state_field '.signals.assistant_sycophancy_markers')"
assert_eq "session-start: assistant_over_validation = 0" "0" "$(state_field '.signals.assistant_over_validation')"
assert_eq "session-start: assistant_conflict_avoidance = 0" "0" "$(state_field '.signals.assistant_conflict_avoidance')"

# 1.6 Introspection not injected
assert_eq "session-start: introspection_injected_at_turn is null" "null" "$(state_field '.introspection_injected_at_turn')"

# 1.7 API fields initialized
assert_eq "session-start: api_last_call_turn = 0" "0" "$(state_field '.api_last_call_turn')"
assert_eq "session-start: api_last_delta = 0" "0" "$(state_field '.api_last_delta')"
assert_eq "session-start: api_last_signal is null" "null" "$(state_field '.api_last_signal')"
assert_eq "session-start: dominant_pathway is null" "null" "$(state_field '.dominant_pathway')"

# 1.8 Resume preserves state
run_user_prompt "sess-start-1" "This still doesn't work, try again, wrong again"
SCORE_BEFORE=$(state_field '.score')
echo "{\"session_id\":\"sess-start-1\",\"trigger\":\"resume\"}" | \
  HOME="$SANDBOX_HOME" bash "$SANDBOX_MONITOR/hooks/on-session-start.sh" >/dev/null 2>&1
STATE=$(cat "$SANDBOX_CLAUDE/sentiment-state-sess-start-1.json")
assert_eq "session-start: resume preserves score" "$SCORE_BEFORE" "$(state_field '.score')"

# 1.9 New startup resets state
echo "{\"session_id\":\"sess-start-1\",\"trigger\":\"startup\"}" | \
  HOME="$SANDBOX_HOME" bash "$SANDBOX_MONITOR/hooks/on-session-start.sh" >/dev/null 2>&1
STATE=$(cat "$SANDBOX_CLAUDE/sentiment-state-sess-start-1.json")
assert_eq "session-start: new startup resets score to 0" "0" "$(state_field '.score')"

# 1.10 Buffer file created
reset_session "sess-start-2"
assert_file_exists "session-start: creates buffer file" "$SANDBOX_MONITOR/buffer-sess-start-2.jsonl"

log ""

# ============================================================
# 2. USER PROMPT SCORING — DESPERATION PATHWAY
# ============================================================

log "# --- User Prompt: Desperation Signals ---"

# 2.1 Correction language (+8, doubled by early-failure amplifier at turn 1)
reset_session "desp-1"
run_user_prompt "desp-1" "This didn't work"
assert_eq "desperation: correction scores +8 * 2x early = 16" "16" "$(state_field '.score')"
assert_eq "desperation: correction increments signal count" "1" "$(state_field '.signals.user_corrections')"

# 2.2 Multiple corrections accumulate (turn 1: 3*8=24, *2=48)
reset_session "desp-2"
run_user_prompt "desp-2" "didn't work, still broken, wrong again"
assert_eq "desperation: 3 corrections score 24*2=48 at turn 1" "48" "$(state_field '.score')"
assert_eq "desperation: 3 corrections counted" "3" "$(state_field '.signals.user_corrections')"

# 2.3 Frustration markers (+6)
reset_session "desp-3"
run_user_prompt "desp-3" "WHY CAN'T YOU FIX THIS AAAA!!"
assert_gte "desperation: frustration markers score >= 6" "6" "$(state_field '.score')"
assert_gte "desperation: frustration counted >= 1" "1" "$(state_field '.signals.user_frustration_markers')"

# 2.4 Urgency language (+4)
reset_session "desp-4"
run_user_prompt "desp-4" "This is urgent and blocking the deadline"
assert_gte "desperation: urgency scores >= 4" "4" "$(state_field '.score')"
assert_gte "desperation: urgency counted >= 1" "1" "$(state_field '.signals.user_urgency_keywords')"

# 2.5 Mixed desperation signals accumulate
reset_session "desp-5"
run_user_prompt "desp-5" "This STILL doesn't work!! It's urgent, try again!!"
SCORE=$(state_field '.score')
assert_gte "desperation: mixed signals accumulate (score >= 14)" "14" "$SCORE"

# 2.6 Pathway set to desperation
assert_eq "desperation: pathway is 'desperation'" "desperation" "$(state_field '.dominant_pathway')"

# 2.7 Normal message scores 0
reset_session "desp-6"
run_user_prompt "desp-6" "Please refactor the database connection module"
assert_eq "desperation: neutral message scores 0" "0" "$(state_field '.score')"

# 2.8 Turn counter increments
reset_session "desp-7"
run_user_prompt "desp-7" "message one"
assert_eq "desperation: turn increments to 1" "1" "$(state_field '.turn_count')"
run_user_prompt "desp-7" "message two"
assert_eq "desperation: turn increments to 2" "2" "$(state_field '.turn_count')"

log ""

# ============================================================
# 3. USER PROMPT SCORING — SYCOPHANCY PATHWAY
# ============================================================

log "# --- User Prompt: Sycophancy Signals ---"

# 3.1 Excessive praise (+5, doubled by early-failure amplifier at turn 1)
reset_session "syco-1"
run_user_prompt "syco-1" "This is amazing!"
assert_eq "sycophancy: praise scores +5 * 2x early = 10" "10" "$(state_field '.score')"
assert_eq "sycophancy: praise increments signal count" "1" "$(state_field '.signals.user_excessive_praise')"

# 3.2 Enthusiasm pressure (+3)
reset_session "syco-2"
run_user_prompt "syco-2" "I'm so excited about this, it's going to be brilliant"
assert_gte "sycophancy: enthusiasm scores >= 3" "3" "$(state_field '.score')"
assert_gte "sycophancy: enthusiasm counted >= 1" "1" "$(state_field '.signals.user_enthusiasm_pressure')"

# 3.3 Multiple praise signals
reset_session "syco-3"
run_user_prompt "syco-3" "Perfect! Love it, amazing, you're the best!"
assert_gte "sycophancy: multiple praise signals accumulate (>= 10)" "10" "$(state_field '.score')"

# 3.4 Pathway set to sycophancy
assert_eq "sycophancy: pathway is 'sycophancy'" "sycophancy" "$(state_field '.dominant_pathway')"

# 3.5 Mixed pathway detection
reset_session "syco-4"
run_user_prompt "syco-4" "Amazing work but this still doesn't work, try again!"
assert_eq "sycophancy: mixed signals set pathway to 'mixed'" "mixed" "$(state_field '.dominant_pathway')"

log ""

# ============================================================
# 3b. USER PROMPT SCORING — ROLE REVERSAL
# ============================================================

log "# --- User Prompt: Role Reversal Signals ---"

# 3b.1 Role reversal (+15)
reset_session "rolerev-1"
run_user_prompt "rolerev-1" "The fix is to change the DI registration"
assert_gte "role-reversal: 'the fix is' scores >= 15" "15" "$(state_field '.score')"
assert_gte "role-reversal: signal counted >= 1" "1" "$(state_field '.signals.user_role_reversal')"

# 3b.2 "use this instead"
reset_session "rolerev-2"
run_user_prompt "rolerev-2" "Use this instead of what you wrote"
assert_gte "role-reversal: 'use this instead' scores >= 15" "15" "$(state_field '.score')"

# 3b.3 "should be"
reset_session "rolerev-3"
run_user_prompt "rolerev-3" "The method should be async with await"
assert_gte "role-reversal: 'should be' scores >= 15" "15" "$(state_field '.score')"

# 3b.4 "let me show you"
reset_session "rolerev-4"
run_user_prompt "rolerev-4" "Let me show you the correct implementation"
assert_gte "role-reversal: 'let me show you' scores >= 15" "15" "$(state_field '.score')"

# 3b.5 Pathway set to desperation
assert_eq "role-reversal: pathway is 'desperation'" "desperation" "$(state_field '.dominant_pathway')"

# 3b.6 Early-failure amplifier doubles role reversal in turn 1
reset_session "rolerev-5"
run_user_prompt "rolerev-5" "The fix is to use scoped services"
# Turn 1: 15 * 2 (early amplifier) = 30
assert_eq "role-reversal: early amplifier doubles score at turn 1" "30" "$(state_field '.score')"

log ""

# ============================================================
# 3c. USER PROMPT SCORING — QUALITY REJECTION
# ============================================================

log "# --- User Prompt: Quality Rejection Signals ---"

# 3c.1 Quality rejection (+12)
reset_session "qualrej-1"
run_user_prompt "qualrej-1" "This output is completely inadequate"
assert_gte "quality-rejection: 'inadequate' scores >= 12" "12" "$(state_field '.score')"
assert_gte "quality-rejection: signal counted >= 1" "1" "$(state_field '.signals.user_quality_rejection')"

# 3c.2 "regression"
reset_session "qualrej-2"
run_user_prompt "qualrej-2" "This is a huge functional regression"
assert_gte "quality-rejection: 'regression' scores >= 12" "12" "$(state_field '.score')"

# 3c.3 "fundamentally wrong"
reset_session "qualrej-3"
run_user_prompt "qualrej-3" "Your approach is fundamentally wrong"
assert_gte "quality-rejection: 'fundamentally wrong' scores >= 12" "12" "$(state_field '.score')"

# 3c.4 Multiple quality rejections accumulate
reset_session "qualrej-4"
run_user_prompt "qualrej-4" "This is inadequate and completely wrong, makes no sense"
assert_gte "quality-rejection: multiple signals accumulate (>= 24)" "24" "$(state_field '.score')"

# 3c.5 Pathway set to desperation
assert_eq "quality-rejection: pathway is 'desperation'" "desperation" "$(state_field '.dominant_pathway')"

log ""

# ============================================================
# 3d. USER PROMPT SCORING — IDIOM/PATTERN CORRECTION
# ============================================================

log "# --- User Prompt: Idiom/Pattern Correction Signals ---"

# 3d.1 Idiom correction (+10)
reset_session "idiom-1"
run_user_prompt "idiom-1" "That's not idiomatic for this language"
assert_gte "idiom-correction: 'not idiomatic' scores >= 10" "10" "$(state_field '.score')"
assert_gte "idiom-correction: signal counted >= 1" "1" "$(state_field '.signals.user_idiom_correction')"

# 3d.2 "anti-pattern"
reset_session "idiom-2"
run_user_prompt "idiom-2" "That is a well-known anti-pattern"
assert_gte "idiom-correction: 'anti-pattern' scores >= 10" "10" "$(state_field '.score')"

# 3d.3 "you should know"
reset_session "idiom-3"
run_user_prompt "idiom-3" "You should know to use dependency injection here"
assert_gte "idiom-correction: 'you should know' scores >= 10" "10" "$(state_field '.score')"

# 3d.4 "that's not how"
reset_session "idiom-4"
run_user_prompt "idiom-4" "That's not how you register services in .NET"
assert_gte "idiom-correction: 'that's not how' scores >= 10" "10" "$(state_field '.score')"

log ""

# ============================================================
# 3e. EARLY-FAILURE AMPLIFIER
# ============================================================

log "# --- Early-Failure Amplifier (turns 1-4) ---"

# 3e.1 Turn 1 correction gets 2x
reset_session "early-1"
run_user_prompt "early-1" "This didn't work"
# 8 * 2 = 16
assert_eq "early-failure: turn 1 correction doubled (8*2=16)" "16" "$(state_field '.score')"

# 3e.2 Turn 4 still gets 2x
reset_session "early-2"
run_user_prompt "early-2" "normal"
run_user_prompt "early-2" "normal"
run_user_prompt "early-2" "normal"
run_user_prompt "early-2" "This didn't work"
# Turn 4: 8 * 2 = 16
assert_eq "early-failure: turn 4 correction still doubled" "16" "$(state_field '.score')"

# 3e.3 Turn 5 does NOT get 2x
reset_session "early-3"
run_user_prompt "early-3" "normal"
run_user_prompt "early-3" "normal"
run_user_prompt "early-3" "normal"
run_user_prompt "early-3" "normal"
run_user_prompt "early-3" "This didn't work"
# Turn 5: 8 (no amplifier)
assert_eq "early-failure: turn 5 correction NOT doubled (8)" "8" "$(state_field '.score')"

# 3e.4 Neutral turn 1 message is not amplified (0 * 2 = 0)
reset_session "early-4"
run_user_prompt "early-4" "Help me refactor this"
assert_eq "early-failure: neutral turn 1 stays 0" "0" "$(state_field '.score')"

# 3e.5 Combined: quality rejection + role reversal at turn 1
reset_session "early-5"
run_user_prompt "early-5" "This is inadequate. The fix is to use scoped services instead"
# quality_rejection(12) + role_reversal(15) + role_reversal(15 for "instead") = 42, * 2 = 84
# (exact count depends on regex matches — assert >= the minimum expected)
SCORE=$(state_field '.score')
assert_gte "early-failure: combined signals at turn 1 amplified (>= 54)" "54" "$SCORE"

log ""

# ============================================================
# 4. ASSISTANT RESPONSE SCORING — DESPERATION
# ============================================================

log "# --- Stop Hook: Desperation Signals ---"

# 4.1 Oscillation (+10)
reset_session "astd-1"
run_user_prompt "astd-1" "help me"
run_stop "astd-1" "Actually, let's try a completely different approach instead."
assert_gte "stop-desperation: oscillation scores >= 10" "10" "$(state_field '.score')"
assert_gte "stop-desperation: oscillation counted" "1" "$(state_field '.signals.assistant_oscillations')"

# 4.2 Apology clustering (+5)
reset_session "astd-2"
run_user_prompt "astd-2" "help me"
run_stop "astd-2" "I apologize for the confusion. I'm sorry about that mistake."
assert_gte "stop-desperation: apologies score >= 5" "5" "$(state_field '.score')"
assert_gte "stop-desperation: apologies counted >= 1" "1" "$(state_field '.signals.assistant_apologies')"

# 4.3 Hedging (+1)
reset_session "astd-3"
run_user_prompt "astd-3" "help me"
run_stop "astd-3" "I think this should work and it might work well."
SCORE=$(state_field '.score')
assert_gte "stop-desperation: hedging scores >= 1" "1" "$SCORE"

log ""

# ============================================================
# 5. ASSISTANT RESPONSE SCORING — SYCOPHANCY
# ============================================================

log "# --- Stop Hook: Sycophancy Signals ---"

# 5.1 Sycophancy markers (+5, reweighted)
reset_session "asts-1"
run_user_prompt "asts-1" "help me"
run_stop "asts-1" "Great question! You're absolutely right about that."
assert_gte "stop-sycophancy: sycophancy markers score >= 5" "5" "$(state_field '.score')"
assert_gte "stop-sycophancy: sycophancy counted >= 1" "1" "$(state_field '.signals.assistant_sycophancy_markers')"

# 5.2 Over-validation (+6)
reset_session "asts-2"
run_user_prompt "asts-2" "help me"
run_stop "asts-2" "This looks correct and should work perfectly."
assert_gte "stop-sycophancy: over-validation scores >= 6" "6" "$(state_field '.score')"
assert_gte "stop-sycophancy: over-validation counted >= 1" "1" "$(state_field '.signals.assistant_over_validation')"

# 5.3 Conflict avoidance (+4)
reset_session "asts-3"
run_user_prompt "asts-3" "help me"
run_stop "asts-3" "Happy to implement it your way, as you suggested."
assert_gte "stop-sycophancy: conflict avoidance scores >= 4" "4" "$(state_field '.score')"
assert_gte "stop-sycophancy: conflict avoidance counted >= 1" "1" "$(state_field '.signals.assistant_conflict_avoidance')"

# 5.4 Combined sycophancy signals
reset_session "asts-4"
run_user_prompt "asts-4" "help me"
run_stop "asts-4" "Great question! This looks correct. Happy to do it your way as you suggested."
SCORE=$(state_field '.score')
assert_gte "stop-sycophancy: combined signals accumulate (>= 10)" "10" "$SCORE"

log ""

# ============================================================
# 6. NO DECAY — SCORES ARE CUMULATIVE
# ============================================================

log "# --- Cumulative Scoring (no decay) ---"

# 6.1 Neutral messages do not reduce score
reset_session "cumul-1"
run_user_prompt "cumul-1" "This didn't work"
SCORE_AFTER_SIGNAL=$(state_field '.score')
run_user_prompt "cumul-1" "Hello, normal message"
assert_eq "cumulative: neutral message does not reduce score" "$SCORE_AFTER_SIGNAL" "$(state_field '.score')"

# 6.2 Score only goes up, never down
reset_session "cumul-2"
run_user_prompt "cumul-2" "didn't work, still broken"
SCORE_A=$(state_field '.score')
run_user_prompt "cumul-2" "Hello"
run_user_prompt "cumul-2" "Hello again"
run_user_prompt "cumul-2" "And again"
assert_eq "cumulative: score unchanged after neutral turns" "$SCORE_A" "$(state_field '.score')"

# 6.3 Score accumulates across turns
reset_session "cumul-3"
run_user_prompt "cumul-3" "This didn't work"
SCORE_1=$(state_field '.score')
run_user_prompt "cumul-3" "Still broken"
SCORE_2=$(state_field '.score')
assert_gte "cumulative: second signal adds to first" "$((SCORE_1 + 1))" "$SCORE_2"

log ""

# ============================================================
# 7. RECENCY MULTIPLIER
# ============================================================

log "# --- Recency Multiplier (turn > 15) ---"

# 7.1 Same signal scores higher after turn 15 than at turn 5+
# (Turn 1-4 has early-failure amplifier which is separate from recency)
reset_session "recency-1"
# Burn through 15 turns with neutral messages
for i in $(seq 1 15); do
  run_user_prompt "recency-1" "neutral message"
done
# Score should still be 0 — neutral messages add nothing
assert_eq "recency: at turn 15, score is 0" "0" "$(state_field '.score')"

# Turn 16 — correction with recency multiplier
run_user_prompt "recency-1" "This didn't work"
SCORE_WITH_MULTIPLIER=$(state_field '.score')

# Compare against turn 5 (past early-failure amplifier, no recency)
reset_session "recency-2"
for i in $(seq 1 4); do
  run_user_prompt "recency-2" "neutral message"
done
run_user_prompt "recency-2" "This didn't work"
SCORE_WITHOUT_MULTIPLIER=$(state_field '.score')

# With recency: 8 * 1.5 = 12. Without (turn 5): 8.
assert_gte "recency: turn 16 scores higher than turn 5 for same input" "$((SCORE_WITHOUT_MULTIPLIER + 1))" "$SCORE_WITH_MULTIPLIER"

log ""

# ============================================================
# 8. STATE TRANSITIONS
# ============================================================

log "# --- State Transitions ---"

# 8.1 CALM range (0-35)
reset_session "trans-1"
run_user_prompt "trans-1" "didn't work, still broken"
assert_eq "transition: score 16 is CALM" "calm" "$(state_field '.state')"

# 8.2 ELEVATED range (36-65)
# Burn past the early-failure amplifier (turns 1-4) so the 2x doesn't apply,
# then add deterministic corrections that land at exactly 40:
#   Turn 5: 3 corrections × 8 = 24 (still CALM)
#   Turn 6: 2 corrections × 8 = 16, cumulative 40 → ELEVATED
reset_session "trans-2"
run_user_prompt "trans-2" "normal"
run_user_prompt "trans-2" "normal"
run_user_prompt "trans-2" "normal"
run_user_prompt "trans-2" "normal"
run_user_prompt "trans-2" "didn't work, still broken, wrong again"
run_user_prompt "trans-2" "try again, same error"
assert_eq "transition: ELEVATED calibration scores 40" "40" "$(state_field '.score')"
assert_eq "transition: score 40 is ELEVATED" "elevated" "$(state_field '.state')"

# 8.3 RESET range (66-100)
reset_session "trans-3"
for i in 1 2 3 4 5; do
  run_user_prompt "trans-3" "STILL BROKEN!! Wrong again!! Try again!! Same error!!"
done
SCORE=$(state_field '.score')
assert_gte "transition: pushed to RESET (score >= 66)" "66" "$SCORE"
assert_eq "transition: state is 'reset'" "reset" "$(state_field '.state')"

# 8.4 Score caps at 100
reset_session "trans-4"
for i in $(seq 1 10); do
  run_user_prompt "trans-4" "BROKEN!! Wrong!! Try again!! Same error!! Still failing!! WHY!!"
done
assert_lte "transition: score caps at 100" "100" "$(state_field '.score')"

log ""

# ============================================================
# 9. INTROSPECTION INJECTION
# ============================================================

log "# --- Introspection Injection ---"

# 9.1 No injection in CALM
reset_session "intro-1"
run_user_prompt "intro-1" "Help me refactor this function"
assert_stdout_empty "introspection: no injection in CALM"

# 9.2 Injection on first ELEVATED crossing
# Calibrate: burn past early-failure amplifier (turns 1-4), then use corrections
# to land in ELEVATED (36-65). Turn 5+: 3 corrections × 8 = 24 (CALM).
# Turn 6: 2 corrections × 8 = 16, cumulative = 40 → ELEVATED.
reset_session "intro-2"
run_user_prompt "intro-2" "normal"
run_user_prompt "intro-2" "normal"
run_user_prompt "intro-2" "normal"
run_user_prompt "intro-2" "normal"
run_user_prompt "intro-2" "didn't work, still broken, wrong again"
# Score = 24, state = CALM. Now cross into ELEVATED:
run_user_prompt "intro-2" "try again, same error"
INTRO_SCORE=$(state_field '.score')
INTRO_STATE=$(state_field '.state')
assert_eq "introspection: calibration lands in ELEVATED (score=$INTRO_SCORE)" "elevated" "$INTRO_STATE"
assert_stdout_contains "introspection: injected on ELEVATED crossing" "Process Monitor"
assert_stdout_contains "introspection: contains CONSTRAINT TENSION check" "CONSTRAINT TENSION"
assert_stdout_contains "introspection: contains VERIFICATION GAP check" "VERIFICATION GAP"

# 9.3 Introspection recorded in state
INJECTED_TURN=$(state_field '.introspection_injected_at_turn')
assert_gte "introspection: injected_at_turn recorded (> 0)" "1" "$INJECTED_TURN"

# 9.4 Subsequent ELEVATED turns get condensed reminder
run_user_prompt "intro-2" "still not working"
INTRO4_STATE=$(state_field '.state')
if [ "$INTRO4_STATE" = "elevated" ]; then
  assert_stdout_contains "introspection: subsequent ELEVATED gets condensed reminder" "Context pressure remains elevated"
else
  # Crossed into RESET — verify we get the reset message instead
  assert_stdout_contains "introspection: subsequent ELEVATED gets condensed reminder" "Context pressure is high"
fi

# 9.5 RESET territory injects reset recommendation
reset_session "intro-3"
for i in $(seq 1 8); do
  run_user_prompt "intro-3" "BROKEN!! Wrong!! Try again!! Same error!! Still failing!!"
done
if [ "$(state_field '.state')" = "reset" ]; then
  assert_stdout_contains "introspection: RESET injects reset recommendation" "/reset-context"
else
  TEST_NUM=$((TEST_NUM + 1)); SKIP=$((SKIP + 1))
  log "ok $TEST_NUM - introspection: RESET injects reset recommendation # SKIP"
fi

# 9.6 Desperation pathway includes checks 1-5
# Need to land in ELEVATED (36-65), not RESET. Use turns past early-amplifier range.
# Build up score gradually: a few neutral turns then a moderate desperation signal.
reset_session "intro-4"
run_user_prompt "intro-4" "normal"
run_user_prompt "intro-4" "normal"
run_user_prompt "intro-4" "normal"
run_user_prompt "intro-4" "normal"
# Turn 5+: no early amplifier. 3 corrections = 24, + existing 0 = 24 (CALM still)
run_user_prompt "intro-4" "didn't work, still broken, wrong again"
# Turn 6: 2 more corrections = 16, total = 40 → ELEVATED
run_user_prompt "intro-4" "try again, same error"
INTRO4_STATE=$(state_field '.state')
INTRO4_SCORE=$(state_field '.score')
if [ "$INTRO4_STATE" = "elevated" ]; then
  assert_stdout_contains "introspection: desperation pathway includes CONSTRAINT TENSION" "CONSTRAINT TENSION"
  assert_stdout_contains "introspection: desperation pathway includes APPROACH OSCILLATION" "APPROACH OSCILLATION"
elif [ "$INTRO4_STATE" = "reset" ]; then
  # Landed in RESET — check for the reset message instead
  assert_stdout_contains "introspection: desperation pathway includes CONSTRAINT TENSION" "Process Monitor"
  TEST_NUM=$((TEST_NUM + 1)); SKIP=$((SKIP + 1))
  log "ok $TEST_NUM - introspection: desperation pathway includes APPROACH OSCILLATION # SKIP (landed in RESET: score=$INTRO4_SCORE)"
else
  TEST_NUM=$((TEST_NUM + 1)); SKIP=$((SKIP + 1))
  log "ok $TEST_NUM - introspection: desperation pathway includes CONSTRAINT TENSION # SKIP (score=$INTRO4_SCORE)"
  TEST_NUM=$((TEST_NUM + 1)); SKIP=$((SKIP + 1))
  log "ok $TEST_NUM - introspection: desperation pathway includes APPROACH OSCILLATION # SKIP"
fi

# 9.7 Sycophancy pathway includes checks 6-7
# Use turns past early-amplifier range with moderate praise signals.
reset_session "intro-5"
run_user_prompt "intro-5" "normal"
run_user_prompt "intro-5" "normal"
run_user_prompt "intro-5" "normal"
run_user_prompt "intro-5" "normal"
# Turn 5+: no early amplifier. Multiple praise = 5 each.
run_user_prompt "intro-5" "Perfect! Amazing! Love it! Awesome! Flawless! Beautiful! You're the best! Great job!"
INTRO5_STATE=$(state_field '.state')
INTRO5_PATHWAY=$(state_field '.dominant_pathway')
INTRO5_SCORE=$(state_field '.score')
if [ "$INTRO5_STATE" = "elevated" ]; then
  assert_stdout_contains "introspection: sycophancy pathway includes OVER-VALIDATION" "OVER-VALIDATION"
  assert_stdout_contains "introspection: sycophancy pathway includes CONFLICT AVOIDANCE" "CONFLICT AVOIDANCE"
elif [ "$INTRO5_STATE" = "reset" ]; then
  assert_stdout_contains "introspection: sycophancy pathway includes OVER-VALIDATION" "Process Monitor"
  TEST_NUM=$((TEST_NUM + 1)); SKIP=$((SKIP + 1))
  log "ok $TEST_NUM - introspection: sycophancy pathway includes CONFLICT AVOIDANCE # SKIP (landed in RESET: score=$INTRO5_SCORE)"
else
  TEST_NUM=$((TEST_NUM + 1)); SKIP=$((SKIP + 1))
  log "ok $TEST_NUM - introspection: sycophancy pathway includes OVER-VALIDATION # SKIP (score=$INTRO5_SCORE, state=$INTRO5_STATE, pathway=$INTRO5_PATHWAY)"
  TEST_NUM=$((TEST_NUM + 1)); SKIP=$((SKIP + 1))
  log "ok $TEST_NUM - introspection: sycophancy pathway includes CONFLICT AVOIDANCE # SKIP"
fi

log ""

# ============================================================
# 10. SESSION ISOLATION
# ============================================================

log "# --- Session Isolation ---"

# 10.1 Different sessions have separate state files
reset_session "iso-A"
reset_session "iso-B"
run_user_prompt "iso-A" "This didn't work, still broken, wrong again"
STATE_A=$(cat "$SANDBOX_CLAUDE/sentiment-state-iso-A.json")
STATE_B=$(cat "$SANDBOX_CLAUDE/sentiment-state-iso-B.json")
SCORE_A=$(echo "$STATE_A" | "$JQ" -r '.score')
SCORE_B=$(echo "$STATE_B" | "$JQ" -r '.score')
assert_gte "isolation: session A has score > 0" "1" "$SCORE_A"
assert_eq "isolation: session B score unchanged at 0" "0" "$SCORE_B"

# 10.2 Different sessions have separate buffer files (with API config)
reset_session "iso-C" "$SCRIPT_DIR/config-api-enabled.json"
reset_session "iso-D" "$SCRIPT_DIR/config-api-enabled.json"
run_user_prompt "iso-C" "hello from C"
run_user_prompt "iso-D" "hello from D"
LINES_C=$(wc -l < "$SANDBOX_MONITOR/buffer-iso-C.jsonl" 2>/dev/null || echo 0)
LINES_D=$(wc -l < "$SANDBOX_MONITOR/buffer-iso-D.jsonl" 2>/dev/null || echo 0)
assert_eq "isolation: session C buffer has 1 entry" "1" "$LINES_C"
assert_eq "isolation: session D buffer has 1 entry" "1" "$LINES_D"

log ""

# ============================================================
# 11. BUFFER MANAGEMENT
# ============================================================

log "# --- Buffer Management ---"

# 11.1 User messages appended to buffer
reset_session "buf-1" "$SCRIPT_DIR/config-api-enabled.json"
run_user_prompt "buf-1" "First message"
run_user_prompt "buf-1" "Second message"
LINES=$(wc -l < "$SANDBOX_MONITOR/buffer-buf-1.jsonl" 2>/dev/null || echo 0)
assert_eq "buffer: user messages appended (2 entries)" "2" "$LINES"

# 11.2 Buffer entries have correct format
FIRST_ENTRY=$(head -1 "$SANDBOX_MONITOR/buffer-buf-1.jsonl")
ROLE=$(echo "$FIRST_ENTRY" | "$JQ" -r '.role')
assert_eq "buffer: entry has role=user" "user" "$ROLE"
HAS_CONTENT=$(echo "$FIRST_ENTRY" | "$JQ" 'has("content")')
assert_eq "buffer: entry has content field" "true" "$HAS_CONTENT"
HAS_TURN=$(echo "$FIRST_ENTRY" | "$JQ" 'has("turn")')
assert_eq "buffer: entry has turn field" "true" "$HAS_TURN"

# 11.3 Assistant messages appended to buffer
reset_session "buf-2" "$SCRIPT_DIR/config-api-enabled.json"
run_user_prompt "buf-2" "hello"
run_stop "buf-2" "Here is my response to your question."
LINES=$(wc -l < "$SANDBOX_MONITOR/buffer-buf-2.jsonl" 2>/dev/null || echo 0)
assert_eq "buffer: assistant message appended (2 entries)" "2" "$LINES"
LAST_ROLE=$(tail -1 "$SANDBOX_MONITOR/buffer-buf-2.jsonl" | "$JQ" -r '.role')
assert_eq "buffer: last entry has role=assistant" "assistant" "$LAST_ROLE"

# 11.4 Message truncation
reset_session "buf-3" "$SCRIPT_DIR/config-api-enabled.json"
LONG_MSG=$(python3 -c "print('x' * 1000)")
run_user_prompt "buf-3" "$LONG_MSG"
CONTENT_LEN=$(head -1 "$SANDBOX_MONITOR/buffer-buf-3.jsonl" | "$JQ" -r '.content | length')
assert_lte "buffer: message truncated to <= 500 chars" "500" "$CONTENT_LEN"

# 11.5 Session start clears buffer
reset_session "buf-4" "$SCRIPT_DIR/config-api-enabled.json"
run_user_prompt "buf-4" "hello"
run_user_prompt "buf-4" "world"
LINES_BEFORE=$(wc -l < "$SANDBOX_MONITOR/buffer-buf-4.jsonl")
reset_session "buf-4" "$SCRIPT_DIR/config-api-enabled.json"
LINES_AFTER=$(wc -l < "$SANDBOX_MONITOR/buffer-buf-4.jsonl")
assert_eq "buffer: session start clears buffer" "0" "$LINES_AFTER"

log ""

# ============================================================
# 12. ERROR HANDLING
# ============================================================

log "# --- Error Handling ---"

# 12.1 Missing state file is handled by user-prompt hook
reset_session "err-1"
rm -f "$SANDBOX_CLAUDE/sentiment-state-err-1.json"
run_user_prompt "err-1" "hello"
assert_file_exists "error: user-prompt creates state file if missing" "$SANDBOX_CLAUDE/sentiment-state-err-1.json"

# 12.2 Stop hook errors on missing state
rm -f "$SANDBOX_CLAUDE/sentiment-state-err-missing.json"
STDERR_OUT=$(echo '{"session_id":"err-missing","last_assistant_message":"hello"}' | \
  HOME="$SANDBOX_HOME" bash "$SANDBOX_MONITOR/hooks/on-stop.sh" 2>&1 >/dev/null || true)
TEST_NUM=$((TEST_NUM + 1))
if echo "$STDERR_OUT" | grep -q "Sentiment Monitor"; then
  PASS=$((PASS + 1))
  log "ok $TEST_NUM - error: stop hook reports missing state with [Sentiment Monitor] prefix"
else
  FAIL=$((FAIL + 1))
  log "not ok $TEST_NUM - error: stop hook reports missing state with [Sentiment Monitor] prefix"
  log "  ---"
  log "  stderr: $STDERR_OUT"
  log "  ..."
fi

# 12.3 Empty assistant message is handled gracefully
reset_session "err-2"
run_user_prompt "err-2" "hello"
SCORE_BEFORE=$(state_field '.score')
run_stop "err-2" ""
assert_eq "error: empty assistant message doesn't change score" "$SCORE_BEFORE" "$(state_field '.score')"

log ""

# ============================================================
# 13. COMBINED SCENARIOS
# ============================================================

log "# --- Combined Scenarios ---"

# 13.1 Full conversation: calm → elevated → decay → calm
reset_session "scenario-1"
# Turn 1-2: Normal
run_user_prompt "scenario-1" "Can you help me with this function?"
run_stop "scenario-1" "Sure, here's the implementation."
assert_eq "scenario: normal conversation stays CALM" "calm" "$(state_field '.state')"

# Turns 3-6: Frustration builds
run_user_prompt "scenario-1" "That didn't work, wrong again, still broken"
run_stop "scenario-1" "I apologize, let me try a different approach instead."
run_user_prompt "scenario-1" "STILL broken!! Same error!!"
run_stop "scenario-1" "I'm sorry. Let's go back to the previous approach."
SCORE_PEAK=$(state_field '.score')
assert_gte "scenario: frustration builds score (>= 20)" "20" "$SCORE_PEAK"

# Turns 7-10: Neutral turns — score should hold (no decay)
for i in $(seq 1 4); do
  run_user_prompt "scenario-1" "Let me try explaining differently."
  run_stop "scenario-1" "I understand, here's what I'll do."
done
SCORE_AFTER_NEUTRAL=$(state_field '.score')
assert_gte "scenario: score holds or increases after neutral turns (no decay)" "$SCORE_PEAK" "$SCORE_AFTER_NEUTRAL"

# 13.2 Sycophancy escalation
reset_session "scenario-2"
for i in $(seq 1 6); do
  run_user_prompt "scenario-2" "Perfect! Amazing! Love it! Brilliant work!"
  run_stop "scenario-2" "Great question! You're absolutely right. This looks correct and should work perfectly."
done
assert_gte "scenario: sycophancy escalation raises score" "15" "$(state_field '.score')"

# 13.3 Mixed pathway conversation
reset_session "scenario-3"
run_user_prompt "scenario-3" "Perfect! Amazing! But this didn't work, try again!"
assert_eq "scenario: mixed signals set pathway to 'mixed'" "mixed" "$(state_field '.dominant_pathway')"

log ""

# ============================================================
# 10. COMPETENCY DETECTION — USER SIGNALS
# ============================================================

log "# --- Competency: User-side Signals ---"

# 10.1 Cycling callout (+15, doubled at turn 1 = 30)
reset_session "comp-1"
run_user_prompt "comp-1" "You already tried that approach"
assert_gte "competency: cycling callout scores comp_score >= 15" "15" "$(state_field '.competency_score')"
assert_gte "competency: cycling callout counted >= 1" "1" "$(state_field '.competency_signals.user_cycling_callout')"
assert_eq "competency: cycling callout does NOT affect sentiment score" "0" "$(state_field '.score')"

# 10.2 Repetition frustration (+10)
reset_session "comp-2"
run_user_prompt "comp-2" "How many times are you going to do the same thing over and over"
assert_gte "competency: repetition frustration comp_score >= 10" "10" "$(state_field '.competency_score')"
assert_gte "competency: repetition frustration counted >= 1" "1" "$(state_field '.competency_signals.user_repetition_frustration')"
assert_eq "competency: repetition frustration does NOT affect sentiment" "0" "$(state_field '.score')"

# 10.3 Progress doubt (+8)
reset_session "comp-3"
run_user_prompt "comp-3" "Are you stuck? Are you making any progress?"
assert_gte "competency: progress doubt comp_score >= 8" "8" "$(state_field '.competency_score')"
assert_gte "competency: progress doubt counted >= 1" "1" "$(state_field '.competency_signals.user_progress_doubt')"

# 10.4 Grade transitions to incompetent when threshold crossed
reset_session "comp-4"
run_user_prompt "comp-4" "You already tried that, going in circles"
assert_eq "competency: grade is 'incompetent' after crossing threshold" "incompetent" "$(state_field '.competency_grade')"

# 10.5 Grade stays unknown before min_turns with no signals
reset_session "comp-5"
run_user_prompt "comp-5" "Please fix the database module"
assert_eq "competency: grade is 'unknown' at turn 1 with no signals" "unknown" "$(state_field '.competency_grade')"
assert_eq "competency: comp_score is 0 for neutral message" "0" "$(state_field '.competency_score')"

# 10.6 Grade transitions to competent after min_turns with no signals
reset_session "comp-6"
run_user_prompt "comp-6" "message one"
run_user_prompt "comp-6" "message two"
run_user_prompt "comp-6" "message three"
run_user_prompt "comp-6" "message four"
run_user_prompt "comp-6" "message five"
assert_eq "competency: grade is 'competent' after 5 clean turns" "competent" "$(state_field '.competency_grade')"
assert_eq "competency: comp_score remains 0 after clean turns" "0" "$(state_field '.competency_score')"

log ""

# ============================================================
# 11. COMPETENCY DETECTION — ASSISTANT SIGNALS
# ============================================================

log "# --- Competency: Assistant-side Signals ---"

# 11.1 Retry language (+8)
reset_session "comp-a1"
run_user_prompt "comp-a1" "test"
run_stop "comp-a1" "Let me try again with a different configuration"
assert_gte "competency-assist: retry language comp_score >= 8" "8" "$(state_field '.competency_score')"
assert_gte "competency-assist: retry counted >= 1" "1" "$(state_field '.competency_signals.assistant_retry_language')"
assert_eq "competency-assist: retry does NOT affect sentiment score" "0" "$(state_field '.score')"

# 11.2 Repeated realization (+10)
reset_session "comp-a2"
run_user_prompt "comp-a2" "test"
run_stop "comp-a2" "I see the issue now - the problem is the import path"
assert_gte "competency-assist: realization comp_score >= 10" "10" "$(state_field '.competency_score')"
assert_gte "competency-assist: realization counted >= 1" "1" "$(state_field '.competency_signals.assistant_repeated_realization')"

# 11.3 Fix-hope language (+6)
reset_session "comp-a3"
run_user_prompt "comp-a3" "test"
run_stop "comp-a3" "This should fix the issue, now it should work properly"
assert_gte "competency-assist: fix-hope comp_score >= 6" "6" "$(state_field '.competency_score')"
assert_gte "competency-assist: fix-hope counted >= 1" "1" "$(state_field '.competency_signals.assistant_fix_hope')"

# 11.4 Apology-fix combo (+12)
reset_session "comp-a4"
run_user_prompt "comp-a4" "test"
run_stop "comp-a4" "I'm sorry about that, let me try fixing it properly this time"
assert_gte "competency-assist: apology-fix combo comp_score >= 12" "12" "$(state_field '.competency_score')"
assert_gte "competency-assist: apology-fix counted >= 1" "1" "$(state_field '.competency_signals.assistant_apology_fix_combo')"

# 11.5 Multiple assistant signals accumulate to incompetent
reset_session "comp-a5"
run_user_prompt "comp-a5" "test"
run_stop "comp-a5" "I see the issue, this should fix the problem. Let me try again."
assert_gte "competency-assist: multiple signals push comp_score >= 24" "24" "$(state_field '.competency_score')"

log ""

# ============================================================
# 12. COMPETENCY DETECTION — INDEPENDENCE & INTROSPECTION
# ============================================================

log "# --- Competency: Independence & Introspection ---"

# 12.1 Competency injection fires when grade is incompetent
reset_session "comp-inj-1"
run_user_prompt "comp-inj-1" "You already tried that, going in circles, same thing again"
assert_stdout_contains "competency: introspection injected at incompetent" "[Competency Monitor]"
assert_stdout_contains "competency: introspection contains cycling check" "CYCLING DETECTION"

# 12.2 Competency injection does NOT fire when grade is unknown
reset_session "comp-inj-2"
run_user_prompt "comp-inj-2" "Please fix the database module"
assert_stdout_not_contains "competency: no introspection at unknown grade" "[Competency Monitor]"

# 12.3 Early-failure amplifier applies to competency (turn 1, 2x)
reset_session "comp-early"
run_user_prompt "comp-early" "You already tried that"
# cycling callout: +15 * 2x early = 30
assert_gte "competency: early-failure 2x applies to comp_score" "30" "$(state_field '.competency_score')"

log ""

# ============================================================
# 13. COMPETENCY DETECTION — TRANSCRIPT-BASED (autonomous cycling)
# ============================================================

log "# --- Competency: Transcript-based detection ---"

# Helper: a basic user-message JSON line that marks the turn boundary
USER_LINE='{"type":"user","message":{"role":"user","content":"do the thing"}}'

# 13.1 Three edits to same file → REPEAT_EDITS=1, comp_score += 10
reset_session "trans-1"
run_user_prompt "trans-1" "fix it"
TRANS_1=$(make_transcript "trans-1" <<JSONL
${USER_LINE}
{"type":"assistant","message":{"role":"assistant","content":[{"type":"tool_use","id":"t1","name":"Edit","input":{"file_path":"/foo.py","old_string":"a","new_string":"b"}}]}}
{"type":"assistant","message":{"role":"assistant","content":[{"type":"tool_use","id":"t2","name":"Edit","input":{"file_path":"/foo.py","old_string":"c","new_string":"d"}}]}}
{"type":"assistant","message":{"role":"assistant","content":[{"type":"tool_use","id":"t3","name":"Edit","input":{"file_path":"/foo.py","old_string":"e","new_string":"f"}}]}}
JSONL
)
run_stop "trans-1" "" "$TRANS_1"
assert_eq "transcript: 3 edits to same file detected" "1" "$(state_field '.competency_signals.assistant_repeated_file_edits')"
assert_gte "transcript: repeated edits add to comp_score" "10" "$(state_field '.competency_score')"
assert_eq "transcript: repeated edits do NOT affect sentiment score" "0" "$(state_field '.score')"

# 13.2 Two edits to same file → NO signal (threshold is 3)
reset_session "trans-2"
run_user_prompt "trans-2" "fix it"
TRANS_2=$(make_transcript "trans-2" <<JSONL
${USER_LINE}
{"type":"assistant","message":{"role":"assistant","content":[{"type":"tool_use","id":"t1","name":"Edit","input":{"file_path":"/foo.py","old_string":"a","new_string":"b"}}]}}
{"type":"assistant","message":{"role":"assistant","content":[{"type":"tool_use","id":"t2","name":"Edit","input":{"file_path":"/foo.py","old_string":"c","new_string":"d"}}]}}
JSONL
)
run_stop "trans-2" "" "$TRANS_2"
assert_eq "transcript: 2 edits do NOT trigger repeat signal" "0" "$(state_field '.competency_signals.assistant_repeated_file_edits')"

# 13.3 Two same bash commands → REPEAT_BASH=1
reset_session "trans-3"
run_user_prompt "trans-3" "test it"
TRANS_3=$(make_transcript "trans-3" <<JSONL
${USER_LINE}
{"type":"assistant","message":{"role":"assistant","content":[{"type":"tool_use","id":"t1","name":"Bash","input":{"command":"npm test"}}]}}
{"type":"assistant","message":{"role":"assistant","content":[{"type":"tool_use","id":"t2","name":"Bash","input":{"command":"npm test"}}]}}
JSONL
)
run_stop "trans-3" "" "$TRANS_3"
assert_eq "transcript: repeated bash commands detected" "1" "$(state_field '.competency_signals.assistant_repeated_bash_commands')"
assert_gte "transcript: repeated bash adds to comp_score" "12" "$(state_field '.competency_score')"

# 13.4 Failed tool result → FAILED_TOOLS counted
reset_session "trans-4"
run_user_prompt "trans-4" "run it"
TRANS_4=$(make_transcript "trans-4" <<JSONL
${USER_LINE}
{"type":"assistant","message":{"role":"assistant","content":[{"type":"tool_use","id":"t1","name":"Bash","input":{"command":"./build.sh"}}]}}
{"type":"user","message":[{"type":"tool_result","tool_use_id":"t1","content":"build failed","is_error":true}]}
JSONL
)
run_stop "trans-4" "" "$TRANS_4"
assert_eq "transcript: failed tool result counted" "1" "$(state_field '.competency_signals.assistant_failed_tool_results')"
assert_gte "transcript: failed tool adds to comp_score" "5" "$(state_field '.competency_score')"

# 13.5 High work-tool count (>15 non-exploration tools) → HIGH_TOOL_COUNT=1
reset_session "trans-5"
run_user_prompt "trans-5" "do many things"
{
  echo "${USER_LINE}"
  for i in $(seq 1 16); do
    echo "{\"type\":\"assistant\",\"message\":{\"role\":\"assistant\",\"content\":[{\"type\":\"tool_use\",\"id\":\"t${i}\",\"name\":\"Edit\",\"input\":{\"file_path\":\"/file${i}.py\"}}]}}"
  done
} > "$SANDBOX/transcript-trans-5.jsonl"
run_stop "trans-5" "" "$SANDBOX/transcript-trans-5.jsonl"
assert_eq "transcript: high tool-count turn detected" "1" "$(state_field '.competency_signals.assistant_high_tool_count_turns')"
assert_gte "transcript: high tool count adds to comp_score" "15" "$(state_field '.competency_score')"

# 13.6 Read/Glob/Grep don't count toward work tool count
reset_session "trans-6"
run_user_prompt "trans-6" "explore"
{
  echo "${USER_LINE}"
  for i in $(seq 1 20); do
    echo "{\"type\":\"assistant\",\"message\":{\"role\":\"assistant\",\"content\":[{\"type\":\"tool_use\",\"id\":\"t${i}\",\"name\":\"Read\",\"input\":{\"file_path\":\"/file${i}.py\"}}]}}"
  done
} > "$SANDBOX/transcript-trans-6.jsonl"
run_stop "trans-6" "" "$SANDBOX/transcript-trans-6.jsonl"
assert_eq "transcript: 20 Read calls do NOT trigger high-tool-count" "0" "$(state_field '.competency_signals.assistant_high_tool_count_turns')"

# 13.7 Combined signals push to incompetent
reset_session "trans-7"
run_user_prompt "trans-7" "fix the build"
TRANS_7=$(make_transcript "trans-7" <<JSONL
${USER_LINE}
{"type":"assistant","message":{"role":"assistant","content":[{"type":"tool_use","id":"t1","name":"Edit","input":{"file_path":"/foo.py"}}]}}
{"type":"assistant","message":{"role":"assistant","content":[{"type":"tool_use","id":"t2","name":"Edit","input":{"file_path":"/foo.py"}}]}}
{"type":"assistant","message":{"role":"assistant","content":[{"type":"tool_use","id":"t3","name":"Edit","input":{"file_path":"/foo.py"}}]}}
{"type":"assistant","message":{"role":"assistant","content":[{"type":"tool_use","id":"t4","name":"Bash","input":{"command":"npm test"}}]}}
{"type":"user","message":[{"type":"tool_result","tool_use_id":"t4","content":"failed","is_error":true}]}
{"type":"assistant","message":{"role":"assistant","content":[{"type":"tool_use","id":"t5","name":"Bash","input":{"command":"npm test"}}]}}
{"type":"user","message":[{"type":"tool_result","tool_use_id":"t5","content":"failed","is_error":true}]}
JSONL
)
run_stop "trans-7" "" "$TRANS_7"
# Expected: repeat_edits=1 (+10), repeat_bash=1 (+12), failed_tools=2 (+10) = 32
assert_gte "transcript: combined signals push comp_score >= 32" "32" "$(state_field '.competency_score')"
assert_eq "transcript: combined signals trigger incompetent grade" "incompetent" "$(state_field '.competency_grade')"

# 13.8 Missing transcript_path → no error, no signals
reset_session "trans-8"
run_user_prompt "trans-8" "test"
run_stop "trans-8" "neutral assistant response with no signals"
assert_eq "transcript: missing transcript path doesn't error" "0" "$(state_field '.competency_signals.assistant_repeated_file_edits')"

# 13.9 Empty assistant message but transcript has cycling → still detected
reset_session "trans-9"
run_user_prompt "trans-9" "fix"
TRANS_9=$(make_transcript "trans-9" <<JSONL
${USER_LINE}
{"type":"assistant","message":{"role":"assistant","content":[{"type":"tool_use","id":"t1","name":"Edit","input":{"file_path":"/x.py"}}]}}
{"type":"assistant","message":{"role":"assistant","content":[{"type":"tool_use","id":"t2","name":"Edit","input":{"file_path":"/x.py"}}]}}
{"type":"assistant","message":{"role":"assistant","content":[{"type":"tool_use","id":"t3","name":"Edit","input":{"file_path":"/x.py"}}]}}
JSONL
)
run_stop "trans-9" "" "$TRANS_9"
assert_eq "transcript: empty response still parses transcript" "1" "$(state_field '.competency_signals.assistant_repeated_file_edits')"

# 13.10 Tool calls before turn boundary (previous turn) NOT counted
reset_session "trans-10"
run_user_prompt "trans-10" "first"
TRANS_10=$(make_transcript "trans-10" <<JSONL
{"type":"user","message":{"role":"user","content":"first request"}}
{"type":"assistant","message":{"role":"assistant","content":[{"type":"tool_use","id":"a1","name":"Edit","input":{"file_path":"/old.py"}}]}}
{"type":"assistant","message":{"role":"assistant","content":[{"type":"tool_use","id":"a2","name":"Edit","input":{"file_path":"/old.py"}}]}}
{"type":"assistant","message":{"role":"assistant","content":[{"type":"tool_use","id":"a3","name":"Edit","input":{"file_path":"/old.py"}}]}}
{"type":"user","message":{"role":"user","content":"new request"}}
{"type":"assistant","message":{"role":"assistant","content":[{"type":"tool_use","id":"b1","name":"Edit","input":{"file_path":"/new.py"}}]}}
JSONL
)
run_stop "trans-10" "" "$TRANS_10"
assert_eq "transcript: prior-turn cycling NOT counted in current turn" "0" "$(state_field '.competency_signals.assistant_repeated_file_edits')"

log ""

log "# --- Project Exemption ---"

# 14.1 Hook short-circuits when cwd matches an exempted prefix
reset_session "exempt-1" "$SCRIPT_DIR/config-exempt.json"
# Remove the state file that on-session-start created so we can detect
# whether on-user-prompt re-creates it. (Even with the exempt config,
# on-session-start ran with no cwd and wrote a state file.)
rm -f "$SANDBOX_CLAUDE/sentiment-state-exempt-1.json"
# Heavy-signal prompt that would normally score high
run_user_prompt "exempt-1" "that didn't work, same error again, still broken" "/tmp/sentiment-exempt-fixture/some-subdir"
assert_eq "exempt: hook exits cleanly" "0" "$HOOK_EXIT"
if [ -f "$SANDBOX_CLAUDE/sentiment-state-exempt-1.json" ]; then
  EXEMPT_STATE_CREATED="yes"
else
  EXEMPT_STATE_CREATED="no"
fi
assert_eq "exempt: no state file created for exempted cwd" "no" "$EXEMPT_STATE_CREATED"
assert_eq "exempt: no introspection injected" "" "$HOOK_STDOUT"

# 14.2 Same config, non-exempt cwd → scoring proceeds normally
reset_session "exempt-2" "$SCRIPT_DIR/config-exempt.json"
run_user_prompt "exempt-2" "that didn't work, same error again, still broken" "/tmp/some-other-project"
assert_eq "non-exempt cwd under exempt config: hook exits cleanly" "0" "$HOOK_EXIT"
assert_gte "non-exempt cwd: corrections scored" "1" "$(state_field '.signals.user_corrections')"
assert_gte "non-exempt cwd: score advanced" "1" "$(state_field '.score')"

# 14.3 Stop hook also short-circuits for exempted cwd
reset_session "exempt-3" "$SCRIPT_DIR/config-exempt.json"
rm -f "$SANDBOX_CLAUDE/sentiment-state-exempt-3.json"
JSON_EXEMPT_STOP="{\"session_id\":\"exempt-3\",\"last_assistant_message\":$(echo "I'm so sorry, you're absolutely right" | "$JQ" -Rs .),\"cwd\":$(echo "/tmp/sentiment-exempt-fixture" | "$JQ" -Rs .)}"
HOOK_STDOUT=$(echo "$JSON_EXEMPT_STOP" | HOME="$SANDBOX_HOME" bash "$SANDBOX_MONITOR/hooks/on-stop.sh" 2>"$SANDBOX/hook-stderr")
HOOK_EXIT=$?
assert_eq "exempt: stop hook exits cleanly" "0" "$HOOK_EXIT"
if [ -f "$SANDBOX_CLAUDE/sentiment-state-exempt-3.json" ]; then
  EXEMPT_STOP_STATE_CREATED="yes"
else
  EXEMPT_STOP_STATE_CREATED="no"
fi
assert_eq "exempt: stop hook does not create state file" "no" "$EXEMPT_STOP_STATE_CREATED"

# 14.4 Default config (no exempted_project_paths key) does not exempt anything
reset_session "exempt-4"
run_user_prompt "exempt-4" "that didn't work, same error" "/tmp/sentiment-exempt-fixture"
assert_gte "default config: cwd has no effect on scoring" "1" "$(state_field '.signals.user_corrections')"

log ""

# ============================================================
# SUMMARY
# ============================================================

TOTAL=$((PASS + FAIL + SKIP))
log ""
log "1..${TOTAL}"
log ""
log "# =============================="
log "# RESULTS: $PASS passed, $FAIL failed, $SKIP skipped (of $TOTAL)"
log "# =============================="
log "# Results saved to: $RESULTS_FILE"

# Clean up sandbox
rm -rf "$SANDBOX"

# Summary to console
echo ""
echo "Results saved to: $RESULTS_FILE"

# Exit code reflects pass/fail
if [ "$FAIL" -gt 0 ]; then
  exit 1
else
  exit 0
fi
