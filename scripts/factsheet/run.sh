#!/usr/bin/env bash
# 받은 팩트시트 또는 upload 폴더의 파일을 하나씩 반영하고 결과를 report.md에 모은다. 하나라도 실패하면 멈춘다.
set -euo pipefail
report="$RUNNER_TEMP/report.md"
touch "$report"
apply() {
  local tool=import_upload.py
  case "$1" in *.pdf|*.PDF) tool=import_factsheet.py ;; esac
  if ! python3 "scripts/factsheet/$tool" "$1" --report "$RUNNER_TEMP/one.md" 2> "$RUNNER_TEMP/err.txt"; then
    { echo "### 반영하지 못함: $(basename "$1")"; echo; cat "$RUNNER_TEMP/err.txt"; } >> "$GITHUB_STEP_SUMMARY"
    echo "::error::$(tr '\n' ' ' < "$RUNNER_TEMP/err.txt")"
    exit 1
  fi
  cat "$RUNNER_TEMP/one.md" >> "$report"
  echo >> "$report"
}
if [ -f "$RUNNER_TEMP/factsheet.pdf" ]; then
  apply "$RUNNER_TEMP/factsheet.pdf"
else
  while IFS= read -r -d '' f; do
    apply "$f"
    rm -- "$f"  # 반영한 파일은 PR에서 함께 치운다
  done < <(find upload -maxdepth 1 -type f ! -name README.md ! -name '.*' -print0 | sort -z)
fi
cat "$report" >> "$GITHUB_STEP_SUMMARY"
