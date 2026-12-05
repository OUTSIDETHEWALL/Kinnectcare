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
  replacement_source?: TierReplacementSource | null;
  offering_id: string;
  products: TierProduct[];
  financial_state: string;
  paid_through: string | null;
  verification_valid_until?: string | null;
  current_period_end: string | null;
  cancel_at_period_end: boolean;
  interval?: 'month' | 'year' | null;
  application_grace_enabled: false;
  safety_restrictions_enabled: false;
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
