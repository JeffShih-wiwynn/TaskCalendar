#!/usr/bin/env bash
set -euo pipefail

WORKTREE_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"

if [[ -n "${MAIN_REPO:-}" ]]; then
    SOURCE_REPO="$MAIN_REPO"
elif git_common_dir="$(git -C "$WORKTREE_DIR" rev-parse --git-common-dir 2>/dev/null)"; then
    if [[ "$git_common_dir" == /* ]]; then
        SOURCE_REPO="$(cd "$git_common_dir/.." && pwd)"
    else
        SOURCE_REPO="$(cd "$WORKTREE_DIR/$git_common_dir/.." && pwd)"
    fi
else
    SOURCE_REPO="/home/jeff/Projects/Calendar"
fi

if [[ "$SOURCE_REPO" == "$WORKTREE_DIR" ]]; then
    echo "Already inside the main repository ($WORKTREE_DIR); nothing to link."
    exit 0
fi

if [[ ! -d "$SOURCE_REPO" ]]; then
    echo "Error: main repository directory not found: $SOURCE_REPO" >&2
    exit 1
fi

link_if_missing() {
    local rel_path="$1"
    local src="$SOURCE_REPO/$rel_path"
    local dst="$WORKTREE_DIR/$rel_path"

    if [[ -e "$dst" || -L "$dst" ]]; then
        echo "Skip  $rel_path (already exists in worktree)"
        return 0
    fi

    if [[ ! -e "$src" ]]; then
        echo "Skip  $rel_path (not found in main repo: $src)"
        return 0
    fi

    mkdir -p "$(dirname "$dst")"
    ln -s "$src" "$dst"
    echo "Link  $rel_path -> $src"
}

echo "Setting up worktree: $WORKTREE_DIR"
echo "Using main repo:     $SOURCE_REPO"

link_if_missing "backend/.venv"
link_if_missing "backend/.env"
link_if_missing "frontend/node_modules"
link_if_missing "mcp_server/.venv"

echo "Done."
