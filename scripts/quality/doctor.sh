#!/usr/bin/env bash
# doctor: report tool availability and repository state. Read-only; writes nothing outside the evidence dir (run_step captures stdout).
set -u
echo "doctor: $(date -u +%FT%TZ)"
echo "repo: $(git rev-parse --show-toplevel 2>/dev/null || echo UNKNOWN)"
echo "head: $(git rev-parse HEAD 2>/dev/null || echo UNKNOWN)"
echo "branch: $(git branch --show-current 2>/dev/null || echo DETACHED)"
echo "dirty_entries: $(git status --porcelain=v2 2>/dev/null | wc -l)"
for tool in uv python3 git make gitleaks trivy; do
  if command -v "$tool" >/dev/null 2>&1; then
    echo "tool $tool: AVAILABLE ($(command -v "$tool"))"
  else
    echo "tool $tool: MISSING"
  fi
done
# trivy is installed via snap but cannot initialize its cache here (confinement); report, do not fail.
if command -v trivy >/dev/null 2>&1; then
  echo "tool trivy_note: snap confinement blocks cache init; vuln scan UNAVAILABLE (see phase6/SECURITY_SCAN.md)"
fi
echo "doctor: done"
exit 0
