# Plan: Sentiment Monitor Performance Optimization

## Context

The test suite (165 tests) takes ~4 minutes to run on Windows bash. Each test invokes a hook script that spawns many jq and grep subprocesses. On Windows, process spawning is expensive (~50-100ms per spawn), and the hooks themselves run live on every user prompt and assistant response — so optimizing them improves both test runtime AND interactive latency.

**Measured baseline** (2026-04-06): 4m 3s real, 1m 38s user, 1m 47s sys for 165 tests (~1.5s per test).

## Hot Spots

### `on-user-prompt.sh` (per user message)
- **~10 grep -oiE invocations** for signal pattern matching (corrections, frustration, urgency, role reversal, quality rejection, idiom correction, praise, enthusiasm, cycling callout, repetition frustration, progress doubt) — each spawns a new grep process
- **~5 jq -r invocations** for state field reads (score, turn_count, state, dominant_pathway, introspection_injected_at_turn, api_last_call_turn, competency_score)
- **2 jq invocations** for config reads
- **1 jq invocation** for state write
- **Estimated**: ~18 subprocess spawns per call

### `on-stop.sh` (per assistant turn)
- **~10 grep -oiE invocations** for signal patterns
- **3 jq invocations** for state/config reads
- **1 jq invocation** for state write
- **NEW: ~5 jq invocations** for transcript parsing (one slurp + four group-by queries)
- **Estimated**: ~19 subprocess spawns per call (with transcript)

### Total per test
A typical test does `reset_session` (1 hook) + `run_user_prompt` (1 hook) + optionally `run_stop` (1 hook). Each hook spawns ~15-20 subprocesses. So 165 tests * 2 hooks * ~18 spawns = **~6,000 subprocess spawns** in a full test run.

## Optimization Options (ranked by impact)

### 1. Combine transcript jq queries into a single pass — HIGH IMPACT for transcript tests
The new transcript analysis runs **5 separate jq invocations** on the same transcript file:
- 1 for the slurp + boundary detection (`TURN_JSON`)
- 4 for the individual signal counts (REPEAT_EDITS, REPEAT_BASH, FAILED_TOOLS, WORK_TOOL_COUNT)

**Fix**: Output all four counts from a single jq invocation as a JSON object, then parse the four fields with a single jq read or shell variable substitution.

```bash
COUNTS=$("$JQ" -sc '
  . as $all | <boundary detection> | $all[($start+1):] |
  {
    repeat_edits: ([ ... ] | length),
    repeat_bash:  ([ ... ] | length),
    failed_tools: ([ ... ] | length),
    work_tools:   ([ ... ] | length)
  }
' "$TRANSCRIPT_PATH")
REPEAT_EDITS=$(echo "$COUNTS" | "$JQ" -r '.repeat_edits')
# ... or use bash regex to extract without re-spawning jq
```

**Estimated savings**: 4 jq spawns → 1 jq spawn per stop hook with transcript. Saves ~150-300ms per call on Windows.

### 2. Combine all signal grep invocations into one pass — HIGH IMPACT
Each signal in `on-user-prompt.sh` and `on-stop.sh` runs a separate `grep -oiE | wc -l`. Use a **single grep -oiE with alternation** that outputs labeled matches, then count per label with awk:

```bash
echo "$PROMPT" | grep -oiE \
  "(?<corr>didn.t work|still broken|...)|\
   (?<frust>WHY CAN.T YOU|...)|\
   ..." | sort | uniq -c
```

Or simpler: one grep per category but in a single pipeline that produces a counts table. Bash `case` statements can route matched substrings to counters.

**Realistic version**: use a single awk pass over the input that increments multiple counters via regex matching. Awk is one process that can do all the pattern counting in one go:

```awk
BEGIN { corr=0; frust=0; urg=0; ... }
tolower($0) ~ /didn.t work|still broken|wrong again/ { corr++ }
tolower($0) ~ /[A-Z]{4,}|why can.t you/ { frust++ }
...
END { printf "%d %d %d ...\n", corr, frust, urg, ... }
```

**Estimated savings**: ~10 grep spawns → 1 awk spawn per hook call. Saves ~500-1000ms per call on Windows.

### 3. Single jq read for all state fields — MEDIUM IMPACT
`on-user-prompt.sh` currently does:
```bash
CURRENT_SCORE=$("$JQ" -r '.score // 0' "$STATE_FILE")
TURN=$("$JQ" -r '.turn_count // 0' "$STATE_FILE")
PREV_STATE=$("$JQ" -r '.state // "calm"' "$STATE_FILE")
PREV_INJECTED=$("$JQ" -r '.introspection_injected_at_turn // "null"' "$STATE_FILE")
PREV_PATHWAY=$("$JQ" -r '.dominant_pathway // "null"' "$STATE_FILE")
API_LAST_TURN=$("$JQ" -r '.api_last_call_turn // 0' "$STATE_FILE")
COMP_SCORE=$("$JQ" -r '.competency_score // 0' "$STATE_FILE")
```

**Fix**: One jq invocation that emits a tab-separated or newline-separated tuple, then `read` into shell variables:
```bash
read -r CURRENT_SCORE TURN PREV_STATE PREV_INJECTED PREV_PATHWAY API_LAST_TURN COMP_SCORE <<< $("$JQ" -r '
  [(.score // 0), (.turn_count // 0), (.state // "calm"), (.introspection_injected_at_turn // "null"), (.dominant_pathway // "null"), (.api_last_call_turn // 0), (.competency_score // 0)] | @tsv' "$STATE_FILE")
```

**Estimated savings**: 7 jq spawns → 1 jq spawn per user-prompt hook. ~300-600ms.

### 4. Single jq read for all config fields — LOW IMPACT
Same trick as above for config reads. Saves ~5-7 jq spawns. ~250-400ms per hook call.

### 5. Cache jq binary lookup at session start — LOW IMPACT
The `JQ=$(command -v jq ...)` resolution runs on every hook invocation. Could be cached to a file written at session-start and `source`d. Saves ~10-30ms per call.

### 6. Test-level parallelization — HIGH IMPACT for tests only (not live use)
Use `xargs -P N` or GNU parallel to run independent test groups in parallel. Each test reset_session uses a unique session_id, so they don't conflict. With 4-8 cores, could cut test time by 50-75%.

**Caveats**:
- Test output ordering becomes non-deterministic (TAP supports unordered output but visual inspection is harder)
- Need to coordinate the test counter and pass/fail tracking across processes
- Doesn't help live hook latency

### 7. Replace bash hooks with a compiled binary — VERY HIGH IMPACT but big rewrite
Rewrite the hooks in Go/Rust as a single binary. One process startup per hook call instead of dozens. Would cut hook latency from ~200-500ms to ~5-20ms. Major undertaking.

## Recommended Sequence

Implement in this order — each step is independently verifiable and the early steps give the biggest wins per effort:

1. **Combine transcript jq queries** (option 1) — small, surgical, only touches new code, immediate ~150ms saved per stop hook
2. **Awk-based signal counting** (option 2) — bigger change but biggest savings, refactors signal scoring sections in both `on-user-prompt.sh` and `on-stop.sh`
3. **Single jq state read** (option 3) — straightforward, ~300ms saved per user-prompt hook
4. **Single jq config read** (option 4) — same pattern as #3
5. **Test parallelization** (option 6) — only if tests still feel slow after 1-4

After steps 1-4, expected test runtime: **~1.5 min** (down from 4 min). Live hook latency: **~50-150ms** (down from ~200-500ms).

## Verification Approach

For each optimization step:
1. Run full test suite before the change, record real time
2. Apply the change
3. Run full test suite after, verify all 165 tests still pass
4. Compare timing
5. Commit if no regressions

For optimization #2 (awk consolidation), be especially careful:
- Awk regex syntax differs from grep -oiE in subtle ways (no `\b`, case sensitivity handling, etc.)
- Need to verify each signal still detects the same patterns
- Add new test cases for any edge cases the consolidation might affect

## Risks

- **Awk portability**: Windows bash environments may have different awk versions (gawk vs mawk vs busybox awk). Test on Git Bash specifically since that's the development environment.
- **Behavior drift**: Combining jq queries may change error handling — currently each query has its own `2>/dev/null || echo 0` fallback. The combined query needs equivalent defensive behavior.
- **State read TSV parsing**: Values containing whitespace would break `read` parsing. The current state fields are all numbers/short strings without whitespace, but this could break if a string field gains content with spaces in the future.

## What NOT to Optimize

- **The Layer 2 API analysis** (`on-user-prompt.sh` lines ~200-330) — this already only fires conditionally and the API call dominates its cost; bash overhead is negligible compared to network latency.
- **The introspection injection logic** — this is a one-shot per session and runs `cat <<EOF` blocks; not in the hot path.
- **Buffer file appends** — single jq invocation, fine as-is.
