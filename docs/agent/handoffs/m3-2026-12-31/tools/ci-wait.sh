#!/usr/bin/env bash
# ci-wait.sh <pr>: ends when every check of the PR head has finished. Polls every 90 s.
pr=$1; R=Grodahn/flexpart-gpu
for i in $(seq 1 240); do
  s=$(gh pr checks "$pr" -R $R --json name,bucket --jq '.[]|"\(.bucket) \(.name)"' 2>/dev/null)
  if [ -n "$s" ] && [ "$i" -gt 2 ] && ! grep -q '^pending' <<<"$s"; then echo "PR $pr head $(gh pr view $pr -R $R --json headRefOid,mergeStateStatus --jq '.headRefOid+" "+.mergeStateStatus')"; echo "$s" | sort; exit 0; fi
  sleep 90
done; echo "timeout PR $pr"; echo "$s"; exit 1
