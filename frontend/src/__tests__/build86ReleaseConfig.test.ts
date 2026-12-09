/* eslint-disable @typescript-eslint/no-require-imports */
/** Public build inputs only. Never print environment values or credentials. */
const { execFileSync } = require('node:child_process');
const { createHash } = require('node:crypto');
const path = require('node:path');
const eas = require('../../eas.json');
const root = path.resolve(__dirname, '../..');
const production = eas.build.production;
const billingKeyFingerprint = '85d56a0567f3fdc5a7619304f027c141cce9a894280385c85deb3077abdd80fe';

function digest(value: string) {
  return createHash('sha256').update(value).digest('hex');
}

function identity(selector: string) {
  const env = { ...process.env, ...production.env, KINNSHIP_DIAGNOSTIC_BUILD: selector };
  return JSON.parse(execFileSync(process.execPath, ['-e', `
    const c = require('./app.config.js')({config:{}}).expo;
    const identity = { package: c.android.package, version: c.version,
      code: c.android.versionCode, runtime: c.android.runtimeVersion };
    delete c.android.versionCode; delete c.android.runtimeVersion;
    identity.remainingConfigHash = require('node:crypto').createHash('sha256')
      .update(JSON.stringify(c)).digest('hex');
    console.log(JSON.stringify(identity));
  `], { cwd: root, env, encoding: 'utf8' }));
}

describe('Build 86 production release configuration', () => {
  it('selects versionCode 86 and the isolated Android 86 runtime', () => {
    expect(production.env.KINNSHIP_DIAGNOSTIC_BUILD).toBe('86');
    const previous = identity('85');
    const next = identity(production.env.KINNSHIP_DIAGNOSTIC_BUILD);
    expect(previous).toMatchObject({
      package: 'app.kinnship.client', version: '1.3.1',
      code: 85, runtime: '1.3.1-diagnostic85',
    });
    expect(next).toEqual({ ...previous, code: 86, runtime: '1.3.1-diagnostic86' });
    expect(next.runtime).not.toBe(previous.runtime);
  });

  it('retains production AAB, local versioning, production channel, and manual Play distribution', () => {
    expect(eas.cli.appVersionSource).toBe('local');
    expect(production.channel).toBe('production');
    expect(production.autoIncrement).toBe(false);
    expect(production.android).toEqual({ buildType: 'app-bundle' });
    expect(production.autoSubmit).toBeUndefined();
    expect(eas.submit.production.android.track).toBe('internal');
    expect(eas.submit.production.android.releaseStatus).toBe('draft');
  });

  it('preserves public production billing/backend gates without exposing secrets', () => {
    expect(production.env.EXPO_PUBLIC_GOOGLE_BILLING_ENABLED).toBe('true');
    expect(production.env.EXPO_PUBLIC_GOOGLE_PURCHASES_ENABLED).toBe('true');
    expect(production.env.EXPO_PUBLIC_BACKEND_URL)
      .toBe('https://kinnectcare-production.up.railway.app');
    const key = production.env.EXPO_PUBLIC_REVENUECAT_ANDROID_API_KEY;
    expect(typeof key === 'string' && /^goog_[A-Za-z0-9]+$/.test(key)).toBe(true);
    expect(digest(key)).toBe(billingKeyFingerprint);
    expect(Object.keys(production.env).some((name: string) =>
      /SECRET|TOKEN|PASSWORD|STRIPE_SECRET|SERVICE_ACCOUNT/.test(name))).toBe(false);
  });
});
