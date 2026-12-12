#!/usr/bin/env bash
# State file ko `agent-state` branch pe encrypted commit ke roop me push karo.
#
# Kaun chalata hai:
#   * daemon har handled message ke baad (STATE_SAVE_CMD)
#   * workflow ke aakhir me, backup ke liye
#
# Sirf tab commit hota hai jab plaintext sach me badla ho (state.sha256 se
# compare) - khaali run branch ko nahi bharta.
set -euo pipefail

STATE_BRANCH="${STATE_BRANCH:-agent-state}"
STATE_FILE="${STATE_FILE:-state/state.json}"
STATE_BLOB="${STATE_BLOB:-state.json.enc}"
STATE_SHA="${STATE_SHA:-state.sha256}"

if [ -z "${STATE_KEY:-}" ] || [ ! -f "$STATE_FILE" ]; then
  echo "::error title=state not saved::state file ya STATE_KEY nahi mila - is run ka state save nahi hua."
  exit 1
fi

openssl enc -aes-256-cbc -pbkdf2 -iter 200000 -salt \
  -in "$STATE_FILE" -out "$STATE_BLOB" -pass env:STATE_KEY
sha=$(sha256sum "$STATE_FILE" | cut -d' ' -f1)
printf '%s\n' "$sha" > "$STATE_FILE.sha"

changed=1
save_attempt() {
  blob=$(git hash-object -w "$STATE_BLOB")
  sha_blob=$(git hash-object -w "$STATE_FILE.sha")
  parent=""
  if git fetch --depth=1 origin "$STATE_BRANCH" 2>/dev/null; then
    parent=$(git rev-parse FETCH_HEAD)
  fi
  if [ -n "$parent" ] && [ "$(git show "$parent:$STATE_SHA" 2>/dev/null || true)" = "$sha" ]; then
    changed=0
    return 0
  fi
  index=$(mktemp); rm -f "$index"
  export GIT_INDEX_FILE="$index"
  if [ -n "$parent" ]; then git read-tree "$parent"; else git read-tree --empty; fi
  git update-index --add --cacheinfo 100644,"$blob","$STATE_BLOB"
  git update-index --add --cacheinfo 100644,"$sha_blob","$STATE_SHA"
  tree=$(git write-tree)
  # SAVE_NOTE daemon deta hai (jaise "lag=3.2s upd=123") - latency history me
  # dikhti rehti hai, message ka content nahi.
  note=$(printf '%s' "${SAVE_NOTE:-}" | tr -d '\r\n' | cut -c1-80)
  message="state: run ${GITHUB_RUN_ID:-local}${note:+ $note} $(date -u +%FT%TZ)"
  if [ -n "$parent" ]; then
    commit=$(git commit-tree "$tree" -p "$parent" -m "$message")
  else
    commit=$(git commit-tree "$tree" -m "$message")
  fi
  git push --quiet origin "$commit:refs/heads/$STATE_BRANCH"
}

for attempt in 1 2 3; do
  changed=1
  if save_attempt; then
    if [ "$changed" = "0" ]; then
      echo "state: kuch nahi badla - commit nahi kiya"
    else
      echo "state: $STATE_BRANCH branch pe save ho gayi"
    fi
    exit 0
  fi
  echo "state push attempt $attempt fail - dobara"
  sleep 5
done
echo "::error title=state push failed::state $STATE_BRANCH branch pe push nahi hui. Agla save purani state se shuru hoga (kuch messages dobara process ho sakte hain)."
exit 1
