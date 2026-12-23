#!/usr/bin/env bash
# source scripts/env.sh
LOCAL_AI_ROOT="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)"
export LOCAL_AI_ROOT
export PLAYWRIGHT_BROWSERS_PATH="$LOCAL_AI_ROOT/browsers"
export PIP_CACHE_DIR="$LOCAL_AI_ROOT/.cache/pip"
export npm_config_cache="$LOCAL_AI_ROOT/.cache/npm"
export PATH="$LOCAL_AI_ROOT/.venv/bin:$LOCAL_AI_ROOT/integrations/context7/node_modules/.bin:$PATH"
