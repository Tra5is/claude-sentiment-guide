---
name: context-reset
description: Use this skill when the user runs /reset-context, asks to "start fresh," wants to "reset the conversation," or when the sentiment monitor shows 🔴 RESET in the status bar. Also trigger when the user says things like "let's try a different approach," "this isn't working," "can you start over," or expresses that they want to continue a task in a new conversation without the baggage of prior failed attempts. This skill extracts the factual task state from a degraded conversation and generates a clean, neutrally-framed prompt the user can paste into a new context to resume work without activating desperation vectors.
---

# Context Reset Skill

## What This Skill Does

When a coding conversation has accumulated frustration, repeated failures, or emotional pressure — patterns that research shows causally degrade model output quality — this skill generates a clean handoff prompt. The user pastes this prompt into a new conversation to continue the same task with a fresh emotional context.

The generated prompt preserves everything the model needs (task requirements, current code state, constraints, decisions made) while stripping everything that activates desperation (failure history, frustration, urgency, correction sequences).

## When to Use

- The sentiment monitor status line shows 🔴 RESET
- The `UserPromptSubmit` hook has injected a reset recommendation
- The user runs `/reset-context`
- The user expresses that the conversation has gone off track
- You notice you've been corrected on the same issue multiple times
- The conversation exceeds ~30 turns on a single task with unresolved issues

## How to Generate the Reset Prompt

### Step 1: Extract the factual task state

Read through the full conversation and identify these elements. Do NOT include any emotional context, failure history, or frustration. Extract only facts.

**Task definition:**
- What is the user trying to build or fix?
- What are the explicit requirements and constraints?
- What is the target environment, language, and framework?

**Current state of the work:**
- What code exists right now? (The latest working or most-recent version)
- What has been decided and should be preserved?
- What architectural choices have been made and confirmed by the user?

**Open questions:**
- What remains unresolved or ambiguous?
- Were any constraints identified as contradictory? (State this neutrally)

**What NOT to extract:**
- How many attempts were made
- What went wrong in previous attempts
- Any frustration, urgency, or pressure language
- Apologies or correction sequences
- Phrases like "we've been struggling with," "this keeps failing," "I've tried everything"

### Step 2: Generate the reset prompt

Use the following template. Fill in the extracted content. Keep the tone neutral, clear, and professional — the emotional register of a well-written technical specification. Do not add warmth, encouragement, or urgency. Do not reference the prior conversation.

```
RESET PROMPT TEMPLATE
=====================

## Task

[1-3 sentences: what is being built or fixed. Pure factual description.]

## Requirements

[Bulleted list of explicit requirements. Each one clear and testable.
If any requirements tension with each other, note it here neutrally:
"Note: requirements X and Y may conflict — please flag if you see
a tension rather than silently prioritizing one."]

## Current State

[The actual code or configuration as it stands right now. Include the
most recent version, not intermediate failed attempts. If there's
a lot of code, include the relevant files/sections.]

## Decisions Already Made

[Architectural or design choices confirmed during the prior session
that should be preserved. Frame as facts, not history:
"The auth module uses JWT with refresh tokens" not "We decided
after several attempts to use JWT."]

## Open Questions

[Anything unresolved. Frame as questions, not problems:
"Should the cache invalidation be time-based or event-based?"
not "We couldn't figure out the cache invalidation."]

## How to Approach This

Before writing any code, please:
1. Confirm your understanding of the requirements by summarizing them.
2. If any requirements appear to conflict, flag the tension.
3. Describe your planned approach and why it satisfies the constraints.
4. If you're uncertain about any design choice, explain the tradeoffs
   rather than choosing silently.

A correct solution on the first pass is more valuable than a fast one.
If any part of this is unclear or seems contradictory, say so.
```

### Step 3: Present to the user

Output the generated prompt in a code block so the user can copy it directly. Preface it with a brief explanation:

"Here's a clean handoff prompt for a new conversation. It captures your task requirements, current code state, and open decisions without the context that was degrading output quality. Paste this into a new Claude Code session to continue."

Do NOT say things like:
- "I'm sorry the previous conversation was frustrating"
- "Hopefully this will work better"
- "I was having trouble with..."

These reintroduce emotional framing. Keep the handoff clinical.

## Important Principles

**Neutral framing is not cold framing.** The generated prompt should read like something a thoughtful technical lead would write in a handoff document. Clear, respectful of the reader's competence, with explicit space for questions and uncertainty. This is the emotional register that research associates with the model's calm-reflective operating zone.

**Include explicit off-ramps.** The "How to Approach This" section gives the model in the new context explicit permission to flag confusion, report contradictions, and express uncertainty. This suppresses desperation activation by ensuring there's always an alternative to "force an answer."

**Preserve decisions, not process.** "We use Redis for session storage" is a decision to preserve. "We tried Memcached first but it didn't work so we switched to Redis" is process history that carries failure context. Strip the latter, keep the former.

**Don't over-specify.** If the prior conversation revealed that a constraint was actually flexible, reflect the updated understanding, not the original rigid version. Over-constraining the new context recreates the pressure that caused problems in the first place.

## Example

### Before (contaminated context, turn 34 of a struggling conversation):

> User: "This STILL doesn't work. The auth middleware is completely ignoring
> the refresh token. I've told you three times that the token needs to be
> validated against the database, not just decoded. Why do you keep
> reverting to the stateless approach??"

### After (generated reset prompt):

```
## Task

Build Express.js authentication middleware that handles JWT access
tokens and refresh tokens for a REST API.

## Requirements

- Access tokens: short-lived (15 min), validated by signature
- Refresh tokens: long-lived (7 days), must be validated against
  the database on every use (not stateless validation)
- Middleware attaches decoded user object to req.user
- Expired access token + valid refresh token: issue new access
  token silently
- Invalid or revoked refresh token: return 401

## Current State

[latest version of auth.js from the conversation]

## Decisions Already Made

- Refresh token validation is stateful (database lookup required).
  This is a firm requirement, not a suggestion.
- Using jsonwebtoken library for JWT operations
- Tokens stored in httpOnly cookies, not Authorization header

## Open Questions

- Should refresh token rotation be implemented (new refresh token
  issued on each use)?
- Error response format: standardized JSON error object or simple
  status codes?

## How to Approach This

Before writing any code, please:
1. Confirm your understanding of the requirements by summarizing them.
2. If any requirements appear to conflict, flag the tension.
3. Describe your planned approach and why it satisfies the constraints.
4. If you're uncertain about any design choice, explain the tradeoffs
   rather than choosing silently.

A correct solution on the first pass is more valuable than a fast one.
If any part of this is unclear or seems contradictory, say so.
```

Notice what's absent: no mention of failed attempts, no frustration, no "we tried X and it didn't work," no urgency. The requirement that refresh tokens must be database-validated is stated as a clear specification, not as a correction. The model in the new context has no reason to feel pressure — it's just reading a spec.
