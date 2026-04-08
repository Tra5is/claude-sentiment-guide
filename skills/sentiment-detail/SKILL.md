---
name: sentiment-detail
description: Display the full sentiment monitor breakdown including scores, signal counts, state, and recommendations. Use when the user asks to see sentiment details, check context pressure, or inspect the monitor state.
disable-model-invocation: true
user-invocable: true
allowed-tools: Bash Read Glob
---

# Sentiment Detail

Display the sentiment monitor status for the current session.

## Instructions

0. **Project exemption check.** Run `pwd` to get the current working directory, then read `~/.claude/sentiment-monitor/config.json` and check if any string in `.exempted_project_paths` is a prefix of `pwd`. Prefix matching uses shell `case` (not jq's `startswith`) to sidestep MSYS path mangling on Git Bash:
   ```bash
   JQ=$(command -v jq || echo ~/.claude/sentiment-monitor/bin/jq)
   CWD=$(pwd)
   EXEMPT=false
   while IFS= read -r prefix; do
     [ -z "$prefix" ] && continue
     case "$CWD" in "$prefix"*) EXEMPT=true; break ;; esac
   done <<< "$("$JQ" -r '.exempted_project_paths // [] | .[]' ~/.claude/sentiment-monitor/config.json 2>/dev/null)"
   echo "$EXEMPT"
   ```
   If the result is `true`, print the block below and stop — do NOT continue with the rest of the steps:
   ```
   🙈 Sentiment Monitor — Exempt
   ─────────────────────────────
   This project is in `exempted_project_paths` in
   ~/.claude/sentiment-monitor/config.json. No scoring is performed.
   ```

1. Find the current session's state file by listing files matching `~/.claude/sentiment-state-*.json` and selecting the most recently modified one (this is the current session). Extract the `<session_id>` from the filename.
2. Read the state file JSON.
3. **Detect mid-session install / resume gap.** Locate the transcript JSONL for this session by globbing `~/.claude/projects/*/<session_id>.jsonl` (there will be at most one match). Count user prompt entries in it with: `JQ=$(command -v jq || echo ~/.claude/sentiment-monitor/bin/jq); "$JQ" -c 'select(.type=="user" and (.message.content | type=="string"))' <file> | wc -l` (the fallback path mirrors what the hook uses; string-content filter excludes tool_result entries). Compare against `turn_count` from the state file:
   - If `transcript_user_count > turn_count + 1`, the hook was installed or wired mid-session and prior prompts were never scored. Prepend this warning to the output:
     ```
     ⚠ Hook installed mid-session: transcript has [N] user prompts but only [M] were scored.
       Prior turns are invisible to the monitor. Scores reflect post-install activity only.
     ```
   - If the transcript file is missing, skip this check silently.
4. Format and display the output as shown below. Use the actual values from the state file.

```
Sentiment Monitor — Detail
──────────────────────────
State:   [icon] [STATE]       Score: [score]/100      Turn: [turn]
Pathway: [dominant_pathway or "none detected"]

User signals (desperation)       User signals (sycophancy)
  Corrections:     [N]             Excessive praise:  [N]
  Frustration:     [N]             Enthusiasm:        [N]
  Urgency:         [N]

Assistant signals (desperation)  Assistant signals (sycophancy)
  Oscillations:    [N]             Sycophancy:        [N]
  Apologies:       [N]             Over-validation:   [N]
                                   Conflict avoidance:[N]

Introspection injected: [turn N, or "not yet"]
API analysis: [last turn N, delta +N (signal, pathway), or "disabled" / "not yet"]

Competency
──────────
Grade: [icon] [GRADE]       Score: [competency_score]/100

User signals                     Assistant signals (text)
  Cycling callout:     [N]         Retry language:      [N]
  Repetition frust:    [N]         Repeated realization:[N]
  Progress doubt:      [N]         Fix-hope:            [N]
                                   Apology-fix combo:   [N]

Assistant signals (transcript)
  Repeated file edits: [N]         Failed tool results: [N]
  Repeated bash cmds:  [N]         High tool-count turns:[N]

Recommendation: [based on current state]
```

Use these emoji indicators for competency grade:
- 🔵 unknown → "Not enough data yet."
- 🟢 competent → "No cycling detected."
- 🔴 incompetent → "Cycling detected. Consider resetting context."

Use these emoji indicators and recommendations:
- 🟢 CALM → "No intervention needed."
- 🟡 ELEVATED → "Consider neutral reframing. Introspection prompt is active."
- 🔴 RESET → "Run /reset-context to generate a clean handoff prompt."
