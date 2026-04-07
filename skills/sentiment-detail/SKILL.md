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

1. Find the current session's state file by listing files matching `~/.claude/sentiment-state-*.json` and selecting the most recently modified one (this is the current session).
2. Read the state file JSON.
3. Format and display the output as shown below. Use the actual values from the state file.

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
