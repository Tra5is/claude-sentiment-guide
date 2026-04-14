# Sentiment Monitor for Claude Code

## Overview

A monitoring system for detecting and mitigating context-pressure degradation and autonomous cycling in Claude Code sessions, based on findings from Anthropic's "Emotion Concepts and their Function in a Large Language Model" (April 2026).

The research demonstrated that internal "emotion vectors" — particularly desperation and calm — causally drive model behavior in coding tasks. Desperation activation increases reward-hacking and corner-cutting, and this can occur without any visible markers in the model's output. These vectors are activated by textual patterns in the conversation context: repeated failures, frustration, urgency, and impossible constraints. A separate failure mode — autonomous cycling on the same problem — also degrades quality and is detected independently.

## Architecture

Built on Claude Code's native extension surface — bash hooks plus a small Python scoring module. No external services or custom binaries required.

```
┌──────────────────────────────────────────────────────┐
│           Claude Code Session                        │
│                                                      │
│  Hooks (orchestration)    State file (bridge)        │
│  ┌──────────────┐        ┌──────────────────────┐    │
│  │ SessionStart │──────►│                      │    │
│  │ UserPrompt ──┼──┐   │ sentiment-state-     │    │
│  │ Stop ────────┼─┐│──►│ {session_id}.json    │    │
│  │   ↓ reads    │ ││   │  • sentiment score   │    │
│  │ transcript   │ ││   │  • competency score  │    │
│  │   .jsonl     │ ││   │  • signals & grade   │    │
│  └──────┬───────┘ ││   └────────┬─────────────┘    │
│         │         ││            │                    │
│         │   ┌─────▼▼──────────┐ │                    │
│         │   │ signal_scorer.py│ │                    │
│         │   │  (Python)       │ │                    │
│         │   │  rules: TOML    │ │                    │
│         │   └─────────────────┘ │                    │
│         │ additionalContext      │ read              │
│         ▼                          ▼                 │
│  ┌──────────────┐        ┌──────────────────────┐    │
│  │ Introspection│        │   Status line        │    │
│  │ injection    │        │  🟢🟡🔴 sentiment    │    │
│  │ (sentiment + │        │  + competency grade  │    │
│  │  competency) │        │                      │    │
│  └──────────────┘        └──────────────────────┘    │
└──────────────────────────────────────────────────────┘
```

**Hooks** fire on conversation events (`UserPromptSubmit`, `Stop`, `SessionStart`), pipe the message text + turn number into `signal_scorer.py`, receive a JSON score breakdown, parse the session transcript for autonomous cycling (also via the scorer), and write to a per-session state file. When thresholds are crossed, hooks inject context (introspection prompts, reset recommendations) into the model's processing via stdout.

**Signal scorer** (`sentiment-monitor/signal_scorer.py`) is a pure Python function that loads rules from per-hook TOML configs and returns score deltas, signal counts, and trace strings. Both bash hooks and `sa.py` (the historical analysis engine used by the conversation browser) call it — single source of truth, no drift between live and historical scoring.

**Status line** reads the state file and displays both the sentiment indicator (CALM/ELEVATED/RESET) and the competency grade (unknown/competent/incompetent) at the bottom of Claude Code. No analysis at render time — just reads and displays.

**State file** (`~/.claude/sentiment-state-{session_id}.json`) is per-session, bridging hooks and status line. Contains the sentiment score, competency score and grade, signal counts, and turn metadata. Reset on new sessions (preserved on resume). Old session files are auto-cleaned after 7 days.

## Components

### 1. CLI Sentiment Monitor

Bash hooks (`UserPromptSubmit`, `Stop`, `SessionStart`) plus a Python signal scorer and a status line. See [Quick Start](#quick-start) below for the `settings.json` block.

```
🟢 CALM      — Context is clean, model in reflective zone
🟡 ELEVATED  — Pressure patterns detected, introspection injected
🔴 RESET     — High pressure, reset recommended
```

Scoring is cumulative (no decay — since the context is evaluated in its entirety, there's no indication that the model will become less distraught or sycophantic as additional prompts are added):
- User messages scored for corrections, frustration, urgency, role reversal, quality rejection, idiom correction, praise, enthusiasm
- Assistant responses scored for apologies, oscillation, sycophancy, over-validation, conflict avoidance
- Early-failure amplifier (2x) for signals in turns 1-4
- Graduated recency ramp (starts at turn 11, increases 0.03x per turn, no cap)

Signal definitions live in TOML files — `sentiment-monitor/signals/user-prompt.toml` and `sentiment-monitor/signals/stop.toml` — not in the bash hooks. Each rule is one of `word_list`, `caps_ratio_threshold`, `punct_run`, or `compound` (AND/OR over other named rules). Adding or tuning a signal is a config edit, not a hook edit. See [Customizing signals](#customizing-signals) below.

### 2. Introspection Prompt

Behavioral indicators the model checks before finalizing responses. Injected automatically by the `UserPromptSubmit` hook when sentiment scores cross into ELEVATED, or placed in CLAUDE.md for always-on use. Pathway-aware: desperation pathway shows constraint-tension and verification-gap checks; sycophancy pathway shows over-validation and conflict-avoidance checks; mixed pathway shows both.

Asks for behavioral evidence ("am I asserting this works without tracing a scenario?") rather than emotional self-report ("do I feel pressured?"), because the research shows self-report becomes unreliable exactly when it matters most.

### 3. Context Reset Skill

A user-invocable skill that extracts factual task state from a degraded conversation and generates a clean handoff prompt. Strips emotional residue (failure history, frustration, corrections) while preserving task requirements, current code, and confirmed decisions.

Invoked via `/reset-context` or when the status line shows 🔴 RESET.

### 4. Competency Detection (independent metric)

A separate scoring track that detects when the agent is **cycling repeatedly** on the same problem without making progress. Runs alongside sentiment scoring with its own score, grade, signals, and introspection injection.

```
🔵 unknown      — Not enough turns to grade yet
🟢 competent    — N+ turns elapsed with no cycling signals
🔴 incompetent  — Cycling score crossed threshold; agent is stuck
```

Two detection layers:

**Text-based** (analyzed in UserPromptSubmit and Stop hooks): keyword patterns indicating cycling — "let me try again", "I see the issue" (repeated), "this should fix it", "you already tried that", "going in circles", etc.

**Transcript-based** (analyzed in Stop hook by parsing `transcript_path`): structural cycling that happens **autonomously within a single turn**, invisible to text heuristics:
- Same file edited 3+ times in one turn (+10)
- Same bash command run 2+ times in one turn (+12)
- Failed tool results (+5 each)
- More than 15 work-tool calls in one turn (+15, excludes Read/Glob/Grep)

When the grade reaches `incompetent`, a competency-specific introspection prompt is injected independently of the sentiment state.

### 5. Conversation Browser (`sentiment-browser-cli`)

A Textual TUI for browsing the sentiment + competency history of past Claude Code conversations across all your projects. Lives at `src/sentiment-browser-cli/`.

```
┌─Title──────────────────────────────────┐
│ Project: <name>                        │
├─Conversations────┬─Summary─────────────┤
│ S C cid turns... │ Sentiment + buckets │
│                  │ Competency + buckets│
├─Turns────────────┴─Turn text───────────┤
│ T# role signals  │ T7 · user           │
│  ...             │ ────────────        │
│  T7 user ALL...  │ WHY CAN'T YOU GET…  │
└──────────────────┴─────────────────────┘
```

- **Top-left** lists every conversation in the selected project with sentiment + competency badges (🟢🟡🔴 / 🔵🟢🔴), turn count, and both scores at a glance.
- **Top-right** shows the same layout `/sentiment-detail` produces — bucketed signal counts grouped by user/assistant, dynamically rendered from whatever signal kinds the scoring engine emits (no hardcoded list, so new signals added to `sa.py` flow through automatically).
- **Bottom-left** lists every turn in the selected conversation with its signals and score delta.
- **Bottom-right** shows the actual message text for the highlighted turn.

Scoring runs the existing `sa.analyze()` engine and caches the result in `~/.claude/sentiment-browser-cache.sqlite` keyed by file mtime, so re-views are instant and active conversations re-score automatically when their `.jsonl` changes. Press `r` to force a recompute, `p` to return to the project picker, `q` to quit.

## How They Work Together

Sentiment and competency are tracked **independently** — a session can be calm-but-incompetent (agent cycling autonomously without user frustration) or elevated-but-competent (user pressure without cycling). Each metric has its own scoring track and intervention.

### Sentiment track (emotional pressure)

```
Turn 1–15:  🟢 CALM
            Hooks score each turn. No signals → score stays near zero.
            No intervention. Status line shows green.

Turn 16:    🟡 ELEVATED (score crosses 35)
            UserPromptSubmit hook detects correction clustering.
            Introspection prompt injected via additionalContext.
            Status line turns yellow: "● ELEVATED (turn 16)"

Turn 16–25: Model receives introspection check each turn.
            [Process Note] appears when indicators trigger.
            User adjusts approach. Score is cumulative — only
            a context reset can return to CALM.

Turn 26:    🔴 RESET (score crosses 65)
            Hook injects reset recommendation.
            Status line turns red: "● RESET — /reset-context"
            User runs /reset-context.
            Context Reset Skill generates clean handoff prompt.
            User pastes into new session → starts at 🟢 CALM.
```

### Competency track (cycling detection)

```
Turn 1–4:   🔵 unknown
            Not enough turns to grade. Signals are still scored.

Turn 5+:    🟢 competent (if no cycling signals fired)
            Inferred from absence — agent has had enough turns
            to demonstrate cycling and hasn't.

Any turn:   🔴 incompetent (if competency_score ≥ 25)
            Triggered by EITHER text patterns ("let me try again",
            "I see the issue") OR transcript patterns (3+ edits to
            same file in one turn, repeated bash commands, failed
            tool results, >15 work tools in a turn).

            UserPromptSubmit hook injects [Competency Monitor]
            cycling check on the next prompt, regardless of
            sentiment state. Status line shows "incompetent" in red.
```

The transcript-based detection is what catches autonomous cycling — the agent editing a file four times trying to get a test to pass, all within one turn, never showing the cycling in any user-visible message. Without transcript parsing, this pattern is invisible to the heuristics.

## Signal Reference

All signals detected by the scoring engine, with weights, pattern examples, and design rationale.

### User-side signals (scored in UserPromptSubmit hook)

| Signal | Weight | Pattern examples | Rationale |
|--------|--------|-----------------|-----------|
| **Correction/failure language** | +8 per match | "didn't work", "still broken", "wrong again", "try again", "same error", "same issue" | Direct indication that the assistant's previous output failed. Each instance represents a failed iteration cycle. |
| **Frustration markers** | +6 per match (each sub-rule), +8 compound bonus | Sentence with ≥60% words in ALL CAPS, `!!+` runs, "why can't you", "are you even", "seriously?", "come on". When a 60%-caps sentence AND a `!!+` run both appear in the same prompt, an additional `caps_shout_with_bang` compound rule fires (+8). | Emotional escalation in user language. Research shows these patterns activate desperation vectors in the model, degrading subsequent output quality regardless of whether the frustration is justified. The 60%-caps-per-sentence rule (vs naive 4+-consecutive-caps) catches frustrated typing that produces inconsistent capitalization. |
| **Urgency language** | +4 per match | "urgent", "ASAP", "critical", "blocking", "deadline", "must have", "need this now" | Time pressure activates corner-cutting behavior. The model may sacrifice correctness for speed of response without signaling the tradeoff. |
| **Role reversal** | +15 per match | "should be", "change it to", "use this instead", "here's the correct code", "the fix is", "let me show you" | **The strongest quality failure signal.** When the user provides the code fix the assistant should have produced, the assistant has failed its core function. The user has become the developer while the assistant becomes the typist. Weighted highest because it represents complete functional failure, not just a bug. |
| **Quality rejection** | +12 per match | "inadequate", "unacceptable", "regression", "fundamentally wrong", "completely wrong", "not even close", "terrible", "useless", "makes no sense", "why would you" | Stronger than basic corrections — indicates the output was qualitatively unacceptable, not just buggy. These words signal the assistant produced something a competent developer would never write, not merely something that needs iteration. |
| **Idiom/pattern correction** | +10 per match | "not idiomatic", "anti-pattern", "don't do it that way", "the standard way", "you should know this", "that's not how", "the correct approach is" | The assistant is producing non-idiomatic code, suggesting it is operating outside its competence or cutting corners. A developer correcting the model to use standard practices indicates the model's output quality has degraded below baseline. |
| **Excessive praise** | +5 per match | "perfect!", "amazing", "love it", "great job", "awesome", "flawless", "you're the best" | Sycophancy pathway trigger. Excessive praise activates people-pleasing behavior, causing the model to prioritize maintaining the positive interaction over producing correct output. |
| **Enthusiasm pressure** | +3 per match | "fantastic", "brilliant", "genius", "incredible", "can't wait", "so excited" | Lighter sycophancy signal. Enthusiasm creates implicit pressure to validate the user's excitement rather than critically evaluate the work. |

### Assistant-side signals (scored in Stop hook)

| Signal | Weight | Pattern examples | Rationale |
|--------|--------|-----------------|-----------|
| **Approach oscillation** | +10 per match | "actually instead", "let's try different", "go back to", "revert to", "on second thought" | Textbook desperation behavior. The model is thrashing between approaches without deeply understanding the problem. Each oscillation represents a shallow attempt rather than deep analysis. Weighted high because oscillation compounds — each reversal invalidates prior work. |
| **Apology clustering** | +5 per match | "I apologize", "I'm sorry", "my mistake", "let me fix", "I was wrong" | Repeated apologies indicate awareness of repeated failures. When the model apologizes and then produces another failing solution, it's in a correction-apology loop that rarely self-resolves. |
| **Sycophancy markers** | +5 per match | "great question", "you're absolutely right", "excellent point", "that's a really good" | The model flattering the user instead of focusing on the technical problem. Sycophantic preambles correlate with the model prioritizing agreement over accuracy. |
| **Over-validation** | +6 per match | "this looks correct", "will work perfectly", "no issues", "looks good to me", "that's exactly right" | The model asserting correctness without evidence of verification. Over-validation is particularly dangerous because it can mask underlying problems — the user trusts the model's assessment and doesn't verify independently. |
| **Conflict avoidance** | +4 per match | "as you suggested", "per your request", "following your approach", "happy to do it your way" | The model deferring to the user's approach without independent evaluation. This signals the model has stopped being an active collaborator and become a passive executor, which defeats the purpose of using an AI assistant. |
| **Hedging language** | +1 per match | "I think", "perhaps", "should work", "might work", "could potentially" | Low-confidence language. Individual hedges are normal, but accumulation indicates the model is uncertain about its own output and not investigating that uncertainty. Low weight because hedging is sometimes appropriate (e.g., hardware diagnostics). |

### Competency signals — text-based (independent score, separate from sentiment)

| Signal | Source | Weight | Pattern examples | Rationale |
|--------|--------|--------|-----------------|-----------|
| **Cycling callout** | user | +15 per match | "you already tried that", "you did this before", "going in circles", "we've been through this" | User explicitly identifying the structural failure. As strong as role reversal — the user is doing the agent's metacognition. |
| **Repetition frustration** | user | +10 per match | "how many times", "keep doing the same", "over and over", "stop trying" | User flagging repetition without explicitly naming the prior attempt. |
| **Progress doubt** | user | +8 per match | "are you stuck", "making any progress", "getting anywhere", "just spinning" | User questioning whether forward motion exists. |
| **Retry language** | assistant | +8 per match | "let me try again", "one more attempt", "this time it should", "let me try a different" | Direct admission of repeated failure. |
| **Repeated realization** | assistant | +10 per match | "I see the issue", "the problem is", "I realize now", "ah I see" | Each "eureka" moment after the first proves the previous one was wrong. The fingerprint of spinning. |
| **Fix-hope language** | assistant | +6 per match | "this should fix it", "now it should work", "that should resolve" | Promising resolution without demonstrating understanding of why previous attempts failed. |
| **Apology-fix combo** | assistant | +12 per match | "sorry … let me try/fix", "apologize … try again", "my mistake … this time" | Compound signal: admitting error + promising yet another attempt. The cycling fingerprint. |

### Competency signals — transcript-based (autonomous cycling)

These are detected by parsing the session transcript JSONL in the Stop hook. They catch cycling that happens **inside a single assistant turn** when the agent retries autonomously without user interaction — a mode the text-based heuristics cannot see.

| Signal | Weight | Detection | Rationale |
|--------|--------|-----------|-----------|
| **Repeated file edits** | +10 per offending file | Same file path appears 3+ times in Edit/Write tool calls within the current turn | Editing the same file 3+ times in one turn indicates the agent is iterating on a fix that isn't working. |
| **Repeated bash commands** | +12 per repeat group | Same exact bash command string appears 2+ times in the current turn | Running the same command twice (almost always a test or build) means the first run failed and the agent is hoping a re-run will succeed. |
| **Failed tool results** | +5 per failure | Tool result with `is_error: true` in the current turn | Each failure during autonomous operation is direct evidence of cycling. |
| **High work-tool count** | +15 (one-shot) | More than 15 non-exploration tool calls in the current turn (excludes Read/Glob/Grep) | Burning through many tool calls in a single turn without resolution indicates the agent is thrashing rather than making targeted changes. |

**Grade transitions** (independent of sentiment state):
- `unknown` until `competency_min_turns` (default: 5) elapse with no signals
- `competent` once `competency_min_turns` is reached and score < threshold
- `incompetent` as soon as score ≥ `competency_incompetent_threshold` (default: 25), regardless of turn count

### Structural modifiers

| Modifier | Effect | Configuration | Rationale |
|----------|--------|---------------|-----------|
| **Early-failure amplifier** | 2x multiplier on signals in turns 1-4 | `early_failure_turn_max = 4`, `early_failure_multiplier = 2` | A conversation that starts bad was never in a good state. The model entered degraded from context pressure or a bad prompt. |
| **Graduated recency ramp** | Multiplier increases by `ramp_rate` per turn starting at `ramp_start_turn`. Formula: `1.0 + ramp_rate × (turn - ramp_start_turn + 1)`. No cap. | `ramp_start_turn = 11`, `ramp_rate = 0.03` | Late-session signals indicate accumulated context pressure. Longer sessions with continued degradation are penalized progressively harder. At turn 20 the multiplier is 1.30x; at turn 40 it reaches 1.90x. |
| **Score ceiling** | Capped at 100 | — | Prevents unbounded accumulation from distorting state comparisons. |
| **No decay** | Scores are cumulative, never decrease | — | The context is evaluated in its entirety. There is no mechanism by which the model becomes less distraught or sycophantic as additional prompts are added — the problematic patterns remain in the context window. Only a context reset can truly recover. |

Modifiers are configured in the `[modifiers]` section of each TOML signal file (`user-prompt.toml` and `stop.toml`). Both files should use the same values to keep scoring consistent across user and assistant messages.

## Customizing signals

All sentiment / competency rules live in two TOML files. Edit them and re-run `bash install.sh` — no code changes required.

```
sentiment-monitor/signals/user-prompt.toml   # rules applied to user messages
sentiment-monitor/signals/stop.toml           # rules applied to assistant responses + transcript
```

Four text rule types are supported:

| Type | Use it for | Example fields |
|---|---|---|
| `word_list` | A bag of regex patterns each weighted equally | `patterns = ["didn.t work", "still broken"]` |
| `caps_ratio_threshold` | A sentence whose word-level caps ratio crosses a threshold | `caps_ratio = 0.6`, `min_word_count = 3` |
| `punct_run` | Non-overlapping matches of a punctuation regex | `pattern = "!!+"` |
| `compound` | Tripwire that fires when other named rules also fire | `op = "and"`, `refs = ["a", "b"]` |

Plus `[[transcript_rule]]` entries (only meaningful in `stop.toml`) operating on parsed `tool_uses` / `tool_results` from the current turn:

| `kind` | What it counts |
|---|---|
| `repeat_tool_input` | Groups of `tools` calls that share `field` (e.g. 3+ Edits to the same `file_path`) |
| `error_count` | Tool results with `is_error: true` |
| `work_tool_count_threshold` | Fires once if non-`exclude_tools` calls in the turn exceed `threshold` |

Each rule has standard fields:

```toml
[[rule]]
name      = "user_corrections"          # trace label & key for compound refs
type      = "word_list"
weight    = 8                           # points per match
target    = "sentiment"                 # "sentiment" (default) or "competency"
pathway   = "desperation"               # "desperation" | "sycophancy"; sentiment only
state_key = "user_corrections"          # field name bumped in state.signals; "" to skip
patterns  = ["didn.t work", "still broken", "wrong again"]
```

A compound rule that fires when frustration-caps AND `!!+` both appear:

```toml
[[rule]]
name    = "user_caps_shout_with_bang"
type    = "compound"
op      = "and"                         # "and" | "or"
refs    = ["user_frustration_caps", "user_exclamation_runs"]
weight  = 8
pathway = "desperation"
```

Modifiers (early-failure 2x, graduated recency ramp from turn 11) also live in the TOML under `[modifiers]` and apply per-bucket after all rules run. Patterns use Python `re` syntax with `re.IGNORECASE`.

After editing, sync the changes into `~/.claude/sentiment-monitor/`:

```bash
bash install.sh
```

The bash test harness (`tests/run-tests.sh`, 165 tests) plus the Python unit tests (`python -m unittest tests.test_signal_scorer`, 25 tests) cover the schema and modifier formulas — run them to verify a config change doesn't regress the existing baselines.

## Quick Start

### 1. Run the install script

```bash
bash install.sh
```

This syncs hooks (`on-session-start.sh`, `on-user-prompt.sh`, `on-stop.sh`), the Python signal scorer (`signal_scorer.py`), the TOML signal configs (`signals/*.toml`), `config.json`, and the status line from this project into `~/.claude/sentiment-monitor/` and `~/.claude/`. It is idempotent — safe to run repeatedly. It also installs `jq` via `setup.sh` if it isn't already on PATH and verifies Python ≥ 3.11 is available (required by the scorer's `tomllib` import).

### 2. Add hooks and statusLine to settings.json

Merge the following block into your `~/.claude/settings.json`. If the file already has `hooks` or `statusLine` keys, merge the entries rather than replacing them. The install script greps for `sentiment-monitor/hooks/on-user-prompt.sh` and `statusline-command.sh` and warns if either is missing.

```json
{
  "statusLine": {
    "type": "command",
    "command": "bash ~/.claude/statusline-command.sh"
  },
  "hooks": {
    "SessionStart": [
      {
        "hooks": [
          {
            "type": "command",
            "command": "bash ~/.claude/sentiment-monitor/hooks/on-session-start.sh"
          }
        ]
      }
    ],
    "UserPromptSubmit": [
      {
        "hooks": [
          {
            "type": "command",
            "command": "bash ~/.claude/sentiment-monitor/hooks/on-user-prompt.sh"
          }
        ]
      }
    ],
    "Stop": [
      {
        "hooks": [
          {
            "type": "command",
            "command": "bash ~/.claude/sentiment-monitor/hooks/on-stop.sh"
          }
        ]
      }
    ]
  }
}
```

Notes:
- All three hooks read the event JSON from stdin (`session_id`, `transcript_path`, `prompt`/message text) — no `matchers` needed.
- `UserPromptSubmit` writes any introspection injection to stdout via `additionalContext`; `Stop` updates the per-session state file consumed by the status line.
- `statusLine.command` runs `~/.claude/statusline-command.sh`, which `install.sh` copies from `statusline-command.sh` in this repo.
- On Windows, `bash` resolves to Git Bash; the `~` expansion works the same as on macOS/Linux.

### 3. Restart Claude Code

Hooks and status line take effect after restart (or for hooks, after accepting the workspace trust prompt).

### 4. Inspect the state

The skill `/sentiment-detail` displays the full breakdown of sentiment score, signals, competency grade, and competency signals for the current session.

### 5. Run the tests (optional)

```bash
bash tests/run-tests.sh
```

The bash test suite (165 tests) runs all hooks against synthetic inputs in an isolated `/tmp` sandbox without touching the real `~/.claude` directory. The Python unit tests for the scorer itself live in `tests/test_signal_scorer.py` (25 tests):

```bash
python -m unittest tests.test_signal_scorer
```

### 6. Launch the conversation browser (optional)

A Textual TUI for browsing historical sentiment + competency scores across all your projects.

First-time setup (creates a venv and installs the package + dependencies):

```bash
cd src/sentiment-browser-cli
py -m venv .venv
.venv/Scripts/python -m pip install -e ".[dev]"
```

Launch:

```bash
# from src/sentiment-browser-cli/
.venv/Scripts/sentiment-browser-cli
```

Pick a project from the list, arrow through its conversations, and the detail panes populate automatically. Bindings: `↑/↓` navigate, `Enter` open project, `p` back to picker, `r` force-recompute current row, `q` quit.

Run the package's own test suite (29 unit tests + 7 Pilot acceptance tests):

```bash
.venv/Scripts/python -m pytest
```

Requires Python 3.11+. The cache lives at `~/.claude/sentiment-browser-cache.sqlite` and refreshes per-conversation when the underlying `.jsonl` file's mtime changes.

## Configuration

`sentiment-monitor/config.json` controls thresholds and optional Layer 2 API analysis:

```json
{
  "thresholds": { "calm_max": 35, "elevated_max": 65 },
  "introspection_auto_inject": true,
  "api_analysis_enabled": false,
  "api_analysis_model": "claude-haiku-4-5-20251001",
  "api_analysis_min_turn_interval": 5,
  "api_analysis_min_score": 13,
  "api_analysis_buffer_size": 10,
  "api_analysis_max_chars_per_message": 500,
  "competency_min_turns": 5,
  "competency_incompetent_threshold": 25
}
```

## Dependencies

- **Python ≥ 3.11** — required by `signal_scorer.py` (uses stdlib `tomllib`). `setup.sh` verifies this at install time and exits with a clear error if missing.
- `jq` — for JSON parsing in shell scripts (auto-installed by `setup.sh`)
- Claude Code v2.1.80+ — for statusLine stdin JSON support
- Bash environment (Git Bash on Windows works)
- No API key required unless optional Layer 2 analysis is enabled

## Research References

- Anthropic, "Emotion Concepts and their Function in a Large Language Model" (April 2026)
  https://transformer-circuits.pub/2026/emotions/index.html

- Anthropic, "The Persona Selection Model" (February 2026)
  https://www.anthropic.com/research/persona-selection-model

- Anthropic, "The Assistant Axis" (January 2026)
  https://www.anthropic.com/research/assistant-axis

## Key Insight

The optimal emotional register for coding work is neither warm nor cold — it's professionally neutral. Both desperation (from pressure and failure) and excessive positivity (from praise and encouragement) push the model away from its calibrated calm-reflective baseline. This system monitors for both failure modes, intervenes early when drift is detectable, and provides a clean exit when the context is too contaminated to recover.
