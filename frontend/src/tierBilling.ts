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
