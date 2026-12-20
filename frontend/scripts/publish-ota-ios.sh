#!/usr/bin/env bash
# ============================================================
# publish-ota-ios.sh — safe iOS-only OTA publish with strict
# platform, channel, and runtime safeguards.
#
# Usage (from frontend/ directory):
#   yarn ota:publish:ios <ios-preview|ios-production> "Message" <reviewed-main-commit> <reviewed-tree> <ios-runtime>
#
# Strictly iOS-only. Refuses the Android "production" channel
# and never publishes an Android bundle.
# ============================================================

set -euo pipefail

RED='\033[0;31m'
GREEN='\033[0;32m'
YELLOW='\033[1;33m'
CYAN='\033[0;36m'
NC='\033[0m'

ok()   { echo -e "${GREEN}✔${NC}  $*"; }
fail() { echo -e "\n${RED}✘  $*${NC}\n"; exit 1; }
warn() { echo -e "${YELLOW}⚠${NC}  $*"; }
info() { echo -e "${CYAN}ℹ${NC}  $*"; }
hdr()  { echo -e "\n${YELLOW}─── $* ───${NC}"; }

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
FRONTEND_DIR="$(cd "${SCRIPT_DIR}/.." && pwd)"
CACHE_DIR="${FRONTEND_DIR}/.metro-cache"
ENV_FILE="${FRONTEND_DIR}/.env.production"
EXPECTED_DOMAIN="kinnectcare-production.up.railway.app"

PLATFORM="ios"
CHANNEL="${1:-}"
MESSAGE="${2:-}"
REVIEWED_COMMIT="${3:-}"
REVIEWED_TREE="${4:-}"
REVIEWED_RUNTIME="${5:-}"

if [[ "$#" -ne 5 || ( "$CHANNEL" != "ios-preview" && "$CHANNEL" != "ios-production" ) || -z "$MESSAGE" || ! "$REVIEWED_COMMIT" =~ ^[0-9a-f]{40}$ || ! "$REVIEWED_TREE" =~ ^[0-9a-f]{40}$ || -z "$REVIEWED_RUNTIME" ]]; then
  fail "Usage: $0 <ios-preview|ios-production> \"Message\" <reviewed-main-commit> <reviewed-tree> <ios-runtime>\n   This path publishes iOS ONLY and refuses the Android 'production' channel."
fi

hdr "Step 0 — Git state & iOS target verification"

CURRENT_BRANCH=$(git -C "$FRONTEND_DIR" rev-parse --abbrev-ref HEAD 2>/dev/null || echo "unknown")
if [[ "$CURRENT_BRANCH" != "main" ]]; then
  fail "Current branch is '${CURRENT_BRANCH}', not 'main'. iOS OTAs may only be published from merged main."
fi
ok "On branch: main"

GIT_STATUS=$(git -C "$FRONTEND_DIR" status --porcelain 2>/dev/null)
if [[ -n "$GIT_STATUS" ]]; then
  fail "Working tree is not clean. Commit or stash all changes before publishing.\n\n${GIT_STATUS}"
fi
ok "Working tree clean"

verify_reviewed_source() {
  git -C "$FRONTEND_DIR" -c credential.helper= fetch --quiet --no-tags --no-recurse-submodules \
    origin refs/heads/main:refs/remotes/origin/main \
    || fail "Cannot verify current GitHub main. Nothing will be published."
  local local_sha remote_sha local_tree branch status
  local_sha=$(git -C "$FRONTEND_DIR" rev-parse HEAD)
  remote_sha=$(git -C "$FRONTEND_DIR" rev-parse origin/main)
  local_tree=$(git -C "$FRONTEND_DIR" rev-parse 'HEAD^{tree}')
  [[ "$local_sha" == "$REVIEWED_COMMIT" && "$remote_sha" == "$REVIEWED_COMMIT" && "$local_tree" == "$REVIEWED_TREE" ]] \
    || fail "Local/main commit or source tree does not match the reviewed release."
  branch=$(git -C "$FRONTEND_DIR" rev-parse --abbrev-ref HEAD) \
    || fail "Cannot verify the release branch."
  status=$(git -C "$FRONTEND_DIR" status --porcelain) \
    || fail "Cannot verify the working tree."
  [[ "$branch" == "main" && -z "$status" ]] \
    || fail "Release source changed: main and a clean working tree are required."
}
verify_reviewed_source
ok "Verified reviewed commit ${REVIEWED_COMMIT} / tree ${REVIEWED_TREE}"

# Never inherit Android diagnostic selector into iOS OTA evaluation.
export KINNSHIP_DIAGNOSTIC_BUILD=""

EAS_CHANNEL=$(cd "$FRONTEND_DIR" && node -e "
  const eas = require('./eas.json');
  const profile = eas.build[process.argv[1]];
  if (!profile) throw new Error('Missing EAS profile ' + process.argv[1]);
  process.stdout.write(profile.channel || '');
" "$CHANNEL") || fail "Cannot resolve EAS iOS profile '${CHANNEL}'."

if [[ "$EAS_CHANNEL" != "$CHANNEL" || "$EAS_CHANNEL" == "production" ]]; then
  fail "EAS profile '${CHANNEL}' resolved to unexpected channel '${EAS_CHANNEL}'."
fi

BUNDLE_ID=$(cd "$FRONTEND_DIR" && node -e "
  const app = require('./app.config.js')({ config: {} }).expo;
  process.stdout.write(app.ios?.bundleIdentifier || '');
")
EXPECTED_RUNTIME=$(cd "$FRONTEND_DIR" && node -e "
  const app = require('./app.config.js')({ config: {} }).expo;
  const setting = Object.prototype.hasOwnProperty.call(app.ios || {}, 'runtimeVersion')
    ? app.ios.runtimeVersion : app.runtimeVersion;
  const runtime = typeof setting === 'string' ? setting
    : setting?.policy === 'appVersion' ? app.version : '';
  if (typeof runtime !== 'string' || !runtime.trim() || runtime.trim() !== runtime) {
    throw new Error('Unsupported iOS OTA runtime');
  }
  process.stdout.write(runtime);
") || fail "Cannot resolve effective iOS OTA runtime."

if [[ "$BUNDLE_ID" != "app.kinnship.client" ]]; then
  fail "Unexpected iOS bundleIdentifier '${BUNDLE_ID}'. Expected app.kinnship.client."
fi
if [[ "$EXPECTED_RUNTIME" != "$REVIEWED_RUNTIME" ]]; then
  fail "Configured iOS runtime '${EXPECTED_RUNTIME}' does not match reviewed runtime '${REVIEWED_RUNTIME}'."
fi
ok "Verified iOS OTA target: ${BUNDLE_ID} → EAS channel ${CHANNEL} → runtime ${EXPECTED_RUNTIME}"

hdr "Step 1 — Environment & backend verification"
if [[ ! -f "$ENV_FILE" ]]; then
  fail ".env.production not found: ${ENV_FILE}"
fi
PARSED_URL=$(cd "$FRONTEND_DIR" && NODE_ENV=production node -e "
  const { parseProjectEnv } = require('@expo/env');
  const eas = require('./eas.json');
  const iosEnv = eas?.build?.[process.argv[1]]?.env || {};
  const env = parseProjectEnv(process.cwd()).env || {};
  for (const key of ['EXPO_PUBLIC_BACKEND_URL', 'EXPO_PUBLIC_GOOGLE_MAPS_API_KEY']) {
    if (!env[key] || env[key] !== iosEnv[key]) {
      throw new Error(key + ' mismatch between .env.production and eas.json build.' + process.argv[1] + '.env');
    }
  }
  process.stdout.write(env.EXPO_PUBLIC_BACKEND_URL);
" "$CHANNEL") || fail "@expo/env parity check failed for ${CHANNEL}."

if [[ "$PARSED_URL" != https://* || "$PARSED_URL" != *"${EXPECTED_DOMAIN}"* ]]; then
  fail "Unexpected backend URL: ${PARSED_URL}"
fi
ok "Verified backend URL: ${PARSED_URL}"

HTTP_CODE=$(curl -s -o /tmp/ota_ios_health.json -w "%{http_code}" --max-time 15 "${PARSED_URL}/api/health" 2>/dev/null || echo "000")
HEALTH_BODY=$(cat /tmp/ota_ios_health.json 2>/dev/null || echo '')
if [[ "$HTTP_CODE" != "200" || "$HEALTH_BODY" != *'"ok":true'* ]]; then
  fail "Backend health check failed (HTTP ${HTTP_CODE}): ${HEALTH_BODY}"
fi
ok "Backend healthy — ${HTTP_CODE} ${HEALTH_BODY}"

hdr "Step 2 — EAS authentication & Metro cache clear"
if [[ -z "${EXPO_TOKEN:-}" ]]; then
  fail "EXPO_TOKEN is not set."
fi
ok "EXPO_TOKEN present"

if [[ -d "$CACHE_DIR" ]]; then
  rm -rf "$CACHE_DIR"
  ok "Metro cache cleared"
fi

hdr "Step 3 — Publish iOS-only OTA"
EAS_JSON_FILE=$(mktemp /tmp/kinnship-ota-ios-XXXXXX.json)
cd "$FRONTEND_DIR"
verify_reviewed_source
EAS_SKIP_AUTO_FINGERPRINT=1 npx eas update \
  --channel "$CHANNEL" \
  --platform "$PLATFORM" \
  --message "$MESSAGE" \
  --non-interactive \
  --json \
  >"$EAS_JSON_FILE" \
  || fail "eas update (--platform ios) failed"

cat "$EAS_JSON_FILE"

SUMMARY=$(node - "$EAS_JSON_FILE" "$REVIEWED_RUNTIME" "$REVIEWED_COMMIT" "$CHANNEL" <<'NODE'
const fs = require('fs');
const [file, runtime, commit, channel] = process.argv.slice(2);
const updates = JSON.parse(fs.readFileSync(file, 'utf8'));
const u = updates[0];
const uuid = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/;
if (updates.length !== 1 || u.platform !== 'ios' || u.branch !== channel
  || u.runtimeVersion !== runtime || !uuid.test(u.id) || !uuid.test(u.group)
  || u.gitCommitHash !== commit) {
  throw new Error('Unexpected published iOS platform, branch, runtime, identity or source');
}
console.log(u.group + ' ' + u.id);
NODE
) || fail "Post-publish iOS verification failed."
read -r GROUP_ID IOS_ID <<< "$SUMMARY"

ok "iOS OTA published — Group: ${GROUP_ID} · iOS Update ID: ${IOS_ID}"
ok "No Android update was published."
