#!/usr/bin/env bash
# ============================================================
# publish-ota.sh — safe OTA publish with pre-flight verification
#
# Usage (from frontend/ directory):
#   yarn ota:publish "Message" <reviewed-main-commit> <reviewed-tree> <runtime>
#   Android only. Other platforms require a separately reviewed release path.
#
# Process (in order, aborts on first failure):
#   1. Verify .env.production exists and contains the backend URL
#   2. Verify @expo/env actually loads it from the file
#      (shell env vars are silently ignored by Metro — file is the
#      only valid input to babel-preset-expo's EXPO_PUBLIC_ inlining)
#   3. Verify the URL points to the expected Railway domain
#   4. Verify the production backend is live and healthy right now
#   5. Verify EXPO_TOKEN is available for EAS auth
#   6. Clear Metro cache unconditionally
#      (.metro-cache/ holds stale babel transforms that preserve
#      whatever was baked in at last transform time — always wipe it
#      so Metro re-runs babel with the current .env values)
#   7. Run eas update, capture and display the bundle hashes
#   8. Print the OTA group ID and next verification steps
#
# A broken OTA is worse than no OTA. Every step that can be
# verified before publishing IS verified before publishing.
# ============================================================

set -euo pipefail

# ── colour helpers ────────────────────────────────────────────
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

# This is intentionally production-only. Alternate channels require an
# explicit, separate release decision and must not be reachable by changing a
# routine beta-release argument.
CHANNEL="production"
PLATFORM="android"
MESSAGE="${1:-}"
REVIEWED_COMMIT="${2:-}"
REVIEWED_TREE="${3:-}"
REVIEWED_RUNTIME="${4:-}"
if [[ -z "$MESSAGE" || "$#" -ne 4 || ! "$REVIEWED_COMMIT" =~ ^[0-9a-f]{40}$ || ! "$REVIEWED_TREE" =~ ^[0-9a-f]{40}$ || -z "$REVIEWED_RUNTIME" ]]; then
  fail "Usage: $0 \"Message\" <reviewed-main-commit> <reviewed-tree> <runtime>\n   This path publishes Android only, to production."
fi

# ═════════════════════════════════════════════════════════════
hdr "Step 0 — Git state verification"
# ═════════════════════════════════════════════════════════════
# WHY: OTAs must always be published from a clean, up-to-date
# main branch so that repository history, production code, and
# the deployed OTA are perfectly synchronised. Publishing from
# a feature branch means unreviewed code reaches devices before
# it is merged — even if that code works, it severs the audit
# trail that lets us reason about what is actually running in
# production. All four checks must pass or the script aborts.

# Check 1 — must be on main
CURRENT_BRANCH=$(git -C "$FRONTEND_DIR" rev-parse --abbrev-ref HEAD 2>/dev/null || echo "unknown")
if [[ "$CURRENT_BRANCH" != "main" ]]; then
  fail "Current branch is '${CURRENT_BRANCH}', not 'main'.\n\n   OTAs may only be published from main.\n   Merge your PR first, then:\n     git checkout main && git pull origin main"
fi
ok "On branch: main"

# Check 2 — working tree must be clean
GIT_STATUS=$(git -C "$FRONTEND_DIR" status --porcelain 2>/dev/null)
if [[ -n "$GIT_STATUS" ]]; then
  fail "Working tree is not clean. Commit or stash all changes before publishing.\n\n${GIT_STATUS}"
fi
ok "Working tree clean"

# Check 3 — fail closed; never trust a stale remote-tracking ref.
# The repository is public. Disable the unreliable credential helper without
# embedding credentials in URLs or altering the saved remote configuration.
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

# Check 4 — use the production binary's identity for BOTH config evaluation
# and the eventual EAS Update child process. EAS Update does not apply the
# build.production.env selector automatically. Never inherit a different
# diagnostic identity from the caller or silently target the legacy runtime.
EAS_CHANNEL=$(cd "$FRONTEND_DIR" && node -p "require('./eas.json').build.production.channel || ''")
PRODUCTION_DIAGNOSTIC_BUILD=$(cd "$FRONTEND_DIR" && node -e "
  const profile = require('./eas.json').build.production;
  const selector = profile.env?.KINNSHIP_DIAGNOSTIC_BUILD;
  if (selector !== undefined
    && require('./plugins/diagnosticBuild').diagnosticBuild({ KINNSHIP_DIAGNOSTIC_BUILD: selector }) === null) {
    throw new Error('Invalid production Android build selector');
  }
  process.stdout.write(selector || '');
") || fail "Cannot resolve the production Android build selector."
if [[ "${KINNSHIP_DIAGNOSTIC_BUILD+x}" == "x" && "${KINNSHIP_DIAGNOSTIC_BUILD:-}" != "$PRODUCTION_DIAGNOSTIC_BUILD" ]]; then
  fail "Shell Android build selector conflicts with the checked-in production profile."
fi
# Pin even an absent selector to empty: Expo must not pick a different
# diagnostic identity from a local .env file later during publication.
export KINNSHIP_DIAGNOSTIC_BUILD="$PRODUCTION_DIAGNOSTIC_BUILD"
APP_PACKAGE=$(cd "$FRONTEND_DIR" && node -e "
  const app = require('./app.config.js')({ config: {} }).expo;
  process.stdout.write(app.android?.package || '');
")
EXPECTED_RUNTIME=$(cd "$FRONTEND_DIR" && node -e "
  const app = require('./app.config.js')({ config: {} }).expo;
  const setting = Object.prototype.hasOwnProperty.call(app.android || {}, 'runtimeVersion')
    ? app.android.runtimeVersion : app.runtimeVersion;
  const runtime = typeof setting === 'string' ? setting
    : setting?.policy === 'appVersion' ? app.version : '';
  if (typeof runtime !== 'string' || !runtime.trim() || runtime.trim() !== runtime) {
    throw new Error('Unsupported Android OTA runtime: expected a non-empty string or appVersion policy');
  }
  process.stdout.write(runtime || '');
") || fail "Cannot resolve the effective Android OTA runtime."
if [[ "$EAS_CHANNEL" != "production" ]]; then
  fail "Production profile targets EAS channel '${EAS_CHANNEL}', not 'production'."
fi
if [[ "$APP_PACKAGE" != "app.kinnship.client" ]]; then
  fail "Unexpected Android package '${APP_PACKAGE}'. Expected app.kinnship.client."
fi
if [[ -z "$EXPECTED_RUNTIME" || "$EXPECTED_RUNTIME" != "$REVIEWED_RUNTIME" ]]; then
  fail "Configured runtime '${EXPECTED_RUNTIME}' does not match reviewed runtime '${REVIEWED_RUNTIME}'."
fi
ok "Verified OTA target: app.kinnship.client → EAS production channel → runtime ${EXPECTED_RUNTIME}"

# ═════════════════════════════════════════════════════════════
hdr "Step 1 — .env.production file"
# ═════════════════════════════════════════════════════════════
# WHY: @expo/env (Expo SDK 50+) reads EXPO_PUBLIC_* ONLY from
# .env files. Shell env vars are explicitly skipped at line
# 197-203 of @expo/env/build/index.js. A missing file means
# babel-preset-expo inlines `undefined` for every EXPO_PUBLIC_*
# reference in the bundle.

if [[ ! -f "$ENV_FILE" ]]; then
  fail ".env.production not found: ${ENV_FILE}\n\n   Create it with all production EXPO_PUBLIC_* variables matching frontend/eas.json."
fi
ok ".env.production exists"

REQUIRED_PUBLIC_VARS=(
  "EXPO_PUBLIC_BACKEND_URL"
  "EXPO_PUBLIC_GOOGLE_MAPS_API_KEY"
  "EXPO_PUBLIC_GOOGLE_BILLING_ENABLED"
  "EXPO_PUBLIC_GOOGLE_PURCHASES_ENABLED"
  "EXPO_PUBLIC_REVENUECAT_ANDROID_API_KEY"
)

for VAR_NAME in "${REQUIRED_PUBLIC_VARS[@]}"; do
  FILE_VAL=$(grep -E "^${VAR_NAME}=" "$ENV_FILE" \
             | head -1 | cut -d'=' -f2- | tr -d '[:space:]')
  if [[ -z "$FILE_VAL" ]]; then
    fail "${VAR_NAME} not found or empty in ${ENV_FILE}.\n\n   All five production EXPO_PUBLIC_* variables must be present and match frontend/eas.json."
  fi
done

FILE_URL=$(grep -E '^EXPO_PUBLIC_BACKEND_URL=' "$ENV_FILE" \
           | head -1 | cut -d'=' -f2- | tr -d '[:space:]')
ok "All 5 required EXPO_PUBLIC_* entries present in .env.production (backend: ${FILE_URL})"

# ═════════════════════════════════════════════════════════════
hdr "Step 2 — @expo/env file-load & eas.json parity verification"
# ═════════════════════════════════════════════════════════════
# WHY: The file existing is necessary but not sufficient.
# @expo/env must successfully parse it with NODE_ENV=production
# so it loads .env.production. We call parseProjectEnv() which
# returns ONLY file-sourced values (never shell env), giving us
# the same input that babel-preset-expo will receive at bundle
# time, and fail closed if any billing/public variable is absent,
# disabled, malformed, or inconsistent with eas.json build.production.env.

warn "Calling @expo/env parseProjectEnv (NODE_ENV=production) ..."
PARSED_URL=$(cd "$FRONTEND_DIR" && NODE_ENV=production node -e "
  try {
    const { parseProjectEnv } = require('@expo/env');
    const eas = require('./eas.json');
    const prodEnv = eas?.build?.production?.env || {};
    const result = parseProjectEnv(process.cwd());
    const env = result.env || {};
    const required = [
      'EXPO_PUBLIC_BACKEND_URL',
      'EXPO_PUBLIC_GOOGLE_MAPS_API_KEY',
      'EXPO_PUBLIC_GOOGLE_BILLING_ENABLED',
      'EXPO_PUBLIC_GOOGLE_PURCHASES_ENABLED',
      'EXPO_PUBLIC_REVENUECAT_ANDROID_API_KEY',
    ];
    for (const key of required) {
      const actual = env[key];
      const expected = prodEnv[key];
      if (typeof actual !== 'string' || !actual.trim()) {
        throw new Error(key + ' was not loaded by @expo/env from .env.production');
      }
      if (typeof expected !== 'string' || !expected.trim()) {
        throw new Error(key + ' is missing from eas.json build.production.env');
      }
      if (actual !== expected) {
        throw new Error(key + ' in .env.production does not match eas.json build.production.env');
      }
    }
    if (env.EXPO_PUBLIC_GOOGLE_BILLING_ENABLED !== 'true') {
      throw new Error('EXPO_PUBLIC_GOOGLE_BILLING_ENABLED must be true for production OTA');
    }
    if (env.EXPO_PUBLIC_GOOGLE_PURCHASES_ENABLED !== 'true') {
      throw new Error('EXPO_PUBLIC_GOOGLE_PURCHASES_ENABLED must be true for production OTA');
    }
    if (!/^goog_[A-Za-z0-9]+$/.test(env.EXPO_PUBLIC_REVENUECAT_ANDROID_API_KEY)) {
      throw new Error('EXPO_PUBLIC_REVENUECAT_ANDROID_API_KEY must be a valid public Android goog_* SDK key');
    }
    for (const key of Object.keys(env)) {
      if (/SECRET|TOKEN|PASSWORD|STRIPE_SECRET|SERVICE_ACCOUNT/.test(key)) {
        throw new Error('Disallowed secret-like variable in .env.production: ' + key);
      }
    }
    process.stdout.write(env.EXPO_PUBLIC_BACKEND_URL);
  } catch(e) {
    process.stderr.write('parseProjectEnv verification failed: ' + e.message + '\n');
    process.exit(1);
  }
" 2>/tmp/ota_env_check_err) || true

ENV_ERR=$(cat /tmp/ota_env_check_err 2>/dev/null || echo '')
if [[ -n "$ENV_ERR" ]]; then
  fail "@expo/env verification failed:\n   ${ENV_ERR}"
fi
if [[ -z "$PARSED_URL" ]]; then
  fail "@expo/env loaded an empty EXPO_PUBLIC_BACKEND_URL from .env files.\n\n   The file exists but @expo/env cannot read the value. This means\n   babel-preset-expo will inline 'undefined' into the bundle.\n\n   Check .env.production syntax — lines must be KEY=VALUE with no\n   spaces around '=' and no shell quoting."
fi
ok "@expo/env verified all 5 EXPO_PUBLIC_* vars match eas.json (billing enabled, public goog_* key valid, URL: ${PARSED_URL})"

# ═════════════════════════════════════════════════════════════
hdr "Step 3 — URL domain validation"
# ═════════════════════════════════════════════════════════════
if [[ "$PARSED_URL" != https://* ]]; then
  fail "URL must start with https://\n   Got: ${PARSED_URL}"
fi
if [[ "$PARSED_URL" != *"${EXPECTED_DOMAIN}"* ]]; then
  fail "URL does not contain the expected Railway domain.\n   Expected : ${EXPECTED_DOMAIN}\n   Got      : ${PARSED_URL}\n\n   If Railway URL changed, update EXPECTED_DOMAIN in this script."
fi
ok "URL points to expected Railway domain"

# ═════════════════════════════════════════════════════════════
hdr "Step 4 — Backend health check"
# ═════════════════════════════════════════════════════════════
# WHY: Never publish an OTA that points at a downed backend.
# Devices on the new bundle will fail every API call immediately.

HEALTH_URL="${PARSED_URL}/api/health"
warn "Probing ${HEALTH_URL} ..."
HTTP_CODE=$(curl -s -o /tmp/ota_health_body.json -w "%{http_code}" \
            --max-time 15 "$HEALTH_URL" 2>/dev/null || echo "000")
HEALTH_BODY=$(cat /tmp/ota_health_body.json 2>/dev/null || echo '')

if [[ "$HTTP_CODE" != "200" ]]; then
  fail "Backend health check failed (HTTP ${HTTP_CODE}).\n   URL      : ${HEALTH_URL}\n   Response : ${HEALTH_BODY}\n\n   Investigate the Railway deployment before publishing."
fi
if [[ "$HEALTH_BODY" != *'"ok":true'* ]]; then
  fail "Backend returned 200 but payload is unexpected.\n   Got: ${HEALTH_BODY}\n   Expected JSON with '\"ok\":true'"
fi
ok "Backend healthy — ${HTTP_CODE} ${HEALTH_BODY}"

# ═════════════════════════════════════════════════════════════
hdr "Step 5 — EAS authentication"
# ═════════════════════════════════════════════════════════════
if [[ -z "${EXPO_TOKEN:-}" ]]; then
  fail "EXPO_TOKEN is not set.\n\n   Add it to Replit Secrets, or generate one at:\n   https://expo.dev/accounts/finalcut/settings/access-tokens"
fi
ok "EXPO_TOKEN present"

# A channel can be remapped without changing this repository. Verify the live
# mapping, including absence of a rollout to a different branch, before publish.
CHANNEL_JSON=$(npx eas channel:view "$CHANNEL" --json --non-interactive) \
  || fail "Could not verify the production channel mapping."
printf '%s' "$CHANNEL_JSON" | node -e "
  const fs = require('fs');
  const raw = JSON.parse(fs.readFileSync(0, 'utf8'));
  const channel = raw.currentPage || raw;
  const branches = channel.updateBranches || [];
  const mapping = JSON.parse(channel.branchMapping);
  if (channel.name !== 'production' || channel.isPaused !== false
    || mapping.version !== 0 || mapping.data?.length !== 1
    || mapping.data[0].branchMappingLogic !== 'true'
    || !branches.some(b => b.id === mapping.data[0].branchId && b.name === 'production')) {
    throw new Error('Production channel is not mapped exclusively to the production branch');
  }
" || fail "Production channel/branch verification failed."

# ═════════════════════════════════════════════════════════════
hdr "Step 6 — Clear Metro cache"
# ═════════════════════════════════════════════════════════════
# WHY: metro.config.js uses a FileStore cache (.metro-cache/).
# Metro skips re-transforming unchanged source files, serving
# cached babel output instead. If the cache was built before
# .env.production existed, those cached modules contain
# 'undefined' baked in — even if .env.production is now correct.
# We always wipe the cache so every publish gets a fresh
# babel transform with the current .env values.
# Cost: ~40s extra build time. Worth it for correctness.

if [[ -d "$CACHE_DIR" ]]; then
  CACHE_SIZE=$(du -sh "$CACHE_DIR" 2>/dev/null | cut -f1 || echo "?")
  warn "Clearing Metro cache (${CACHE_SIZE}): ${CACHE_DIR}"
  rm -rf "$CACHE_DIR"
  ok "Metro cache cleared"
else
  ok "Metro cache already empty"
fi

# ═════════════════════════════════════════════════════════════
hdr "Step 7 — Publish OTA"
# ═════════════════════════════════════════════════════════════
echo ""
echo "  Channel : ${CHANNEL}"
echo "  URL     : ${PARSED_URL}"
echo "  Message : ${MESSAGE}"
echo ""

# WHY --json with stdout-only redirect:
#   eas update --json writes a JSON array to stdout (one object per platform)
#   and all progress/spinner output to stderr.
#   Redirecting only stdout (>) leaves stderr on the terminal so progress is
#   visible during the publish. The JSON file is then parsed in Step 8 for
#   reliable per-platform update IDs — no text scraping needed.
#
# WHY EAS_SKIP_AUTO_FINGERPRINT=1:
#   expo-cli's automatic fingerprint computation (introduced in eas-cli ~v12)
#   has been observed hanging indefinitely during OTA publishes in this
#   project — the CLI prints "Computing the project fingerprints is taking
#   longer than expected..." and never proceeds, requiring a manual SIGINT.
#   Fingerprinting is not needed here because Kinnship's runtime versioning
#   is managed explicitly via the `runtimeVersion: { policy: "appVersion" }`
#   field in app.config.js and the `versionCode` / build number bump process
#   in the release runbook.  The fingerprint auto-detection is redundant and
#   unreliable in the Replit execution environment.  Remove this flag only if
#   Expo confirms the hang is fixed AND fingerprint-based runtime enforcement
#   is intentionally adopted as part of the release process.
EAS_JSON_FILE=$(mktemp /tmp/kinnship-ota-XXXXXX.json)
info "Publish receipt will be retained at ${EAS_JSON_FILE}"
cd "$FRONTEND_DIR"
verify_reviewed_source
EAS_SKIP_AUTO_FINGERPRINT=1 npx eas update \
  --channel "$CHANNEL" \
  --platform "$PLATFORM" \
  --message "$MESSAGE" \
  --non-interactive \
  --json \
  >"$EAS_JSON_FILE" \
  || fail "eas update failed — see output above"

# Echo the raw JSON so it appears in the terminal log for traceability
cat "$EAS_JSON_FILE"

# ═════════════════════════════════════════════════════════════
hdr "Step 8 — Post-publish summary"
# ═════════════════════════════════════════════════════════════
# Parse the JSON with node to extract the group ID and per-platform
# update IDs. These are different values:
#   Group ID   — EAS engineering reference (not visible on device)
#   Android ID — what appears in Me → Software → OTA ID on Android
SUMMARY=$(node - "$EAS_JSON_FILE" "$REVIEWED_RUNTIME" "$REVIEWED_COMMIT" <<'NODE'
const fs = require('fs');
const [file, runtime, commit] = process.argv.slice(2);
const updates = JSON.parse(fs.readFileSync(file, 'utf8'));
const u = updates[0];
const uuid = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/;
if (updates.length !== 1 || u.platform !== 'android' || u.branch !== 'production'
  || u.runtimeVersion !== runtime || !uuid.test(u.id) || !uuid.test(u.group)
  || u.gitCommitHash !== commit) {
  throw new Error('Unexpected published platform, branch, runtime, identity or source');
}
console.log(u.group + ' ' + u.id);
NODE
) || fail "Post-publish verification failed. Inspect the existing update; DO NOT republish."
read -r GROUP_ID ANDROID_ID <<< "$SUMMARY"

echo ""
ok "OTA published"
ok "Verified target: Android app.kinnship.client → production → runtime ${REVIEWED_RUNTIME}"
ok "Source commit: ${REVIEWED_COMMIT}; tree: ${REVIEWED_TREE}"
echo ""
echo -e "  ${CYAN}EAS Update Group ID${NC}  (engineering reference, not visible on device)"
echo "  ${GROUP_ID}"
echo ""
echo -e "  ${CYAN}Expected in Me → Software → OTA ID${NC}"
echo -e "  Android : ${ANDROID_ID:0:8}…   (full: ${ANDROID_ID})"
echo ""
ok "No iOS update was published. Physical activation/testing remains with Charles."
ok "Android — Me → Software → OTA ID should show: ${ANDROID_ID:0:8}…"
