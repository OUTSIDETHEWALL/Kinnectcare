import React, { useEffect, useLayoutEffect, useState } from 'react';
import { AppState, Text, TouchableOpacity, useWindowDimensions, View } from 'react-native';
import { usePathname, useRouter } from 'expo-router';
import { useSafeAreaInsets } from 'react-native-safe-area-context';
import { useAuth } from './AuthContext';
import { api } from './api';
import { useBillingBannerVisibility } from './BillingBannerVisibilityContext';
import { Colors } from './theme';
import type { TierBillingStatus } from './tierBilling';

type Access = NonNullable<TierBillingStatus['billing_access']>;

export function validAccess(value: unknown): value is Access {
  if (!value || typeof value !== 'object') return false;
  const data = value as Access;
  if (!['legacy', 'paid', 'grandfathered', 'courtesy', 'sos_only', 'restricted', 'verification_pending'].includes(data.stage)
      || typeof data.full_access !== 'boolean' || typeof data.new_sos !== 'boolean') return false;
  if (data.stage === 'courtesy' && !Number.isFinite(Date.parse(data.courtesy_until || ''))) return false;
  return !['courtesy', 'sos_only'].includes(data.stage) || Number.isFinite(Date.parse(data.sos_until || ''));
}

export function accessMessage(access: Access): string | null {
  if (access.stage === 'courtesy') {
    return `Full courtesy access ends ${new Date(access.courtesy_until!).toLocaleString()}. Safety-only protection follows.`;
  }
  if (access.stage === 'sos_only') {
    return `SOS-only protection until ${new Date(access.sos_until!).toLocaleString()}. Routine GPS sharing, medication/routine alerts and check-ins are paused. Use another care arrangement or restore your plan.`;
  }
  if (access.stage === 'restricted') {
    return 'Your plan is restricted. New SOS and routine paid services are unavailable. Existing active SOS and saved records are protected. Review or restore your plan.';
  }
  if (access.stage === 'verification_pending') {
    return access.full_access
      ? 'Payment verification is pending. Your previously verified coverage dates are preserved. Review or restore your plan.'
      : 'Payment verification is pending. Do not rely on routine care automation until coverage is confirmed. Existing active SOS and saved records remain protected. Review or restore your plan.';
  }
  return null;
}

/** Never blocks session restore, consent, onboarding, tracking or navigation. */
export default function BillingAccessBanner() {
  const { user } = useAuth();
  const pathname = usePathname();
  const router = useRouter();
  const insets = useSafeAreaInsets();
  const { width, fontScale } = useWindowDimensions();
  const { setBannerVisible } = useBillingBannerVisibility();
  const [access, setAccess] = useState<{ account: string; value: Access } | null>(null);
  const visibleRoute = /^\/(dashboard|medications|alerts|family|settings|members)(\/|$)/.test(pathname);
  useEffect(() => {
    if (!user?.id || !visibleRoute) return;
    let cancelled = false;
    let timer: ReturnType<typeof setTimeout>;
    let running = false;
    const account = user.id;
    const refresh = async () => {
      if (running || cancelled || AppState.currentState !== 'active') return;
      running = true;
      try {
        const result = await api.get('/billing/tiers/access');
        if (!cancelled && result.data?.account_id === account && validAccess(result.data)) {
          setAccess({ account, value: result.data });
        }
      } catch {
        // Do not invent coverage or gate safety navigation on an optional read.
      } finally {
        running = false;
        if (!cancelled) {
          clearTimeout(timer);
          timer = setTimeout(() => { void refresh(); }, 60_000);
        }
      }
    };
    void refresh();
    const listener = AppState.addEventListener('change', state => {
      if (state === 'active') void refresh();
    });
    return () => { cancelled = true; clearTimeout(timer); listener.remove(); };
  }, [user?.id, visibleRoute, pathname]);
  const message = visibleRoute && user?.id && access?.account === user.id
    ? accessMessage(access.value)
    : null;
  const isVisible = Boolean(message);
  useLayoutEffect(() => {
    setBannerVisible(isVisible);
  }, [isVisible, setBannerVisible]);
  useLayoutEffect(() => () => {
    setBannerVisible(false);
  }, [setBannerVisible]);
  if (!message) return null;
  const stacked = width < 340 || fontScale >= 1.35;
  return (
    <View
      accessibilityLiveRegion="polite"
      testID="billing-access-banner"
      style={{
        backgroundColor: Colors.tertiary,
        borderTopWidth: 1,
        borderTopColor: Colors.border,
        paddingHorizontal: 14,
        paddingTop: 10,
        paddingBottom: Math.max(10, insets.bottom),
        flexDirection: stacked ? 'column' : 'row',
        alignItems: stacked ? 'stretch' : 'center',
        justifyContent: 'space-between',
        gap: stacked ? 8 : 12,
      }}
    >
      <Text
        numberOfLines={stacked ? 4 : 3}
        accessibilityLabel={message}
        style={{
          flex: stacked ? undefined : 1,
          flexShrink: 1,
          color: Colors.textPrimary,
          fontSize: 13.5,
          lineHeight: 19,
        }}
      >
        {message}
      </Text>
      <TouchableOpacity
        testID="billing-access-review-plan"
        accessibilityRole="button"
        accessibilityLabel="Review plan"
        activeOpacity={0.84}
        onPress={() => router.push('/upgrade')}
        style={{
          width: stacked ? '100%' : 118,
          minWidth: 112,
          minHeight: 50,
          paddingVertical: 12,
          paddingHorizontal: 14,
          borderRadius: 10,
          backgroundColor: Colors.primary,
          alignItems: 'center',
          justifyContent: 'center',
          flexShrink: 0,
        }}
      >
        <Text
          numberOfLines={1}
          style={{
            color: Colors.surface,
            fontSize: 16,
            fontWeight: '700',
            textAlign: 'center',
          }}
        >
          Review
        </Text>
      </TouchableOpacity>
    </View>
  );
}
