import React, { useEffect, useMemo, useState } from 'react';
import {
  ActivityIndicator,
  ScrollView,
  StyleSheet,
  Text,
  TouchableOpacity,
  View,
} from 'react-native';
import { Colors } from './theme';

export type TierPlanOption = {
  id: string;
  tier: 'silver' | 'gold';
  period: 'month' | 'year';
  price: string;
  trialDisclosure?: string;
};

type SilverGoldPlansProps = {
  options: TierPlanOption[];
  memberCount: number;
  memberLimit: number | null;
  tier: string;
  overCapacity: boolean;
  canPurchase: boolean;
  busy: boolean;
  error: string | null;
  paidThrough?: string | null;
  cancelAtPeriodEnd?: boolean;
  providerGrace?: boolean;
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
  options,
  memberCount,
  memberLimit,
  tier,
  overCapacity,
  canPurchase,
  busy,
  error,
  paidThrough,
  cancelAtPeriodEnd = false,
  providerGrace = false,
  onPurchase,
  onRestore,
  onManage,
}: SilverGoldPlansProps) {
  const currentTier = tier.toLowerCase() === 'silver' || tier.toLowerCase() === 'gold'
    ? tier.toLowerCase() as 'silver' | 'gold'
    : null;
  const [selectedTier, setSelectedTier] = useState<'silver' | 'gold'>(currentTier || 'silver');
  const [selectedPeriod, setSelectedPeriod] = useState<'month' | 'year'>('month');

  useEffect(() => {
    if (currentTier) setSelectedTier(currentTier);
  }, [currentTier]);

  const selectedOption = useMemo(
    () => options.find(option => option.tier === selectedTier && option.period === selectedPeriod),
    [options, selectedTier, selectedPeriod],
  );
  const tierOptions = options.filter(option => option.tier === selectedTier);
  const noPlans = options.length === 0;
  const purchaseDisabled = busy || !canPurchase || !selectedOption;
  const limit = memberLimit ?? (currentTier ? PLAN_DETAILS[currentTier].limit : PLAN_DETAILS[selectedTier].limit);
  const limitText = limit === 1 ? '1 person total, including the account holder' : `${limit} people total, including the account holder`;

  const purchase = () => {
    if (canPurchase && !busy && selectedOption) onPurchase(selectedOption.id);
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
      <View style={styles.tierChoices}>
        {(['silver', 'gold'] as const).map(planTier => {
          const selected = selectedTier === planTier;
          const detail = PLAN_DETAILS[planTier];
          return (
            <TouchableOpacity
              key={planTier}
              testID={`select-${planTier}`}
              accessibilityRole="button"
              accessibilityState={{ selected }}
              onPress={() => setSelectedTier(planTier)}
              style={[styles.tierChoice, selected && styles.tierChoiceSelected, planTier === 'gold' && styles.goldChoice]}
              activeOpacity={0.82}
            >
              <View style={styles.tierChoiceTop}>
                <Text style={styles.tierName}>{detail.name}</Text>
                {currentTier === planTier ? <Text style={styles.currentTag}>CURRENT</Text> : null}
              </View>
              <Text style={styles.tierLimit}>{detail.limit} people total</Text>
              <Text style={styles.tierHolder}>including the account holder</Text>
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
                  selected && styles.periodChoiceSelected,
                  !available && styles.unavailableChoice,
                ]}
                activeOpacity={0.82}
              >
                <Text style={[styles.periodTitle, selected && styles.periodTitleSelected]}>
                  {period === 'month' ? 'Monthly' : 'Annual'}
                </Text>
                <Text style={styles.periodCaption}>
                  {available ? (period === 'month' ? 'Billed every month' : 'Billed once a year') : 'Not available'}
                </Text>
              </TouchableOpacity>
            );
          })}
        </View>
        {selectedOption ? (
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

      {!canPurchase && !busy && !error ? (
        <Text style={styles.unavailableCopy} testID="purchase-unavailable">
          Purchasing is not available right now. You can restore a purchase or manage your plan below.
        </Text>
      ) : null}

      <TouchableOpacity
        testID="purchase-plan"
        accessibilityRole="button"
        accessibilityState={{ disabled: purchaseDisabled, busy }}
        onPress={purchase}
        disabled={purchaseDisabled}
        style={[styles.purchaseButton, purchaseDisabled && styles.disabledButton]}
        activeOpacity={0.84}
      >
        {busy ? (
          <>
            <ActivityIndicator color={Colors.surface} />
            <Text style={styles.purchaseText}>Please wait…</Text>
          </>
        ) : (
          <Text style={styles.purchaseText}>
            {selectedOption ? `Continue with ${PLAN_DETAILS[selectedTier].name}` : 'Plan unavailable'}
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
  tierChoice: { flex: 1, minHeight: 145, backgroundColor: Colors.surface, borderColor: Colors.border, borderWidth: 1.5, borderRadius: 15, padding: 13 },
  tierChoiceSelected: { borderColor: Colors.primary, backgroundColor: Colors.tertiary, borderWidth: 2 },
  goldChoice: { backgroundColor: '#FFF9EA', borderColor: '#E8D8B2' },
  tierChoiceTop: { flexDirection: 'row', alignItems: 'center', justifyContent: 'space-between' },
  tierName: { color: Colors.textPrimary, fontSize: 19, fontWeight: '900' },
  currentTag: { color: Colors.primary, fontSize: 9, fontWeight: '900', letterSpacing: 0.6 },
  tierLimit: { color: Colors.textPrimary, fontSize: 14, fontWeight: '800', marginTop: 11 },
  tierHolder: { color: Colors.textSecondary, fontSize: 11, lineHeight: 15, marginTop: 2 },
  tierDescription: { color: Colors.textSecondary, fontSize: 12, lineHeight: 17, marginTop: 9 },
  featurePanel: { backgroundColor: Colors.surface, borderRadius: 14, borderWidth: 1, borderColor: Colors.border, padding: 16, marginBottom: 20 },
  featureRow: { flexDirection: 'row', alignItems: 'center', minHeight: 31 },
  featureMark: { width: 8, height: 8, borderRadius: 4, backgroundColor: Colors.primary, marginRight: 11 },
  featureText: { color: Colors.textPrimary, fontSize: 14, lineHeight: 20, flex: 1 },
  billingPanel: { backgroundColor: Colors.surface, borderRadius: 14, borderWidth: 1, borderColor: Colors.border, padding: 16 },
  periodChoices: { flexDirection: 'row', gap: 9 },
  periodChoice: { flex: 1, borderRadius: 11, borderWidth: 1.5, borderColor: Colors.border, padding: 12, minHeight: 66, justifyContent: 'center' },
  periodChoiceSelected: { borderColor: Colors.primary, backgroundColor: Colors.tertiary },
  unavailableChoice: { opacity: 0.55 },
  periodTitle: { color: Colors.textPrimary, fontSize: 15, fontWeight: '800' },
  periodTitleSelected: { color: Colors.primary },
  periodCaption: { color: Colors.textSecondary, fontSize: 11, lineHeight: 15, marginTop: 3 },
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
  disabledButton: { backgroundColor: Colors.textTertiary },
  purchaseText: { color: Colors.surface, fontSize: 16, fontWeight: '900' },
  secondaryActions: { flexDirection: 'row', gap: 10, marginTop: 11 },
  secondaryButton: { flex: 1, minHeight: 48, borderRadius: 12, borderWidth: 1.5, borderColor: Colors.primary, backgroundColor: Colors.surface, alignItems: 'center', justifyContent: 'center', paddingHorizontal: 8 },
  secondaryText: { color: Colors.primary, fontSize: 13, fontWeight: '800', textAlign: 'center' },
  disabledSecondary: { opacity: 0.55 },
  footer: { color: Colors.textTertiary, fontSize: 11, lineHeight: 17, textAlign: 'center', marginTop: 18 },
});
