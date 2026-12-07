import React, { useEffect, useMemo, useState } from 'react';
import {
  ActivityIndicator,
  ScrollView,
  StyleSheet,
  Text,
  TouchableOpacity,
  useWindowDimensions,
  View,
} from 'react-native';
import { Colors } from './theme';
import { annualSavingsPercent } from './tierPricing';
import type { TierCheckoutQuote } from './googleTierTerms';

export type TierPlanOption = {
  id: string;
  tier: 'silver' | 'gold';
  period: 'month' | 'year';
  price: string;
  amount?: number;
  currencyCode?: string;
  trialDisclosure?: string;
  checkoutQuote?: TierCheckoutQuote;
  unavailableReason?: string;
};

type SilverGoldPlansProps = {
  billingAccess?: {
    stage: string; courtesy_until?: string; sos_until?: string;
  };
  options: TierPlanOption[];
  memberCount: number;
  memberLimit: number | null;
  tier: string;
  overCapacity: boolean;
  canPurchase: boolean;
  busy: boolean;
  loadingPrices?: boolean;
  error: string | null;
  paidThrough?: string | null;
  cancelAtPeriodEnd?: boolean;
  providerGrace?: boolean;
  currentPeriod?: 'month' | 'year' | null;
  trialing?: boolean;
  pendingChange?: boolean;
  onPurchase: (id: string) => void;
  onRestore: () => void;
  onManage: () => void;
};

const FEATURES = [
  'Daily check-ins and SOS',
  'Medication and routine reminders',
  'Weekly compliance charts',
  'Priority SOS push to family',
  'Cancel anytime',
];

const PLAN_DETAILS = {
  silver: { name: 'Silver', limit: 3, description: 'For a small, close-knit care circle.' },
  gold: { name: 'Gold', limit: 9, description: 'For a larger family and support team.' },
} as const;

export default function SilverGoldPlans({
  billingAccess,
  options,
  memberCount,
  memberLimit,
  tier,
  overCapacity,
  canPurchase,
  busy,
  loadingPrices = false,
  error,
  paidThrough,
  cancelAtPeriodEnd = false,
  providerGrace = false,
  currentPeriod,
  trialing = false,
  pendingChange = false,
  onPurchase,
  onRestore,
  onManage,
}: SilverGoldPlansProps) {
  const { width, fontScale } = useWindowDimensions();
  const currentTier = tier.toLowerCase() === 'silver' || tier.toLowerCase() === 'gold'
    ? tier.toLowerCase() as 'silver' | 'gold'
    : null;
  const [selectedTier, setSelectedTier] = useState<'silver' | 'gold'>(currentTier || 'silver');
  const [selectedPeriod, setSelectedPeriod] = useState<'month' | 'year'>(currentPeriod || 'month');

  useEffect(() => {
    if (currentTier) setSelectedTier(currentTier);
  }, [currentTier]);
  useEffect(() => {
    if (currentPeriod) setSelectedPeriod(currentPeriod);
  }, [currentPeriod]);

  const selectedOption = useMemo(
    () => options.find(option => option.tier === selectedTier && option.period === selectedPeriod),
    [options, selectedTier, selectedPeriod],
  );
  const tierOptions = options.filter(option => option.tier === selectedTier);
  const noPlans = options.length === 0;
  const purchaseDisabled = loadingPrices || busy || !canPurchase || !selectedOption || !!selectedOption.unavailableReason;
  const missingPrice = loadingPrices ? 'Loading prices…' : 'Not available';
  const stackTierCards = width < 390 || fontScale > 1.2;
  const limit = memberLimit ?? (currentTier ? PLAN_DETAILS[currentTier].limit : PLAN_DETAILS[selectedTier].limit);
  const limitText = limit === 1 ? '1 person total, including the account holder' : `${limit} people total, including the account holder`;
  const savingsForTier = (planTier: 'silver' | 'gold') => {
    const monthly = options.find(option => option.tier === planTier && option.period === 'month');
    const annual = options.find(option => option.tier === planTier && option.period === 'year');
    return annualSavingsPercent(monthly, annual);
  };
  const selectedSavings = savingsForTier(selectedTier);

  const purchase = () => {
    if (canPurchase && !loadingPrices && !busy && selectedOption && !selectedOption.unavailableReason) onPurchase(selectedOption.id);
  };

  return (
    <ScrollView
      style={styles.container}
      contentContainerStyle={styles.content}
      testID="silver-gold-plans"
    >
      <View style={styles.intro}>
        <Text style={styles.eyebrow}>KINNSHIP FAMILY PLANS</Text>
        <Text style={styles.title}>Choose the right care circle</Text>
        <Text style={styles.subtitle}>
          Both plans include the same safety and caregiving features. Choose by how many people need access.
        </Text>
      </View>
      {billingAccess && ['courtesy', 'sos_only', 'restricted', 'verification_pending'].includes(billingAccess.stage) ? (
        <View style={styles.capacityCard} accessibilityLiveRegion="polite" testID="billing-access-stage">
          <Text style={styles.sectionLabel}>
            {billingAccess.stage === 'courtesy' ? 'FULL COURTESY ACCESS' :
              billingAccess.stage === 'sos_only' ? 'SOS-ONLY PROTECTION' :
                billingAccess.stage === 'restricted' ? 'SUBSCRIPTION REQUIRED' : 'VERIFICATION PENDING'}
          </Text>
          <Text style={styles.capacityCopy}>
            {billingAccess.stage === 'courtesy'
              ? `All plan features continue until ${new Date(billingAccess.courtesy_until!).toLocaleString()}. Then routine GPS sharing, medication/routine alerts and check-ins pause; SOS-only protection continues until ${new Date(billingAccess.sos_until!).toLocaleString()}.`
              : billingAccess.stage === 'sos_only'
                ? `Routine GPS sharing, medication/routine alerts and check-ins are paused. Use another care arrangement. New SOS remains available until ${new Date(billingAccess.sos_until!).toLocaleString()}.`
                : billingAccess.stage === 'restricted'
                  ? 'New paid services and new SOS requests are unavailable. Resubscribe to restore access.'
                  : 'Your billing state could not yet be verified. Restore or verify your purchase before relying on new paid services.'}
          </Text>
          <Text style={styles.capacityCopy}>
            Your account, family and saved records are preserved. An already-active SOS is never interrupted.
          </Text>
        </View>
      ) : null}

      {currentTier ? (
        <View style={styles.statusCard} accessibilityLiveRegion="polite">
          <Text style={styles.statusTitle}>Your {PLAN_DETAILS[currentTier].name} plan</Text>
          {providerGrace ? (
            <Text style={styles.statusBody}>
              Google Play reports a billing grace period. Check your payment method in Manage plan.
            </Text>
          ) : null}
          {paidThrough ? (
            <Text style={styles.statusBody}>
              {providerGrace
                ? `Last paid period ends on ${paidThrough}.`
                : trialing
                ? `Your trial ends on ${paidThrough}.`
                : cancelAtPeriodEnd
                ? `Your plan is set to end on ${paidThrough}.`
                : `Your plan is paid through ${paidThrough}.`}
            </Text>
          ) : (
            <Text style={styles.statusBody}>Your plan is active.</Text>
          )}
          {cancelAtPeriodEnd ? (
            <Text style={styles.statusNote}>It will not renew after that date.</Text>
          ) : null}
          {pendingChange ? (
            <Text style={styles.statusNote} testID="pending-plan-change">
              Google Play reports an upcoming billing change or payment. Your current verified plan is shown here; use Manage plan for details.
            </Text>
          ) : null}
        </View>
      ) : null}

      <View style={styles.capacityCard} accessibilityLiveRegion="polite">
        <View style={styles.capacityHeading}>
          <Text style={styles.sectionLabel}>YOUR FAMILY</Text>
          <Text style={styles.memberCount}>{memberCount} {memberCount === 1 ? 'person' : 'people'}</Text>
        </View>
        <Text style={styles.capacityCopy}>
          {currentTier ? `Current plan includes ${limitText}.` : 'The account holder counts as one person.'}
        </Text>
        {overCapacity ? (
          <Text style={styles.capacityWarning} testID="over-capacity">
            Your family is over the current plan limit. Choose a plan with enough room, or manage your plan for help.
          </Text>
        ) : null}
      </View>

      <Text style={styles.sectionLabel}>SELECT A PLAN</Text>
      <View testID="tier-choices" style={[styles.tierChoices, stackTierCards && styles.tierChoicesStacked]}>
        {(['silver', 'gold'] as const).map(planTier => {
          const selected = selectedTier === planTier;
          const detail = PLAN_DETAILS[planTier];
          const monthly = options.find(option => option.tier === planTier && option.period === 'month');
          const annual = options.find(option => option.tier === planTier && option.period === 'year');
          const savings = savingsForTier(planTier);
          return (
            <TouchableOpacity
              key={planTier}
              testID={`select-${planTier}`}
              accessibilityRole="button"
              accessibilityState={{ selected }}
              accessibilityLabel={`${detail.name}, ${detail.limit} people total including the account holder. Monthly ${monthly?.price ?? missingPrice}; annual ${annual?.price ?? missingPrice}${savings === null ? '' : `; save ${savings.toFixed(1)} percent annually`}`}
              onPress={() => setSelectedTier(planTier)}
              style={[
                styles.tierChoice,
                stackTierCards && styles.tierChoiceStacked,
                planTier === 'gold' && styles.goldChoice,
                selected && (planTier === 'gold' ? styles.goldChoiceSelected : styles.tierChoiceSelected),
              ]}
              activeOpacity={0.82}
            >
              <View style={styles.tierChoiceTop}>
                <Text style={styles.tierName}>{detail.name}</Text>
                {currentTier === planTier ? <Text style={styles.currentTag}>CURRENT</Text> : null}
              </View>
              <Text style={styles.tierLimit}>{detail.limit} people total</Text>
              <Text style={styles.tierHolder}>including the account holder</Text>
              <View style={styles.cardPricing}>
                <View style={styles.cardPriceRow}>
                  <Text style={styles.cardPrice}>{monthly?.price ?? missingPrice}</Text>
                  <Text style={styles.cardPricePeriod}>/ month</Text>
                </View>
                <View style={styles.cardPriceRow}>
                  <Text style={styles.cardPrice}>{annual?.price ?? missingPrice}</Text>
                  <Text style={styles.cardPricePeriod}>/ year</Text>
                </View>
              </View>
              {savings !== null ? (
                <View style={styles.savingsBadge} testID={`savings-${planTier}`}>
                  <Text style={styles.savingsText}>Save {savings.toFixed(1)}% annually</Text>
                </View>
              ) : null}
              <Text style={styles.tierDescription}>{detail.description}</Text>
            </TouchableOpacity>
          );
        })}
      </View>

      <View style={styles.featurePanel}>
        <Text style={styles.sectionLabel}>INCLUDED IN BOTH PLANS</Text>
        {FEATURES.map(feature => (
          <View key={feature} style={styles.featureRow}>
            <View style={styles.featureMark} accessibilityElementsHidden />
            <Text style={styles.featureText}>{feature}</Text>
          </View>
        ))}
      </View>

      <View style={styles.billingPanel}>
        <Text style={styles.sectionLabel}>BILLING</Text>
        <View style={styles.periodChoices}>
          {(['month', 'year'] as const).map(period => {
            const available = tierOptions.some(option => option.period === period);
            const selected = selectedPeriod === period;
            return (
              <TouchableOpacity
                key={period}
                testID={`select-period-${period}`}
                accessibilityRole="button"
                accessibilityState={{ selected, disabled: !available }}
                disabled={!available}
                onPress={() => setSelectedPeriod(period)}
                style={[
                  styles.periodChoice,
                  selected && (selectedTier === 'gold' ? styles.goldPeriodChoiceSelected : styles.periodChoiceSelected),
                  !available && styles.unavailableChoice,
                ]}
                activeOpacity={0.82}
              >
                <Text style={[
                  styles.periodTitle,
                  selected && styles.periodTitleSelected,
                  selected && selectedTier === 'gold' && styles.goldPeriodTitleSelected,
                ]}>
                  {period === 'month' ? 'Monthly' : 'Annual'}
                </Text>
                <Text style={styles.periodCaption}>
                  {available ? (period === 'month' ? 'Billed every month' : 'Billed once a year') : missingPrice}
                </Text>
                {period === 'year' && selectedSavings !== null ? (
                  <Text style={[
                    styles.periodSavings,
                    selected && (selectedTier === 'gold' ? styles.goldPeriodSavingsSelected : styles.silverPeriodSavingsSelected),
                  ]}>Save up to {selectedSavings.toFixed(1)}%</Text>
                ) : null}
              </TouchableOpacity>
            );
          })}
        </View>
        {loadingPrices ? (
          <View style={styles.unavailableNotice} testID="plan-prices-loading" accessibilityLiveRegion="polite">
            <ActivityIndicator accessibilityLabel="Loading Google Play prices" />
            <Text style={styles.unavailableCopy}>Loading Google Play prices…</Text>
          </View>
        ) : selectedOption ? (
          <View style={styles.priceBlock} testID="selected-price">
            <Text style={styles.price}>{selectedOption.price}</Text>
            <Text style={styles.pricePeriod}>per {selectedPeriod === 'month' ? 'month' : 'year'}</Text>
            {selectedOption.trialDisclosure ? (
              <Text style={styles.trialDisclosure}>{selectedOption.trialDisclosure}</Text>
            ) : null}
          </View>
        ) : (
          <View style={styles.unavailableNotice} testID="price-unavailable">
            <Text style={styles.unavailableTitle}>This billing option is unavailable</Text>
            <Text style={styles.unavailableCopy}>
              {noPlans
                ? 'Plan prices are not available right now. Please try again later or restore a purchase.'
                : 'Choose another billing period, or check back later.'}
            </Text>
          </View>
        )}
      </View>

      {error ? (
        <View style={styles.errorPanel} testID="plan-error" accessibilityRole="alert" accessibilityLiveRegion="assertive">
          <Text style={styles.errorTitle}>We could not update your plan</Text>
          <Text style={styles.errorCopy}>{error}</Text>
          <Text style={styles.errorHint}>You can try again, restore a purchase, or manage your plan.</Text>
        </View>
      ) : null}

      {!loadingPrices && !canPurchase && !busy && !error ? (
        <Text style={styles.unavailableCopy} testID="purchase-unavailable">
          Purchasing is not available right now. You can restore a purchase or manage your plan below.
        </Text>
      ) : null}

      <TouchableOpacity
        testID="purchase-plan"
        accessibilityRole="button"
        accessibilityState={{ disabled: purchaseDisabled, busy: busy || loadingPrices }}
        onPress={purchase}
        disabled={purchaseDisabled}
        style={[
          styles.purchaseButton,
          selectedTier === 'gold' && !purchaseDisabled && styles.goldPurchaseButton,
          purchaseDisabled && styles.disabledButton,
        ]}
        activeOpacity={0.84}
      >
        {busy ? (
          <>
            <ActivityIndicator color={selectedTier === 'gold' && !purchaseDisabled ? Colors.textPrimary : Colors.surface} />
            <Text style={[
              styles.purchaseText,
              selectedTier === 'gold' && !purchaseDisabled && styles.goldPurchaseText,
            ]}>Please wait…</Text>
          </>
        ) : (
          <Text style={[
            styles.purchaseText,
            selectedTier === 'gold' && !purchaseDisabled && styles.goldPurchaseText,
          ]}>
            {selectedOption?.unavailableReason
              || (loadingPrices ? 'Loading prices…' : selectedOption ? `Continue with ${PLAN_DETAILS[selectedTier].name}` : 'Plan unavailable')}
          </Text>
        )}
      </TouchableOpacity>

      <View style={styles.secondaryActions}>
        <TouchableOpacity
          testID="restore-purchases"
          accessibilityRole="button"
          onPress={onRestore}
          disabled={busy}
          style={[styles.secondaryButton, busy && styles.disabledSecondary]}
          activeOpacity={0.8}
        >
          <Text style={styles.secondaryText}>Restore a purchase</Text>
        </TouchableOpacity>
        <TouchableOpacity
          testID="manage-plan"
          accessibilityRole="button"
          onPress={onManage}
          disabled={busy}
          style={[styles.secondaryButton, busy && styles.disabledSecondary]}
          activeOpacity={0.8}
        >
          <Text style={styles.secondaryText}>Manage plan</Text>
        </TouchableOpacity>
      </View>
      <Text style={styles.footer}>
        Prices are shown as provided by your app store. Your family and plan details are managed by Kinnship.
      </Text>
    </ScrollView>
  );
}

const styles = StyleSheet.create({
  container: { flex: 1, backgroundColor: Colors.background },
  content: { paddingHorizontal: 20, paddingTop: 22, paddingBottom: 44 },
  intro: { marginBottom: 20 },
  eyebrow: { color: Colors.primary, fontSize: 11, fontWeight: '800', letterSpacing: 1.4 },
  title: { color: Colors.textPrimary, fontSize: 27, lineHeight: 33, fontWeight: '900', marginTop: 8 },
  subtitle: { color: Colors.textSecondary, fontSize: 15, lineHeight: 22, marginTop: 8 },
  statusCard: { backgroundColor: Colors.successBg, borderColor: Colors.success, borderWidth: 1, borderRadius: 14, padding: 15, marginBottom: 14 },
  statusTitle: { color: Colors.textPrimary, fontWeight: '800', fontSize: 16 },
  statusBody: { color: Colors.textPrimary, fontSize: 14, lineHeight: 20, marginTop: 5 },
  statusNote: { color: Colors.textSecondary, fontSize: 13, lineHeight: 18, marginTop: 3 },
  capacityCard: { borderRadius: 14, borderWidth: 1, borderColor: Colors.border, backgroundColor: Colors.surface, padding: 16, marginBottom: 22 },
  capacityHeading: { flexDirection: 'row', alignItems: 'center', justifyContent: 'space-between' },
  sectionLabel: { color: Colors.textTertiary, fontSize: 11, letterSpacing: 1.1, fontWeight: '800', marginBottom: 10 },
  memberCount: { color: Colors.textPrimary, fontSize: 15, fontWeight: '800' },
  capacityCopy: { color: Colors.textSecondary, fontSize: 13, lineHeight: 19, marginTop: 1 },
  capacityWarning: { color: Colors.warning, fontSize: 13, lineHeight: 19, fontWeight: '700', marginTop: 8 },
  tierChoices: { flexDirection: 'row', gap: 10, marginBottom: 20 },
  tierChoicesStacked: { flexDirection: 'column' },
  tierChoice: { flex: 1, minWidth: 0, backgroundColor: Colors.tertiary, borderColor: Colors.primary, borderWidth: 1.5, borderRadius: 15, padding: 13 },
  tierChoiceStacked: { flex: 0, width: '100%' },
  tierChoiceSelected: { borderColor: Colors.primary, backgroundColor: '#EAF3DE', borderWidth: 2 },
  goldChoice: { backgroundColor: '#FFF8E2', borderColor: '#E8D58D' },
  goldChoiceSelected: { borderColor: '#C3A83B', backgroundColor: '#FFF5CF', borderWidth: 2 },
  tierChoiceTop: { flexDirection: 'row', alignItems: 'center', justifyContent: 'space-between' },
  tierName: { color: Colors.textPrimary, fontSize: 19, fontWeight: '900' },
  currentTag: { color: Colors.primary, fontSize: 9, fontWeight: '900', letterSpacing: 0.6 },
  tierLimit: { color: Colors.textPrimary, fontSize: 14, fontWeight: '800', marginTop: 5 },
  tierHolder: { color: Colors.textSecondary, fontSize: 11, lineHeight: 15, marginTop: 1 },
  cardPricing: { marginTop: 7 },
  cardPriceRow: { flexDirection: 'row', alignItems: 'baseline', flexWrap: 'wrap' },
  cardPrice: { color: Colors.textPrimary, fontSize: 16, lineHeight: 22, fontWeight: '900', flexShrink: 1 },
  cardPricePeriod: { color: Colors.textSecondary, fontSize: 13, lineHeight: 19, marginLeft: 4 },
  savingsBadge: { alignSelf: 'flex-start', backgroundColor: '#D8F780', borderRadius: 11, paddingHorizontal: 8, paddingVertical: 3, marginTop: 4 },
  savingsText: { color: '#194B25', fontSize: 11, lineHeight: 15, fontWeight: '900' },
  tierDescription: { color: Colors.textPrimary, borderTopWidth: 1, borderTopColor: 'rgba(27, 94, 53, 0.16)', fontSize: 12, lineHeight: 17, marginTop: 8, paddingTop: 7 },
  featurePanel: { backgroundColor: Colors.surface, borderRadius: 14, borderWidth: 1, borderColor: Colors.border, padding: 16, marginBottom: 20 },
  featureRow: { flexDirection: 'row', alignItems: 'center', minHeight: 31 },
  featureMark: { width: 8, height: 8, borderRadius: 4, backgroundColor: Colors.primary, marginRight: 11 },
  featureText: { color: Colors.textPrimary, fontSize: 14, lineHeight: 20, flex: 1 },
  billingPanel: { backgroundColor: Colors.surface, borderRadius: 14, borderWidth: 1, borderColor: Colors.border, padding: 16 },
  periodChoices: { flexDirection: 'row', flexWrap: 'wrap', gap: 9 },
  periodChoice: { flexGrow: 1, flexBasis: 130, borderRadius: 11, borderWidth: 1.5, borderColor: Colors.border, padding: 12, minHeight: 66, justifyContent: 'center' },
  periodChoiceSelected: { borderColor: Colors.primary, backgroundColor: Colors.tertiary },
  goldPeriodChoiceSelected: { borderColor: '#947B26', backgroundColor: '#FFF5CF', borderWidth: 2 },
  unavailableChoice: { opacity: 0.55 },
  periodTitle: { color: Colors.textPrimary, fontSize: 15, fontWeight: '800' },
  periodTitleSelected: { color: Colors.primary },
  goldPeriodTitleSelected: { color: Colors.textPrimary },
  periodCaption: { color: Colors.textSecondary, fontSize: 11, lineHeight: 15, marginTop: 3 },
  periodSavings: { color: Colors.textSecondary, fontSize: 12, lineHeight: 16, fontWeight: '900', marginTop: 2 },
  silverPeriodSavingsSelected: { color: Colors.primary },
  goldPeriodSavingsSelected: { color: Colors.textPrimary },
  priceBlock: { flexDirection: 'row', alignItems: 'baseline', flexWrap: 'wrap', marginTop: 17 },
  price: { color: Colors.primary, fontSize: 28, lineHeight: 34, fontWeight: '900' },
  pricePeriod: { color: Colors.textSecondary, fontSize: 14, marginLeft: 6 },
  trialDisclosure: { flexBasis: '100%', color: Colors.textSecondary, fontSize: 12, lineHeight: 17, marginTop: 6 },
  unavailableNotice: { marginTop: 16, padding: 12, backgroundColor: Colors.warningBg, borderRadius: 10 },
  unavailableTitle: { color: Colors.textPrimary, fontSize: 14, fontWeight: '800' },
  unavailableCopy: { color: Colors.textSecondary, fontSize: 13, lineHeight: 19, marginTop: 5 },
  errorPanel: { marginTop: 14, padding: 14, borderRadius: 12, borderWidth: 1, borderColor: Colors.error, backgroundColor: Colors.errorBg },
  errorTitle: { color: Colors.error, fontSize: 14, fontWeight: '900' },
  errorCopy: { color: Colors.textPrimary, fontSize: 13, lineHeight: 19, marginTop: 5 },
  errorHint: { color: Colors.textSecondary, fontSize: 12, lineHeight: 17, marginTop: 5 },
  purchaseButton: { minHeight: 54, borderRadius: 14, marginTop: 18, backgroundColor: Colors.primary, flexDirection: 'row', alignItems: 'center', justifyContent: 'center', gap: 10 },
  goldPurchaseButton: { backgroundColor: '#FFF5CF', borderWidth: 1.5, borderColor: '#947B26' },
  disabledButton: { backgroundColor: Colors.textTertiary },
  purchaseText: { color: Colors.surface, fontSize: 16, fontWeight: '900' },
  goldPurchaseText: { color: Colors.textPrimary },
  secondaryActions: { flexDirection: 'row', gap: 10, marginTop: 11 },
  secondaryButton: { flex: 1, minHeight: 48, borderRadius: 12, borderWidth: 1.5, borderColor: Colors.primary, backgroundColor: Colors.surface, alignItems: 'center', justifyContent: 'center', paddingHorizontal: 8 },
  secondaryText: { color: Colors.primary, fontSize: 13, fontWeight: '800', textAlign: 'center' },
  disabledSecondary: { opacity: 0.55 },
  footer: { color: Colors.textTertiary, fontSize: 11, lineHeight: 17, textAlign: 'center', marginTop: 18 },
});
