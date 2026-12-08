/** Server-owned rollout/identity/capacity; localized checkout prices come from SDK. */
export type TierProduct = {
  tier: 'silver' | 'gold';
  period: 'month' | 'year';
  store_identifier: string;
  package_id: string;
};

export type TierBillingStatus = {
  available: boolean;
  tier: string;
  member_count: number;
  member_limit: number | null;
  over_capacity: boolean;
  requires_review: boolean;
  is_sponsor: boolean;
  can_purchase: boolean;
  can_replace?: boolean;
  owns_subscription?: boolean;
  replacement_source?: TierReplacementSource | null;
  offering_id: string;
  products: TierProduct[];
  financial_state: string;
  paid_through: string | null;
  verification_valid_until?: string | null;
  current_period_end: string | null;
  cancel_at_period_end: boolean;
  interval?: 'month' | 'year' | null;
  application_grace_enabled: boolean;
  safety_restrictions_enabled: boolean;
  billing_access?: {
    stage: 'legacy' | 'paid' | 'grandfathered' | 'courtesy' | 'sos_only' | 'restricted' | 'verification_pending';
    full_access: boolean;
    new_sos: boolean;
    courtesy_until?: string;
    sos_until?: string;
    resubscribe_path?: string;
  };
};

export type TierReplacementSource = {
  store_identifier: string;
  tier: 'silver' | 'gold';
  period: 'month' | 'year';
  provider_status: string;
  has_pending_change?: boolean;
  current_period_end: string;
  family_id: string;
  sponsor_revision: number;
};

export type TierCheckoutChange = {
  oldStoreIdentifier: string;
  mode: 'time_proration' | 'without_proration' | 'deferred';
  familyId: string;
  sponsorRevision: number;
  currentPeriodEnd: string;
  providerStatus: string;
};

export type UnpaidPlanDisplay = {
  title: string;
  badge: string;
  emoji: string;
};

/** Presentation-only label for unpaid accounts derived strictly from backend status. */
export function unpaidPlanDisplay(tiers?: TierBillingStatus | null): UnpaidPlanDisplay {
  const stage = tiers?.billing_access?.stage;
  if (stage === 'courtesy') return { title: 'Courtesy access', badge: 'Courtesy', emoji: '🛡️' };
  if (stage === 'sos_only') return { title: 'Safety-only access', badge: 'Safety-only', emoji: '🛡️' };
  if (stage === 'restricted') return { title: 'No active subscription', badge: 'Restricted', emoji: '📋' };
  if (stage === 'verification_pending') return { title: 'Payment verification pending', badge: 'Pending', emoji: '⏳' };
  if (stage === 'grandfathered' || tiers?.tier === 'grandfathered') {
    return { title: 'Grandfathered Plan', badge: 'Grandfathered', emoji: '🛡️' };
  }
  if (tiers?.available && stage !== 'legacy' && tiers.tier !== 'legacy_free') {
    return { title: 'No active subscription', badge: 'No plan', emoji: '📋' };
  }
  return { title: 'Free Plan', badge: 'Free Tier', emoji: '🆓' };
}

export type CourtesyAccessDisplay = {
  isCourtesy: true;
  tierName: string;
  meTitle: string;
  meBadge: string;
  manageTitle: string;
  courtesyUntil: string | null;
};

/**
 * Presentation-only detector for expired subscriptions in their 7-day
 * application courtesy period. Backend sets `application_access_only: true`
 * alongside Build-83-compatible `plan: "family_plan"` so older builds retain
 * capacity while newer UI accurately distinguishes courtesy access from an
 * active paid subscription.
 */
export function courtesyAccessDisplay(status?: {
  application_access_only?: boolean | null;
  application_access_stage?: string | null;
  plan_label?: string | null;
  silver_gold?: TierBillingStatus | null;
} | null): CourtesyAccessDisplay | null {
  if (!status?.application_access_only) return null;
  const stage =
    status.application_access_stage
    || status.silver_gold?.billing_access?.stage
    || status.silver_gold?.financial_state;
  if (stage !== 'courtesy') return null;

  const rawTier = (status.silver_gold?.tier || '').replace(/^courtesy_/, '').toLowerCase();
  const tierName =
    rawTier === 'gold'
      ? 'Gold'
      : rawTier === 'silver'
        ? 'Silver'
        : (status.plan_label?.trim() || 'Family');
  const courtesyUntil = status.silver_gold?.billing_access?.courtesy_until || null;

  return {
    isCourtesy: true,
    tierName,
    meTitle: tierName,
    meBadge: 'Courtesy',
    manageTitle: `${tierName} — Courtesy Access`,
    courtesyUntil,
  };
}
