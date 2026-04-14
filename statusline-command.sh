#!/usr/bin/env bash
input=$(cat)

# Parse JSON fields without jq using grep/sed
get_field() {
  echo "$input" | grep -o "\"$1\":[^,}]*" | head -1 | sed 's/^"[^"]*":\s*//;s/^"//;s/"$//'
}

model=$(get_field display_name)
[ -z "$model" ] && model="Unknown"

effort=$(get_field effortLevel)
if [ -z "$effort" ]; then
  effort=$(get_field effort_level)
fi

if [ -n "$effort" ]; then
  model_display="${model} (${effort})"
else
  model_display="$model"
fi

# Current directory (max 3 levels, prefix with ... if deeper)
cwd=$(get_field current_dir | sed 's/\\\\/\//g')
IFS='/' read -ra parts <<< "${cwd#/}"
num_parts=${#parts[@]}
if [ "$num_parts" -le 3 ]; then
  short_cwd="$cwd"
else
  short_cwd=".../${parts[$num_parts-3]}/${parts[$num_parts-2]}/${parts[$num_parts-1]}"
fi

# Git branch
branch=$(git -C "$cwd" --no-optional-locks rev-parse --abbrev-ref HEAD 2>/dev/null)
[ -z "$branch" ] && branch="no-branch"

# Code changes
git_status=$(git -C "$cwd" --no-optional-locks status --porcelain 2>/dev/null)
if [ -n "$git_status" ]; then
  modified=$(echo "$git_status" | grep -c '^\( M\|M \|MM\)' 2>/dev/null || echo 0)
  added=$(echo "$git_status" | grep -c '^A\|^??' 2>/dev/null || echo 0)
  deleted=$(echo "$git_status" | grep -c '^D\| D' 2>/dev/null || echo 0)
  changes=""
  [ "$modified" -gt 0 ] && changes="${changes}~${modified}"
  [ "$added" -gt 0 ] && changes="${changes}+${added}"
  [ "$deleted" -gt 0 ] && changes="${changes}-${deleted}"
  [ -z "$changes" ] && changes="clean"
else
  changes="clean"
fi

# Context remaining
remaining=$(get_field remaining_percentage)
if [ -n "$remaining" ]; then
  ctx="ctx:${remaining}% remaining"
else
  ctx="ctx:n/a"
fi

# Sentiment monitor state
JQ=$(command -v jq 2>/dev/null || echo "$HOME/.claude/sentiment-monitor/bin/jq")
session_id=$(get_field session_id)
sentiment_state_file="$HOME/.claude/sentiment-state-${session_id}.json"
sentiment_config="$HOME/.claude/sentiment-monitor/config.json"

# Project exemption: render 🙈 instead of any sentiment chip when this cwd
# is in exempted_project_paths. Done before reading state so stale state
# files from prior non-exempt sessions don't leak through.
# Prefix matching uses shell `case` to avoid MSYS path mangling on Git Bash.
sentiment_exempt=false
if [ -n "$cwd" ] && [ -f "$sentiment_config" ] && "$JQ" --version >/dev/null 2>&1; then
  exempt_list=$("$JQ" -r '.exempted_project_paths // [] | .[]' "$sentiment_config" 2>/dev/null)
  # Normalize backslashes in the exempt prefix to forward slashes so a single
  # entry like "C:\\repos\\local\\foo" matches the cwd format the statusline
  # sees here (the get_field+sed pipeline above already produces "C:/repos/...").
  while IFS= read -r exempt_prefix; do
    [ -z "$exempt_prefix" ] && continue
    exempt_norm=${exempt_prefix//\\//}
    case "$cwd" in
      "$exempt_norm"*) sentiment_exempt=true; break ;;
    esac
  done <<< "$exempt_list"
fi

if [ "$sentiment_exempt" = "true" ]; then
  sentiment="🙈"
elif [ -n "$session_id" ] && [ -f "$sentiment_state_file" ] && "$JQ" --version >/dev/null 2>&1; then
  sm_state=$("$JQ" -r '.state // "calm"' "$sentiment_state_file" 2>/dev/null)
  sm_turn=$("$JQ" -r '.turn_count // 0' "$sentiment_state_file" 2>/dev/null)
  comp_grade=$("$JQ" -r '.competency_grade // "unknown"' "$sentiment_state_file" 2>/dev/null)
  case "$sm_state" in
    calm)     sentiment="\033[32m● CALM\033[0m" ;;
    elevated) sentiment="\033[33m● ELEVATED\033[0m \033[2m(turn ${sm_turn})\033[0m" ;;
    reset)    sentiment="\033[31m● RESET\033[0m \033[2m/reset-context\033[0m" ;;
    *)        sentiment="● --" ;;
  esac
  if [ "$comp_grade" != "disabled" ]; then
    case "$comp_grade" in
      competent)   competency="\033[32mcompetent\033[0m" ;;
      incompetent) competency="\033[31mincompetent\033[0m" ;;
      *)           competency="\033[2munknown\033[0m" ;;
    esac
    sentiment="${sentiment} | ${competency}"
  fi
else
  sentiment=""
fi

if [ -n "$sentiment" ]; then
  printf "%s | %s | %s | %s | %b" "$model_display" "$changes" "$branch" "$ctx" "$sentiment"
else
  printf "%s | %s | %s | %s" "$model_display" "$changes" "$branch" "$ctx"
fi
