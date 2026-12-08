import { useEffect, useState } from 'react';
import {
  View, Text, Image, StyleSheet, ScrollView, TouchableOpacity, ActivityIndicator,
  Alert, Linking, Platform,
} from 'react-native';
import { useRouter, useLocalSearchParams } from 'expo-router';
import { SafeAreaView } from 'react-native-safe-area-context';
import * as WebBrowser from 'expo-web-browser';
import { Icon } from '../src/Icon';
import { Colors } from '../src/theme';
import { getBillingStatus, createCheckoutSession, BillingStatus, PaidPlan } from '../src/api';
import { useGoogleBilling } from '../src/useGoogleBilling';
import { usesGoogleCheckout } from '../src/googlePurchases';
import SilverGoldPlans from '../src/SilverGoldPlans';
import { useTierBilling } from '../src/useTierBilling';

function formatPrice(cents: number, currency = 'usd'): string {
  const amount = (cents / 100).toFixed(2);
  return `$${amount}`;
}

function priceLine(p: PaidPlan): string {
  return `${formatPrice(p.amount_cents)} / ${p.interval === 'year' ? 'year' : 'month'}`;
}

function findPlan(s: BillingStatus | null, interval: 'month' | 'year'): PaidPlan | null {
  return s?.paid_plans?.find((p) => p.interval === interval) || null;
}

const FEATURES = [
  '✓  Silver (up to 3 people) or Gold (up to 9 people)',
  '✓  Daily check-ins & SOS',
  '✓  Medications & routines',
  '✓  Weekly compliance charts',
  '✓  Priority SOS push to family',
  '✓  Cancel anytime',
];

export default function UpgradeScreen() {
  const router = useRouter();
  const params = useLocalSearchParams<{ status?: string }>();
  const [status, setStatus] = useState<BillingStatus | null>(null);
  const [loading, setLoading] = useState(true);
  const [loadError, setLoadError] = useState<string | null>(null);
  const [submitting, setSubmitting] = useState<'month' | 'year' | null>(null);
  const [restoring, setRestoring] = useState(false);
  const legacyGoogleActive = !loading && status !== null && !status.silver_gold?.available;
  const google = useGoogleBilling(() => { void load(); }, legacyGoogleActive);
  const googleCheckout = usesGoogleCheckout(status);
  const androidStripeRetired = Platform.OS === 'android' && !googleCheckout;
  const tiers = useTierBilling(status?.silver_gold);

  const load = async () => {
    try {
      setLoading(true);
      setLoadError(null);
      const s = await getBillingStatus();
      setStatus(s);
    } catch (e: any) {
      setLoadError(
        e?.response?.data?.detail
        || e?.message
        || 'Could not load plan details. Please retry; your existing access is unchanged.'
      );
    } finally {
      setLoading(false);
    }
  };

  useEffect(() => { load(); }, []);

  useEffect(() => {
    if (params?.status === 'success' && Platform.OS !== 'android') {
      load();
    } else if (params?.status === 'cancel') {
      Alert.alert('Checkout Canceled', 'No worries — you can upgrade anytime.');
    }
  }, [params?.status]);

  const onUpgrade = async (interval: 'month' | 'year') => {
    if (submitting) return;
    if (Platform.OS === 'android' && !googleCheckout) {
      Alert.alert('Subscriptions unavailable', 'New Android subscriptions use Google Play. Please try again later. Your existing access is unchanged.');
      return;
    }
    setSubmitting(interval);
    try {
      if (googleCheckout) {
        if (!google.enabled) throw new Error('Google Play subscriptions are not available in this version yet.');
        const verified = await google.purchase(interval);
        setStatus(verified);
        Alert.alert(
          verified.plan === 'family_plan' ? 'Subscription Active' : 'Purchase pending verification',
          verified.plan === 'family_plan' ? 'Your Kinnship subscription is now active.' : 'Your purchase will be rechecked. Please do not purchase again.',
        );
        return;
      }
      const returnUrl = 'kinnship://upgrade';
      const { checkout_url } = await createCheckoutSession(returnUrl, interval);
      if (!checkout_url) throw new Error('No checkout URL returned');
      if (Platform.OS === 'web') {
        window.location.href = checkout_url;
        return;
      }
      const result = await WebBrowser.openAuthSessionAsync(checkout_url, returnUrl);
      if (result.type === 'success' || result.type === 'cancel' || result.type === 'dismiss') {
        await load();
      }
    } catch (e: any) {
      if (!e?.userCancelled) Alert.alert('Could not complete checkout', e?.response?.data?.detail || e?.message || 'Please try again.');
    } finally {
      setSubmitting(null);
    }
  };

  const restore = async () => {
    setRestoring(true);
    try {
      const verified = await google.restore();
      setStatus(verified);
      Alert.alert('Restore complete', verified.plan === 'family_plan'
        ? 'Your subscription access is available.' : 'No active purchase was found for this Kinnship account.');
    } catch (e: any) {
      Alert.alert('Could not restore', e?.response?.data?.detail || e?.message || 'Try again later.');
    } finally { setRestoring(false); }
  };

  const onManage = async () => {
    // Manage Subscription is fully handled by the dedicated screen now (which
    // also gracefully mints a Stripe portal URL on demand). Avoid duplicating
    // the portal-fetch logic here.
    router.push('/manage-subscription');
  };

  const isPaid = status?.plan === 'family_plan';
  // Never hardcode legacy fallback dollar prices ($11.99 / $43.89 savings) on
  // the client; render only server-supplied plan prices for legacy Stripe
  // accounts and live store prices for Silver/Gold Google Play accounts.
  const monthly = findPlan(status, 'month');
  const annual = findPlan(status, 'year');
  const savings = status?.annual_savings_cents ?? annual?.savings_cents ?? 0;
  const savingsLabel = savings > 0 ? `Save ${formatPrice(savings)}` : null;

  if (status?.silver_gold?.available) {
    const tierStatus = status.silver_gold;
    const complete = async (action: () => Promise<BillingStatus>) => {
      try {
        const verified = await action();
        setStatus(verified);
        const active = ['verified_paid', 'provider_grace', 'legacy_paid'].includes(
          verified.silver_gold?.financial_state || '',
        );
        Alert.alert(active ? 'Subscription verified' : 'Verification pending',
          active ? 'Your family plan is available.' : 'Please do not purchase again while your subscription is being verified.');
      } catch (error: any) {
        if (!error?.userCancelled) Alert.alert('Billing verification', error?.message || 'Please retry later.');
      }
    };
    return (
      <SafeAreaView style={styles.safe} edges={['top']}>
        <View style={styles.header}>
          <TouchableOpacity testID="upgrade-back"
            accessibilityLabel="Back"
            onPress={() => (router.canGoBack() ? router.back() : router.replace('/(tabs)/dashboard'))}
            style={styles.backBtn}>
            <Icon name="arrow-back" size={28} color={Colors.textPrimary} />
          </TouchableOpacity>
          <Text style={styles.headerTitle}>Family plans</Text>
          <View style={{ width: 44 }} />
        </View>
        <SilverGoldPlans options={tiers.options} loadingPrices={tiers.loadingPrices}
          memberCount={tierStatus.member_count} memberLimit={tierStatus.member_limit}
          tier={tierStatus.tier} overCapacity={tierStatus.over_capacity}
          canPurchase={googleCheckout && (tierStatus.can_purchase || tierStatus.can_replace === true)} busy={tiers.busy}
          currentPeriod={tierStatus.interval}
          trialing={tierStatus.replacement_source?.provider_status === 'trialing'}
          pendingChange={tierStatus.replacement_source?.has_pending_change === true}
          error={tiers.error || (tierStatus.requires_review
            ? 'Billing ownership or account eligibility needs review. Your existing records and billing management remain available.'
            : null)}
          paidThrough={tierStatus.paid_through ? new Date(tierStatus.paid_through).toLocaleDateString() : null}
          cancelAtPeriodEnd={tierStatus.cancel_at_period_end}
          providerGrace={tierStatus.financial_state === 'provider_grace'}
          billingAccess={tierStatus.billing_access}
          onPurchase={id => { void complete(() => tiers.purchase(id)); }}
          onRestore={() => { void complete(tiers.restore); }}
          onManage={() => { void onManage(); }} />
      </SafeAreaView>
    );
  }

  return (
    <SafeAreaView style={styles.safe} edges={['top']}>
      <View style={styles.header}>
        <TouchableOpacity
          testID="upgrade-back"
          onPress={() => (router.canGoBack() ? router.back() : router.replace('/(tabs)/dashboard'))}
          style={styles.backBtn}
        >
          <Icon name="arrow-back" size={28} color={Colors.textPrimary} />
        </TouchableOpacity>
        <Text style={styles.headerTitle}>{isPaid ? 'Your Plan' : androidStripeRetired ? 'Subscriptions' : 'Upgrade'}</Text>
        <View style={{ width: 44 }} />
      </View>

      <ScrollView contentContainerStyle={styles.scroll}>
        {loading ? (
          <ActivityIndicator color={Colors.primary} style={{ marginTop: 40 }} />
        ) : (
          <>
            <View style={styles.heroCard}>
              <Image
                source={require('../assets/images/kinnship-logo-dark.png')}
                style={styles.heroLogo}
                resizeMode="contain"
                accessible
                accessibilityLabel="Kinnship shield and checkmark logo"
              />
              <Text style={styles.heroTitle}>
                {isPaid ? (status?.plan_label || 'Your Subscription') : 'Kinnship Subscriptions'}
              </Text>
              <Text style={styles.heroSub}>
                {isPaid
                  ? `You're on the ${status?.plan_label || 'active subscription'}. All safety and caregiving features are unlocked.`
                  : androidStripeRetired
                  ? 'New Android subscriptions use Google Play. Your current access is unchanged.'
                  : 'Choose Silver (up to 3 people) or Gold (up to 9 people). Both include all safety and caregiving features.'}
              </Text>
              {isPaid && status?.current_period_end ? (
                <Text style={styles.periodLine}>
                  Renews on {new Date(status.current_period_end).toLocaleDateString()}
                </Text>
              ) : null}
            </View>

            {/* Features list */}
            {(!androidStripeRetired || isPaid) && <View style={styles.featuresCard}>
              <Text style={styles.featuresLabel}>WHAT&apos;S INCLUDED</Text>
              {FEATURES.map((f) => (
                <Text key={f} style={styles.featureLine}>{f}</Text>
              ))}
            </View>}

            {!isPaid ? (
              <>
                {loadError ? (
                  <View style={styles.errorBanner} testID="upgrade-load-error">
                    <Text style={styles.errorBannerText}>⚠️ {loadError}</Text>
                  </View>
                ) : null}

                {googleCheckout ? (
                  <>
                    {(!google.enabled || google.error) ? (
                      <Text style={styles.footer}>
                        {!google.enabled ? 'Google Play subscriptions are not available in this version yet.' : google.error}
                      </Text>
                    ) : null}
                    {(['year', 'month'] as const).map(interval => (
                      <PlanOption
                        key={interval}
                        testID={`upgrade-google-${interval}`}
                        title={interval === 'year' ? 'Annual' : 'Monthly'}
                        price={google.plans[interval]?.product.priceString || 'Price unavailable'}
                        pricePerMonth={interval === 'year' ? 'Billed annually · auto-renews until cancelled' : 'Billed monthly · auto-renews until cancelled'}
                        ctaLabel={submitting === interval ? 'Processing…' : `Choose ${interval === 'year' ? 'Annual' : 'Monthly'}`}
                        ctaTestID={`upgrade-google-buy-${interval}`}
                        submitting={submitting === interval}
                        disabled={!google.plans[interval] || !!submitting || restoring || !!loadError}
                        onPress={() => onUpgrade(interval)}
                      />
                    ))}
                  </>
                ) : androidStripeRetired ? (
                  <View style={styles.errorBanner} testID="android-stripe-retired">
                    <Text style={styles.errorBannerText}>
                      Google Play subscription options are not available right now. Please try again later.
                    </Text>
                  </View>
                ) : (
                  <>
                {annual ? (
                /* Annual plan (recommended, highlighted) */
                <PlanOption
                  testID="upgrade-plan-annual"
                  title="Annual"
                  price={priceLine(annual)}
                  pricePerMonth={`Just $${(annual.amount_cents / 12 / 100).toFixed(2)}/mo billed yearly`}
                  badge="Best Value"
                  savings={savingsLabel}
                  highlighted
                  ctaLabel={submitting === 'year' ? 'Loading…' : 'Choose Annual'}
                  ctaTestID="upgrade-cta-annual"
                  submitting={submitting === 'year'}
                  onPress={() => onUpgrade('year')}
                />
                ) : null}

                {monthly ? (
                /* Monthly plan */
                <PlanOption
                  testID="upgrade-plan-monthly"
                  title="Monthly"
                  price={priceLine(monthly)}
                  pricePerMonth="Billed every month · cancel anytime"
                  ctaLabel={submitting === 'month' ? 'Loading…' : 'Choose Monthly'}
                  ctaTestID="upgrade-cta-monthly"
                  submitting={submitting === 'month'}
                  onPress={() => onUpgrade('month')}
                />
                ) : null}

                {!annual && !monthly ? (
                  <View style={styles.errorBanner} testID="upgrade-prices-unavailable">
                    <Text style={styles.errorBannerText}>
                      Subscription pricing is currently unavailable. Pull to refresh or try again in a moment.
                    </Text>
                  </View>
                ) : null}
                  </>
                )}
              </>
            ) : (
              <View style={styles.activePlanCard} testID="upgrade-current-plan">
                <Text style={styles.activePlanEyebrow}>YOUR CURRENT PLAN</Text>
                <Text style={styles.activePlanTitle}>
                  {status?.plan_label || 'Active Subscription'}
                </Text>
                <Text style={styles.activePlanPrice}>
                  {status?.paid_plan ? (
                    `${formatPrice(status.paid_plan.amount_cents)} / ${status.paid_plan.interval}`
                  ) : '—'}
                </Text>
                <TouchableOpacity
                  testID="upgrade-manage"
                  style={[styles.ctaSecondary]}
                  onPress={onManage}
                  activeOpacity={0.85}
                >
                  <Text style={styles.ctaSecondaryText}>
                    Manage Subscription
                  </Text>
                </TouchableOpacity>
              </View>
            )}

            {google.enabled && (
              <TouchableOpacity testID="google-restore" onPress={restore}
                disabled={restoring || !!submitting} style={styles.ctaSecondary}>
                <Text style={styles.ctaSecondaryText}>{restoring ? 'Restoring…' : 'Restore Google Play purchases'}</Text>
              </TouchableOpacity>
            )}
            <Text style={styles.footer}>
              {androidStripeRetired
                ? 'Existing subscriptions keep their current terms and can still be managed in Manage Subscription.'
                : googleCheckout
                ? 'New Android subscriptions are billed by Google Play and renew automatically until cancelled. Manage or cancel in Google Play. Existing Stripe subscriptions remain separate.'
                : 'Payments are processed securely by Stripe. Your card is charged immediately and your subscription renews automatically until cancelled.'}
            </Text>

            <View style={{ height: 16 }} />
            {Platform.OS !== 'android' && !googleCheckout && <TouchableOpacity
              onPress={() => Linking.openURL('https://stripe.com/legal/consumer')}
              hitSlop={10}
            >
              <Text style={styles.fineprint}>Powered by Stripe</Text>
            </TouchableOpacity>}
          </>
        )}
      </ScrollView>
    </SafeAreaView>
  );
}

function PlanOption(props: {
  testID: string;
  title: string;
  price: string;
  pricePerMonth: string;
  badge?: string;
  savings?: string | null;
  highlighted?: boolean;
  ctaLabel: string;
  ctaTestID: string;
  submitting: boolean;
  disabled?: boolean;
  onPress: () => void;
}) {
  return (
    <View
      testID={props.testID}
      style={[styles.planOption, props.highlighted && styles.planOptionHighlighted]}
    >
      {props.badge ? (
        <View style={[styles.bestBadge, !props.highlighted && styles.bestBadgeDim]}>
          <Text style={styles.bestBadgeText}>⭐ {props.badge}</Text>
        </View>
      ) : null}
      <View style={styles.planOptionTop}>
        <View style={{ flex: 1, paddingRight: 8 }}>
          <Text style={styles.planOptionTitle}>{props.title}</Text>
          <Text style={styles.planOptionPrice}>{props.price}</Text>
          <Text style={styles.planOptionPerMonth}>{props.pricePerMonth}</Text>
        </View>
        {props.savings ? (
          <View style={styles.savingsPill}>
            <Text style={styles.savingsPillText}>{props.savings}</Text>
          </View>
        ) : null}
      </View>
      <TouchableOpacity
        testID={props.ctaTestID}
        style={[
          styles.cta,
          props.highlighted ? styles.ctaPrimary : styles.ctaMonochrome,
          props.submitting && { opacity: 0.6 },
        ]}
        onPress={props.onPress}
        disabled={props.submitting || props.disabled}
        activeOpacity={0.85}
      >
        {props.submitting ? (
          <ActivityIndicator color={props.highlighted ? Colors.surface : Colors.primary} />
        ) : (
          <Text
            style={[
              styles.ctaText,
              !props.highlighted && { color: Colors.primary },
            ]}
          >
            {props.ctaLabel}
          </Text>
        )}
      </TouchableOpacity>
    </View>
  );
}

const styles = StyleSheet.create({
  safe: { flex: 1, backgroundColor: Colors.background },
  header: {
    flexDirection: 'row', alignItems: 'center', justifyContent: 'space-between',
    paddingHorizontal: 12, paddingVertical: 8,
    borderBottomWidth: 1, borderBottomColor: Colors.border, backgroundColor: Colors.surface,
  },
  backBtn: { width: 52, height: 52, alignItems: 'center', justifyContent: 'center' },
  headerTitle: { fontSize: 17, fontWeight: '800', color: Colors.textPrimary, flex: 1, textAlign: 'center' },
  scroll: { padding: 20, paddingBottom: 56 },
  heroCard: {
    backgroundColor: Colors.surface, borderRadius: 18, padding: 20, alignItems: 'center',
    borderWidth: 1, borderColor: Colors.border,
    boxShadow: '0px 6px 18px rgba(27,94,53,0.10)' as any,
  },
  heroLogo: { width: 56, height: 56, marginBottom: 6 },
  heroTitle: { fontSize: 22, fontWeight: '900', color: Colors.textPrimary, textAlign: 'center' },
  heroSub: { fontSize: 14, color: Colors.textSecondary, textAlign: 'center', marginTop: 6, lineHeight: 20 },
  periodLine: { marginTop: 8, fontSize: 13, color: Colors.textTertiary, fontWeight: '600' },

  featuresCard: {
    marginTop: 16,
    backgroundColor: Colors.surface,
    borderRadius: 14,
    padding: 16,
    borderWidth: 1,
    borderColor: Colors.border,
  },
  featuresLabel: { fontSize: 11, fontWeight: '800', color: Colors.textTertiary, letterSpacing: 1.2, marginBottom: 8 },
  featureLine: { fontSize: 14, color: Colors.textPrimary, lineHeight: 24 },

  planOption: {
    marginTop: 16,
    backgroundColor: Colors.surface,
    borderRadius: 18,
    padding: 18,
    borderWidth: 1.5,
    borderColor: Colors.border,
    position: 'relative',
  },
  planOptionHighlighted: {
    borderColor: Colors.primary,
    borderWidth: 2.5,
    boxShadow: '0px 10px 22px rgba(27,94,53,0.18)' as any,
    transform: [{ scale: 1.0 }],
  },
  bestBadge: {
    position: 'absolute',
    top: -12,
    left: 18,
    backgroundColor: Colors.primary,
    paddingHorizontal: 12,
    paddingVertical: 5,
    borderRadius: 999,
    boxShadow: '0px 4px 8px rgba(27,94,53,0.30)' as any,
  },
  bestBadgeDim: { backgroundColor: Colors.textTertiary },
  bestBadgeText: { color: Colors.surface, fontSize: 11, fontWeight: '900', letterSpacing: 0.4 },

  planOptionTop: { flexDirection: 'row', alignItems: 'center', marginTop: 4, marginBottom: 14 },
  planOptionTitle: { fontSize: 16, fontWeight: '800', color: Colors.textPrimary, marginBottom: 2 },
  planOptionPrice: { fontSize: 26, fontWeight: '900', color: Colors.primary, marginTop: 2 },
  planOptionPerMonth: { fontSize: 12.5, color: Colors.textSecondary, marginTop: 4, lineHeight: 18 },

  savingsPill: {
    backgroundColor: Colors.successBg,
    paddingHorizontal: 12,
    paddingVertical: 8,
    borderRadius: 12,
    borderWidth: 1.5,
    borderColor: Colors.success,
  },
  savingsPillText: { fontSize: 13, fontWeight: '900', color: Colors.success },

  cta: {
    height: 52, borderRadius: 14,
    alignItems: 'center', justifyContent: 'center',
  },
  ctaPrimary: {
    backgroundColor: Colors.primary,
    boxShadow: '0px 6px 12px rgba(27,94,53,0.22)' as any,
  },
  ctaMonochrome: {
    backgroundColor: Colors.surface,
    borderWidth: 2,
    borderColor: Colors.primary,
  },
  ctaText: { color: Colors.surface, fontSize: 16, fontWeight: '800' },
  ctaSecondary: {
    marginTop: 16,
    height: 52,
    borderRadius: 14,
    alignItems: 'center',
    justifyContent: 'center',
    backgroundColor: Colors.surface,
    borderWidth: 2,
    borderColor: Colors.primary,
  },
  ctaSecondaryText: { color: Colors.primary, fontSize: 16, fontWeight: '800' },

  activePlanCard: {
    marginTop: 16, backgroundColor: Colors.surface, borderRadius: 18, padding: 18,
    borderWidth: 2, borderColor: Colors.primary,
    boxShadow: '0px 6px 14px rgba(27,94,53,0.14)' as any,
  },
  activePlanEyebrow: { fontSize: 11, fontWeight: '800', color: Colors.textTertiary, letterSpacing: 1.2 },
  activePlanTitle: { fontSize: 20, fontWeight: '900', color: Colors.textPrimary, marginTop: 4 },
  activePlanPrice: { fontSize: 18, fontWeight: '800', color: Colors.primary, marginTop: 4 },

  footer: { marginTop: 24, fontSize: 12, color: Colors.textTertiary, textAlign: 'center', lineHeight: 18 },
  fineprint: { fontSize: 12, color: Colors.textTertiary, textAlign: 'center', textDecorationLine: 'underline' },
  errorBanner: {
    marginTop: 16, padding: 12, borderRadius: 10,
    backgroundColor: '#FFF7E6', borderWidth: 1, borderColor: '#F2D38A',
  },
  errorBannerText: { color: '#8A5A00', fontSize: 12.5, lineHeight: 18, fontWeight: '600' },
});
