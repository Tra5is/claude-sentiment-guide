#!/bin/bash
# uninstall.sh — Remove sentiment-monitor from ~/.claude/
# Cleans up installed files, hooks, and settings entries.
# Does NOT touch this source repo — only the installed copy.
#
# Usage:
#   ./uninstall.sh                  # full uninstall
#   ./uninstall.sh --disable-competency  # only disable competency evaluation

set -e

INSTALL_DIR="$HOME/.claude/sentiment-monitor"
STATUSLINE_DST="$HOME/.claude/statusline-command.sh"
SETTINGS_FILE="$HOME/.claude/settings.json"
CONFIG_FILE="$INSTALL_DIR/config.json"
SKILLS=("context-reset" "sentiment-detail")

JQ_BIN=$(command -v jq 2>/dev/null || echo "$INSTALL_DIR/bin/jq")
if ! "$JQ_BIN" --version >/dev/null 2>&1; then
  JQ_BIN=""
fi

# ------------------------------------------------------------------
# --disable-competency: toggle the config flag and exit
# ------------------------------------------------------------------
if [ "${1:-}" = "--disable-competency" ]; then
  echo "[Sentiment Monitor] Disabling competency evaluation..."
  echo ""

  if [ -z "$JQ_BIN" ]; then
    echo "  ERROR  jq not found — cannot update config automatically" >&2
    echo "         Set \"competency_enabled\": false in $CONFIG_FILE manually." >&2
    exit 1
  fi

  if [ ! -f "$CONFIG_FILE" ]; then
    echo "  ERROR  Config not found at $CONFIG_FILE" >&2
    echo "         Is the sentiment monitor installed? Run install.sh first." >&2
    exit 1
  fi

  CURRENT=$("$JQ_BIN" -r '.competency_enabled // true' "$CONFIG_FILE")
  if [ "$CURRENT" = "false" ]; then
    echo "  OK     competency already disabled"
  else
    "$JQ_BIN" '.competency_enabled = false' "$CONFIG_FILE" > "${CONFIG_FILE}.tmp" \
      && mv "${CONFIG_FILE}.tmp" "$CONFIG_FILE"
    echo "  DONE   competency_enabled set to false in config.json"
    echo ""
    echo "Restart Claude Code to pick up the change."
  fi
  exit 0
fi

# ------------------------------------------------------------------
# Full uninstall
# ------------------------------------------------------------------
removed=0
skipped=0

remove_path() {
  local path="$1" label="$2"
  if [ -e "$path" ]; then
    rm -rf "$path"
    echo "  DEL   $label"
    removed=$((removed + 1))
  else
    echo "  SKIP  $label (not found)"
    skipped=$((skipped + 1))
  fi
}

echo "[Sentiment Monitor] Uninstalling from $HOME/.claude/"
echo ""

# 1. Remove installed directory
echo "Monitor files:"
remove_path "$INSTALL_DIR" "sentiment-monitor/"
echo ""

# 2. Remove status line script
echo "Status line:"
remove_path "$STATUSLINE_DST" "statusline-command.sh"
echo ""

# 3. Remove skills
echo "Skills:"
for skill in "${SKILLS[@]}"; do
  remove_path "$HOME/.claude/skills/$skill" "skills/$skill/"
done
echo ""

# 4. Remove session state/buffer files
echo "Session data:"
state_count=0
for f in "$HOME"/.claude/sentiment-state-*.json "$HOME"/.claude/sentiment-turnlog-*.jsonl "$HOME"/.claude/sentiment-monitor/buffer-*.jsonl; do
  if [ -e "$f" ]; then
    rm -f "$f"
    state_count=$((state_count + 1))
  fi
done
if [ "$state_count" -gt 0 ]; then
  echo "  DEL   $state_count session file(s)"
  removed=$((removed + 1))
else
  echo "  SKIP  no session files found"
  skipped=$((skipped + 1))
fi
echo ""

# 5. Clean settings.json
echo "Settings:"
if [ -z "$JQ_BIN" ]; then
  echo "  WARN  jq not found — cannot clean settings.json automatically"
  echo "        Manually remove the SessionStart, UserPromptSubmit, Stop hooks"
  echo "        and the statusLine entry from: $SETTINGS_FILE"
elif [ ! -f "$SETTINGS_FILE" ]; then
  echo "  SKIP  $SETTINGS_FILE (not found)"
else
  UPDATED=$("$JQ_BIN" '
    # Remove hook arrays that reference sentiment-monitor
    (.hooks.SessionStart // []) |= map(select(.hooks | all(.command | test("sentiment-monitor") | not))) |
    (.hooks.UserPromptSubmit // []) |= map(select(.hooks | all(.command | test("sentiment-monitor") | not))) |
    (.hooks.Stop // []) |= map(select(.hooks | all(.command | test("sentiment-monitor") | not))) |

    # Remove empty hook arrays
    if (.hooks.SessionStart | length) == 0 then del(.hooks.SessionStart) else . end |
    if (.hooks.UserPromptSubmit | length) == 0 then del(.hooks.UserPromptSubmit) else . end |
    if (.hooks.Stop | length) == 0 then del(.hooks.Stop) else . end |

    # Remove hooks object if empty
    if (.hooks | length) == 0 then del(.hooks) else . end |

    # Remove statusLine if it references statusline-command.sh
    if (.statusLine.command // "" | test("statusline-command")) then del(.statusLine) else . end
  ' "$SETTINGS_FILE")

  if [ "$UPDATED" = "$(cat "$SETTINGS_FILE")" ]; then
    echo "  OK    settings.json (no sentiment-monitor entries found)"
    skipped=$((skipped + 1))
  else
    printf '%s\n' "$UPDATED" > "$SETTINGS_FILE"
    echo "  CLEAN settings.json (removed hooks and statusLine)"
    removed=$((removed + 1))
  fi
fi
echo ""

# Summary
echo "---"
echo "Uninstalled: $removed item(s) removed, $skipped already absent."
if [ "$removed" -gt 0 ]; then
  echo "Restart Claude Code to pick up the changes."
fi
