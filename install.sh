#!/bin/bash
# install.sh — Sync sentiment-monitor from project to ~/.claude/
# Idempotent: safe to run repeatedly. Shows what changed.

set -e

PROJECT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
INSTALL_DIR="$HOME/.claude/sentiment-monitor"
STATUSLINE_SRC="$PROJECT_DIR/statusline-command.sh"
STATUSLINE_DST="$HOME/.claude/statusline-command.sh"
SETTINGS_FILE="$HOME/.claude/settings.json"

changed=0
skipped=0

copy_if_changed() {
  local src="$1" dst="$2" label="$3"
  if [ ! -f "$src" ]; then
    echo "  SKIP  $label (source missing: $src)"
    return
  fi
  mkdir -p "$(dirname "$dst")"
  if [ -f "$dst" ] && diff -q "$src" "$dst" >/dev/null 2>&1; then
    echo "  OK    $label (up to date)"
    skipped=$((skipped + 1))
  else
    cp "$src" "$dst"
    chmod +x "$dst" 2>/dev/null || true
    if [ -f "$dst" ]; then
      echo "  COPY  $label"
      changed=$((changed + 1))
    else
      echo "  FAIL  $label" >&2
      exit 1
    fi
  fi
}

echo "[Sentiment Monitor] Installing from $PROJECT_DIR"
echo ""

# 1. Hooks
echo "Hooks:"
for hook in on-session-start.sh on-stop.sh on-user-prompt.sh; do
  copy_if_changed \
    "$PROJECT_DIR/sentiment-monitor/hooks/$hook" \
    "$INSTALL_DIR/hooks/$hook" \
    "hooks/$hook"
done
echo ""

# 2. Config
# Config is normally a straight copy from the shipped version. The one
# exception: `exempted_project_paths` is user-managed (per-machine list of
# project directories where the monitor is silenced) and must survive a
# reinstall. We merge it from the existing installed config when present.
echo "Config:"
CONFIG_SRC="$PROJECT_DIR/sentiment-monitor/config.json"
CONFIG_DST="$INSTALL_DIR/config.json"
JQ_BIN=$(command -v jq 2>/dev/null || echo "$INSTALL_DIR/bin/jq")
if [ -f "$CONFIG_DST" ] && "$JQ_BIN" --version >/dev/null 2>&1; then
  PRESERVED=$("$JQ_BIN" -c '.exempted_project_paths // []' "$CONFIG_DST" 2>/dev/null)
  if [ -z "$PRESERVED" ]; then PRESERVED="[]"; fi
  MERGED=$("$JQ_BIN" --argjson list "$PRESERVED" '.exempted_project_paths = $list' "$CONFIG_SRC")
  mkdir -p "$(dirname "$CONFIG_DST")"
  if [ "$MERGED" = "$(cat "$CONFIG_DST")" ]; then
    echo "  OK    config.json (up to date, exempted_project_paths preserved)"
    skipped=$((skipped + 1))
  else
    printf '%s\n' "$MERGED" > "$CONFIG_DST"
    echo "  COPY  config.json (exempted_project_paths preserved)"
    changed=$((changed + 1))
  fi
else
  copy_if_changed "$CONFIG_SRC" "$CONFIG_DST" "config.json"
fi
echo ""

# 2b. Signal scorer + TOML signal definitions
echo "Signal scorer:"
copy_if_changed \
  "$PROJECT_DIR/sentiment-monitor/signal_scorer.py" \
  "$INSTALL_DIR/signal_scorer.py" \
  "signal_scorer.py"
for toml in user-prompt.toml stop.toml; do
  copy_if_changed \
    "$PROJECT_DIR/sentiment-monitor/signals/$toml" \
    "$INSTALL_DIR/signals/$toml" \
    "signals/$toml"
done
echo ""

# 2c. Skills
echo "Skills:"
if [ -d "$PROJECT_DIR/skills" ]; then
  for skill_dir in "$PROJECT_DIR"/skills/*/; do
    [ -d "$skill_dir" ] || continue
    skill_name="$(basename "$skill_dir")"
    for skill_file in "$skill_dir"*; do
      [ -f "$skill_file" ] || continue
      rel="$(basename "$skill_file")"
      copy_if_changed \
        "$skill_file" \
        "$HOME/.claude/skills/$skill_name/$rel" \
        "skills/$skill_name/$rel"
    done
  done
else
  echo "  SKIP  no skills/ directory in project"
fi
echo ""

# 3. Setup script
echo "Setup:"
copy_if_changed \
  "$PROJECT_DIR/sentiment-monitor/setup.sh" \
  "$INSTALL_DIR/setup.sh" \
  "setup.sh"
echo ""

# 4. Status line
echo "Status line:"
copy_if_changed \
  "$STATUSLINE_SRC" \
  "$STATUSLINE_DST" \
  "statusline-command.sh"
echo ""

# 5. jq dependency
echo "Dependencies:"
if command -v jq >/dev/null 2>&1 || [ -f "$INSTALL_DIR/bin/jq.exe" ] || [ -f "$INSTALL_DIR/bin/jq" ]; then
  echo "  OK    jq available"
else
  echo "  RUN   setup.sh (installing jq)"
  bash "$INSTALL_DIR/setup.sh"
fi
echo ""

# 6. Check settings.json hooks
echo "Settings:"
if [ -f "$SETTINGS_FILE" ]; then
  # Check if hooks are already configured by looking for our hook paths
  if grep -q "sentiment-monitor/hooks/on-user-prompt.sh" "$SETTINGS_FILE" 2>/dev/null; then
    echo "  OK    hooks configured in settings.json"
  else
    echo "  WARN  hooks not found in $SETTINGS_FILE"
    echo "        Add these hooks manually or see README.md for configuration."
  fi
  if grep -q "statusline-command.sh" "$SETTINGS_FILE" 2>/dev/null; then
    echo "  OK    status line configured in settings.json"
  else
    echo "  WARN  status line not found in $SETTINGS_FILE"
    echo "        Add statusLine config manually or see README.md."
  fi
else
  echo "  WARN  $SETTINGS_FILE not found"
  echo "        Create it with hook configuration — see README.md."
fi
echo ""

# Summary
echo "---"
echo "Installed: $changed file(s) updated, $skipped unchanged."
if [ "$changed" -gt 0 ]; then
  echo "Restart Claude Code to pick up hook changes."
fi
