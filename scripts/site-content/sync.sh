#!/usr/bin/env bash
# 홈페이지 자료를 읽어 ir-data 브랜치에 저장한다. 바뀐 것이 없으면 아무것도 하지 않는다.
set -euo pipefail
here=$(cd "$(dirname "$0")" && pwd)
branch=ir-data
work=$(mktemp -d)
if git fetch -q --depth=1 origin "$branch" 2>/dev/null; then
  git worktree add -q -B "$branch" "$work" FETCH_HEAD
elif git ls-remote --exit-code --heads origin "$branch" >/dev/null; then
  echo "::error::$branch 브랜치를 받지 못했습니다."; exit 1
else
  git worktree add -q --detach "$work"
  git -C "$work" checkout -q --orphan "$branch"
  git -C "$work" rm -rfq .
fi

python3 "$here/build.py" "$work/site-content.json" "$@"
[ -f "$work/site-content.json" ] || exit 0
# 자료 브랜치는 Vercel 이 배포하지 않게 한다
echo '{"git":{"deploymentEnabled":false}}' > "$work/vercel.json"

git -C "$work" add -A
if git -C "$work" diff --cached --quiet; then echo "바뀐 자료가 없습니다."; exit 0; fi
git -C "$work" -c user.name='github-actions[bot]' -c user.email='41898282+github-actions[bot]@users.noreply.github.com' \
  commit -qm "홈페이지 자료 갱신"
git -C "$work" push -q origin "HEAD:refs/heads/$branch"
echo "자료를 갱신했습니다."
