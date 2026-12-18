#!/bin/zsh
set -eu
cd "$(dirname "$0")"
./devops start
echo '在 Codex 里打开上面的地址即可。关闭此窗口不影响排队。'

