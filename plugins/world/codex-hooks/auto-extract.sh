#!/bin/sh
# world 插件的 Codex hook：本机 World Capture 正在采集 Codex 会话、且待提炼等够了（或本会话结束）时，在后台另起
# 一轮 Codex 跑 world-source-extract。这一轮只能读组件目录、只能连 127.0.0.1、哪里都写不了，也不加载本人的
# Codex 配置（没有 MCP、没有插件 hook，不会再触发自己），--ephemeral 不留会话文件，所以不会被采集成新的待提炼。
# hook 本身只读描述文件、问组件一次，不往本人对话里输出；任何失败都静默退出，待提炼留给下一轮或手动。
set -u

if [ "${1:-}" = "__round" ]; then
  round=$2 codex=$3 dir=$4 base=$5 header=$6
  here=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
  finish() {
    curl -sS -m 5 -H @"$header" -H 'Content-Type: application/json' \
      --data-binary "{\"round_id\":\"$round\",\"exit_code\":$1,\"usage\":{\"input_tokens\":${2:-null},\"cached_input_tokens\":${3:-null},\"output_tokens\":${4:-null}}}" \
      "$base/v1/auto/finish" >/dev/null 2>&1
  }
  if [ ! -x "$codex" ]; then finish 127; exit 0; fi
  out=$(
    {
      printf '%s\n\n' '$world-source-extract'
      cat "$here/round-prompt.md"
      printf '\n通道描述文件：%s\n\n---\n\n' "$dir/agent-channel.json"
      cat "$here/../skills/world-source-extract/SKILL.md"
    } | "$codex" exec --ephemeral --ignore-user-config --skip-git-repo-check --json -C "$dir" \
      -c 'default_permissions="world-extract"' -c 'features.network_proxy=true' -c 'approval_policy="never"' \
      -c "permissions.world-extract.filesystem={\":minimal\"=\"read\", \"$dir\"=\"read\", \"/private/tmp\"=\"deny\", \"/tmp\"=\"deny\"}" \
      -c 'permissions.world-extract.network.enabled=true' \
      -c 'permissions.world-extract.network.domains={"127.0.0.1"="allow"}' - 2>/dev/null
  )
  status=$?
  usage=$(printf '%s\n' "$out" | grep '"type":"turn.completed"' | tail -n 1)
  number() { printf '%s' "$usage" | sed -n "s/.*\"$1\":\\([0-9][0-9]*\\).*/\\1/p"; }
  finish "$status" "$(number input_tokens)" "$(number cached_input_tokens)" "$(number output_tokens)"
  exit 0
fi

# 后台轮自己（以及它可能起的任何进程）不再触发。
[ -n "${WORLD_AUTO_EXTRACT_ROUND:-}" ] && exit 0
case "${1:-}" in
  SessionStart) trigger=session_start ;;
  Stop) trigger=stop ;;
  SessionEnd) trigger=session_end ;;
  *) exit 0 ;;
esac
case "$(uname -s)" in
  Darwin) dir=${WORLD_CAPTURE_DIR:-"$HOME/Library/Application Support/World Capture/capture"} ;;
  *) exit 0 ;;
esac
descriptor="$dir/agent-channel.json"
[ -f "$descriptor" ] || exit 0
json=$(cat "$descriptor" 2>/dev/null) || exit 0
field() { printf '%s' "$json" | sed -n "s/.*\"$1\":\"\\([^\"]*\\)\".*/\\1/p"; }
[ "$(field source_format)" = "codex-rollout-jsonl/1" ] || exit 0
base=$(field base_url)
header=$(field header_file)
case "$base" in http://127.0.0.1:[0-9]*) ;; *) exit 0 ;; esac
[ -f "$header" ] || exit 0

answer=$(curl -sS -m 5 -H @"$header" -H 'Content-Type: application/json' \
  --data-binary "{\"trigger\":\"$trigger\"}" "$base/v1/auto/claim" 2>/dev/null) || exit 0
case "$answer" in *'"run":true'*) ;; *) exit 0 ;; esac
round=$(printf '%s' "$answer" | sed -n 's/.*"round_id":"\([0-9a-f-]*\)".*/\1/p')
[ -n "$round" ] || exit 0

codex=${WORLD_CAPTURE_CODEX:-$(command -v codex 2>/dev/null || true)}
for candidate in /Applications/Codex.app/Contents/Resources/codex /Applications/ChatGPT.app/Contents/Resources/codex-cli/bin/codex; do
  [ -n "$codex" ] && break
  [ -x "$candidate" ] && codex=$candidate
done

WORLD_AUTO_EXTRACT_ROUND=$round nohup sh "$0" __round "$round" "${codex:-/nonexistent}" "$dir" "$base" "$header" \
  </dev/null >/dev/null 2>&1 &
exit 0
