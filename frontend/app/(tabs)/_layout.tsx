import { Tabs } from 'expo-router';
// Build #59 — Custom Kinnship-branded tab icons.  Rationale: the
// Build #58 Ionicons swap (`people` / `person` / `notifications`)
// was better than emoji but still generic — the user asked for a
// visual identity: three tab icons that read as "this is Kinnship,
// not just another Android app".  New icons live in
// `../../src/KinnshipTabIcon` and share a single Kinnship-shield
// outer frame so all three tabs feel like a matched set.
import KinnshipTabIcon from '../../src/KinnshipTabIcon';
import { useBillingBannerVisibility } from '../../src/BillingBannerVisibilityContext';
import { Colors } from '../../src/theme';
import { Platform } from 'react-native';
import { useSafeAreaInsets } from 'react-native-safe-area-context';

// Muted grey-green for inactive tabs — never plain grey, per spec.
// Sits comfortably between #9AA69A and the deeper Kinnship green so
// the inactive state is still clearly branded.
const KINNSHIP_INACTIVE = '#8FA697';

export function getTabBarMetrics({
  platformOS,
  bottomInset,
  bannerVisible,
}: {
  platformOS: string;
  bottomInset: number;
  bannerVisible: boolean;
}) {
  const safeBottom = Math.max(0, bottomInset);
  if (bannerVisible) {
    // BillingAccessBanner renders directly below RootNav and already absorbs
    // the bottom system safe-area inset. Omit insets.bottom here so the tab
    // bar sits directly above the banner with minimal intentional spacing
    // while keeping >=48dp touch targets and unchanged icon/label sizes.
    return platformOS === 'ios'
      ? { height: 64, paddingTop: 6, paddingBottom: 8 }
      : { height: 62, paddingTop: 6, paddingBottom: 6 };
  }
  const baseBottomPad = platformOS === 'ios' ? 28 : 10;
  const baseHeight = platformOS === 'ios' ? 88 : 68;
  return {
    height: baseHeight + safeBottom,
    paddingTop: 8,
    paddingBottom: baseBottomPad + safeBottom,
  };
}

export default function TabsLayout() {
  // On Android with edge-to-edge enabled, the system back/home bar overlays the
  // bottom of our app. Without inset-aware padding, our tab bar sits BEHIND
  // the system bar, making the Alerts tab unreachable. Read the safe-area
  // inset and add it to the tab bar's bottom padding + height whenever the
  // bottom BillingAccessBanner is not already absorbing that inset below us.
  const insets = useSafeAreaInsets();
  const { bannerVisible } = useBillingBannerVisibility();
  const { height, paddingTop, paddingBottom } = getTabBarMetrics({
    platformOS: Platform.OS,
    bottomInset: insets.bottom,
    bannerVisible,
  });

  return (
    <Tabs
      screenOptions={{
        headerShown: false,
        tabBarActiveTintColor: Colors.primary,        // Kinnship green #1B5E35
        tabBarInactiveTintColor: KINNSHIP_INACTIVE,   // Muted brand grey-green
        tabBarStyle: {
          backgroundColor: Colors.surface,
          borderTopColor: Colors.border,
          height,
          paddingTop,
          paddingBottom,
        },
        tabBarLabelStyle: { fontSize: 12, fontWeight: '600' },
      }}
    >
      <Tabs.Screen
        name="dashboard"
        options={{
          title: 'Family',
          tabBarIcon: ({ color, size, focused }) => (
            <KinnshipTabIcon name="family" color={color} size={size} focused={focused} />
          ),
        }}
      />
      <Tabs.Screen
        name="me"
        options={{
          title: 'Me',
          tabBarIcon: ({ color, size, focused }) => (
            <KinnshipTabIcon name="me" color={color} size={size} focused={focused} />
          ),
        }}
      />
      <Tabs.Screen
        name="alerts"
        options={{
          title: 'Alerts',
          tabBarIcon: ({ color, size, focused }) => (
            <KinnshipTabIcon name="alerts" color={color} size={size} focused={focused} />
          ),
        }}
      />
    </Tabs>
  );
}
