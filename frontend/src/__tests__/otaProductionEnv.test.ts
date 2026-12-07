/* eslint-disable @typescript-eslint/no-require-imports */
/**
 * Ensures OTA bundles (`eas update` / `publish-ota.sh`) inline the exact same
 * public production EXPO_PUBLIC_* variables as native EAS production builds.
 * Never print raw keys or credentials.
 */
const { execFileSync } = require('node:child_process');
const { createHash } = require('node:crypto');
const fs = require('node:fs');
const path = require('node:path');
const eas = require('../../eas.json');

const frontendRoot = path.resolve(__dirname, '../..');
const prodEnv = eas.build.production.env;
const billingKeyFingerprint = '85d56a0567f3fdc5a7619304f027c141cce9a894280385c85deb3077abdd80fe';

const REQUIRED_PUBLIC_VARS = [
  'EXPO_PUBLIC_BACKEND_URL',
  'EXPO_PUBLIC_GOOGLE_MAPS_API_KEY',
  'EXPO_PUBLIC_GOOGLE_BILLING_ENABLED',
  'EXPO_PUBLIC_GOOGLE_PURCHASES_ENABLED',
  'EXPO_PUBLIC_REVENUECAT_ANDROID_API_KEY',
] as const;

function digest(value: string) {
  return createHash('sha256').update(value).digest('hex');
}

function loadProductionFileEnv(): Record<string, string> {
  const out = execFileSync(
    process.execPath,
    [
      '-e',
      `const { parseProjectEnv } = require('@expo/env');
       const res = parseProjectEnv(process.cwd());
       process.stdout.write(JSON.stringify(res.env || {}));`,
    ],
    {
      cwd: frontendRoot,
      env: { ...process.env, NODE_ENV: 'production' },
      encoding: 'utf8',
    },
  );
  return JSON.parse(out);
}

describe('OTA production .env.production parity with eas.json', () => {
  it('loads all five required EXPO_PUBLIC_* variables via @expo/env in production mode', () => {
    const fileEnv = loadProductionFileEnv();
    for (const key of REQUIRED_PUBLIC_VARS) {
      expect(typeof fileEnv[key]).toBe('string');
      expect(fileEnv[key].trim().length).toBeGreaterThan(0);
      expect(fileEnv[key]).toBe(prodEnv[key]);
    }
  });

  it('enables Google Play billing and purchases with the public goog_* Android SDK key', () => {
    const fileEnv = loadProductionFileEnv();
    expect(fileEnv.EXPO_PUBLIC_BACKEND_URL).toBe('https://kinnectcare-production.up.railway.app');
    expect(fileEnv.EXPO_PUBLIC_GOOGLE_BILLING_ENABLED).toBe('true');
    expect(fileEnv.EXPO_PUBLIC_GOOGLE_PURCHASES_ENABLED).toBe('true');
    const rcKey = fileEnv.EXPO_PUBLIC_REVENUECAT_ANDROID_API_KEY;
    expect(typeof rcKey === 'string' && /^goog_[A-Za-z0-9]+$/.test(rcKey)).toBe(true);
    expect(digest(rcKey)).toBe(billingKeyFingerprint);
  });

  it('contains no private or secret-like environment variable names', () => {
    const fileEnv = loadProductionFileEnv();
    const hasSecretKey = Object.keys(fileEnv).some(name =>
      /SECRET|TOKEN|PASSWORD|STRIPE_SECRET|SERVICE_ACCOUNT/.test(name),
    );
    expect(hasSecretKey).toBe(false);
  });

  it('publish-ota.sh validates all five required variables and has valid shell syntax', () => {
    const scriptPath = path.join(frontendRoot, 'scripts/publish-ota.sh');
    const script = fs.readFileSync(scriptPath, 'utf8');
    for (const key of REQUIRED_PUBLIC_VARS) {
      expect(script).toContain(key);
    }
    expect(() => execFileSync('bash', ['-n', scriptPath], { encoding: 'utf8' })).not.toThrow();
  });
});
