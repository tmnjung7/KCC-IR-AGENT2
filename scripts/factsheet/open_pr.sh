#!/usr/bin/env bash
# 바뀐 자료를 새 브랜치에 올리고 PR을 만든다.
set -euo pipefail
report="$RUNNER_TEMP/report.md"
git add -A -- '*.csv' upload
if git diff --cached --quiet; then
  echo "새로 반영할 자료가 없습니다." | tee -a "$GITHUB_STEP_SUMMARY"
  exit 0
fi
if [ "$GITHUB_EVENT_NAME" = push ]; then
  branch="auto/upload-$GITHUB_RUN_ID"
  title="올린 자료를 챗봇에 반영"
else
  period=$(sed -n 's/^## \([1-4]Q[0-9][0-9]\) .*/\1/p' "$report" | head -1)
  branch="auto/factsheet-$period"
  title="$period 팩트시트 자료 반영"
  # 이미 만든 PR이 있으면(닫은 것 포함) 매일 다시 만들지 않는다. 수동 실행은 열린 PR만 확인한다.
  state=all; [ "$GITHUB_EVENT_NAME" = workflow_dispatch ] && state=open
  if [ "$(gh pr list --head "$branch" --state "$state" --json number --jq length)" != 0 ]; then
    echo "$period PR이 이미 있습니다." | tee -a "$GITHUB_STEP_SUMMARY"
    exit 0
  fi
fi
git config user.name 'github-actions[bot]'
git config user.email '41898282+github-actions[bot]@users.noreply.github.com'
git switch -c "$branch"
git commit -qm "$title"
git push -qf origin "$branch"
{ printf '병합하면 챗봇에 바로 반영됩니다.\n\n'; cat "$report"; } > "$RUNNER_TEMP/body.md"
if ! gh pr create --base main --head "$branch" --title "$title" --body-file "$RUNNER_TEMP/body.md"; then
  echo "::error::브랜치($branch)는 올렸지만 PR을 만들지 못했습니다. Settings → Actions → General에서 'Allow GitHub Actions to create and approve pull requests'를 켠 뒤 다시 실행해 주세요."
  exit 1
fi
