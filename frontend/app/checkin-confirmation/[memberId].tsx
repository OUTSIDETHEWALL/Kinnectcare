import { useEffect, useState } from 'react';
import {
  ActivityIndicator,
  Linking,
  Platform,
  ScrollView,
  StyleSheet,
  Text,
  TouchableOpacity,
  View,
} from 'react-native';
import { useLocalSearchParams, useRouter } from 'expo-router';
import { SafeAreaView } from 'react-native-safe-area-context';
import { Icon } from '../../src/Icon';
import { Colors } from '../../src/theme';
import { useAuth } from '../../src/AuthContext';
import {
  type CheckIn,
  type Member,
  listCheckinsForMember,
} from '../../src/api';
import * as memberStore from '../../src/store/memberStore';
import MemberMap from '../../src/MemberMap';
import {
  formatDateTimeLocal,
  formatRelativeLocal,
  selectPresenceTimestamp,
} from '../../src/timeFormat';

function openDirectionsInMaps(lat: number, lon: number, label: string) {
  const q = `${lat},${lon}`;
  const url = Platform.select({
    ios: `https://maps.apple.com/?daddr=${q}&q=${encodeURIComponent(label)}`,
    android: `geo:${q}?q=${q}(${encodeURIComponent(label)})`,
    default: `https://www.google.com/maps/dir/?api=1&destination=${q}`,
  }) as string;
  Linking.openURL(url).catch(() => {
    Linking.openURL(`https://www.google.com/maps/dir/?api=1&destination=${q}`);
  });
}

export default function CaregiverCheckInConfirmationScreen() {
  const params = useLocalSearchParams<{ memberId?: string; checkinId?: string }>();
  const { user } = useAuth();
  return (
    <ScopedCaregiverCheckInConfirmation
      key={JSON.stringify([user?.id, user?.family_group_id, params.memberId, params.checkinId])}
      memberId={params.memberId}
      checkinId={params.checkinId}
      familyGroupId={user?.id ? user.family_group_id : null}
    />
  );
}

function ScopedCaregiverCheckInConfirmation({
  memberId,
  checkinId,
  familyGroupId,
}: {
  memberId?: string;
  checkinId?: string;
  familyGroupId?: string | null;
}) {
  const router = useRouter();
  const [loading, setLoading] = useState(true);
  const [unauthorized, setUnauthorized] = useState(false);
  const [member, setMember] = useState<Member | null>(null);
  const [checkin, setCheckin] = useState<CheckIn | null>(null);

  useEffect(() => {
    let active = true;
    if (!memberId || !familyGroupId) {
      setUnauthorized(true);
      setLoading(false);
      return;
    }

    const load = async () => {
      setLoading(true);
      setUnauthorized(false);
      try {
        // Revalidate live family membership & permissions via authenticated endpoints.
        const [fetchedMember, recentCheckins] = await Promise.all([
          memberStore.fetchOne(memberId),
          listCheckinsForMember(memberId).catch(() => [] as CheckIn[]),
        ]);
        if (!active) return;
        const memberFamilyId = (fetchedMember as any)?.family_group_id;
        if (!fetchedMember || (memberFamilyId && memberFamilyId !== familyGroupId)) {
          setUnauthorized(true);
          return;
        }
        setMember(fetchedMember);
        const matched =
          (checkinId ? recentCheckins.find((c) => c.id === checkinId) : null) ||
          recentCheckins[0] ||
          null;
        setCheckin(matched);
      } catch (_e) {
        if (!active) return;
        setUnauthorized(true);
      } finally {
        if (active) setLoading(false);
      }
    };

    void load();
    return () => {
      active = false;
    };
  }, [memberId, checkinId, familyGroupId]);

  const goToDashboard = () => {
    router.replace('/(tabs)/dashboard');
  };

  if (loading) {
    return (
      <SafeAreaView style={styles.safe} edges={['top', 'bottom']}>
        <View style={styles.centerBox}>
          <ActivityIndicator size="large" color={Colors.primary} />
          <Text style={styles.loadingText}>Loading check-in confirmation…</Text>
        </View>
      </SafeAreaView>
    );
  }

  if (unauthorized || !member) {
    return (
      <SafeAreaView style={styles.safe} edges={['top', 'bottom']}>
        <View style={styles.centerBox}>
          <View style={styles.neutralCircle}>
            <Icon name="shield-checkmark" size={44} color={Colors.primary} />
          </View>
          <Text testID="checkin-confirm-unavailable" style={styles.unavailableTitle}>
            Check-in details unavailable
          </Text>
          <Text style={styles.unavailableSub}>
            This member&apos;s check-in confirmation is not available in your current family group.
          </Text>
        </View>
        <View style={styles.bottom}>
          <TouchableOpacity
            testID="checkin-confirm-done"
            onPress={goToDashboard}
            activeOpacity={0.85}
            style={styles.doneBtn}
            accessibilityRole="button"
            accessibilityLabel="Return to Family Dashboard"
          >
            <Text style={styles.doneBtnText}>Done</Text>
          </TouchableOpacity>
        </View>
      </SafeAreaView>
    );
  }

  const checkinTimestamp = checkin?.created_at || (member as any).last_checkin || null;
  const formattedCheckinTime = checkinTimestamp ? formatDateTimeLocal(checkinTimestamp) : null;
  const relativeCheckinTime = checkinTimestamp ? formatRelativeLocal(checkinTimestamp) : null;

  // Authorized last known location — strictly gated on location_sharing_enabled
  // and valid coordinates; never imply an older GPS fix is where check-in happened.
  const locationAllowed = member.location_sharing_enabled !== false;
  const hasCoords =
    locationAllowed &&
    typeof member.latitude === 'number' &&
    typeof member.longitude === 'number' &&
    Number.isFinite(member.latitude) &&
    Number.isFinite(member.longitude);

  const locationTimestamp =
    member.coordinate_captured_at || selectPresenceTimestamp(member) || null;
  const locationFreshnessRelative = locationTimestamp ? formatRelativeLocal(locationTimestamp) : null;
  const locationFreshnessExact = locationTimestamp ? formatDateTimeLocal(locationTimestamp) : null;

  return (
    <SafeAreaView style={styles.safe} edges={['top', 'bottom']}>
      <ScrollView
        contentContainerStyle={styles.scrollContent}
        showsVerticalScrollIndicator={false}
      >
        {/* Success Hero */}
        <View style={styles.hero}>
          <View style={styles.checkCircle} testID="checkin-confirm-icon">
            <Icon name="checkmark" size={64} color={Colors.surface} />
          </View>
          <Text testID="checkin-confirm-heading" style={styles.heading}>
            {member.name} has checked in!
          </Text>
          <Text style={styles.subtitle}>
            {member.name} completed their daily wellness check-in.
          </Text>
        </View>

        {/* Check-in Date & Time Card */}
        <View style={styles.card} testID="checkin-confirm-time-card">
          <View style={styles.cardHeaderRow}>
            <Icon name="time-outline" size={20} color={Colors.primary} />
            <Text style={styles.cardLabel}>Check-in time</Text>
          </View>
          <Text testID="checkin-confirm-timestamp" style={styles.cardPrimaryValue}>
            {formattedCheckinTime || 'Recorded'}
          </Text>
          {relativeCheckinTime ? (
            <Text style={styles.cardSecondaryValue}>{relativeCheckinTime}</Text>
          ) : null}
        </View>

        {/* Authorized Last Known Location Card */}
        {hasCoords ? (
          <View style={styles.card} testID="checkin-confirm-location-card">
            <View style={styles.cardHeaderRow}>
              <Icon name="location-outline" size={20} color={Colors.primary} />
              <Text style={styles.cardLabel}>Last known location</Text>
            </View>

            {member.location_name ? (
              <Text style={styles.locationAddress}>{member.location_name}</Text>
            ) : null}

            <Text testID="checkin-confirm-location-freshness" style={styles.freshnessText}>
              {locationFreshnessRelative
                ? `Location updated ${locationFreshnessRelative}${locationFreshnessExact ? ` (${locationFreshnessExact})` : ''}`
                : 'Location timestamp unavailable'}
            </Text>

            <View style={styles.mapWrap}>
              <MemberMap
                latitude={member.latitude}
                longitude={member.longitude}
                memberName={member.name}
                locationName={member.location_name || undefined}
                height={210}
                memberId={member.id}
              />
            </View>

            <TouchableOpacity
              testID="checkin-confirm-directions"
              onPress={() =>
                openDirectionsInMaps(
                  member.latitude as number,
                  member.longitude as number,
                  member.location_name || `${member.name}'s last known location`,
                )
              }
              activeOpacity={0.85}
              style={styles.directionsBtn}
              accessibilityRole="button"
              accessibilityLabel={`Get directions to ${member.name}'s last known location`}
            >
              <Icon name="navigate-outline" size={18} color={Colors.primary} />
              <Text style={styles.directionsBtnText}>Get Directions</Text>
            </TouchableOpacity>
          </View>
        ) : null}
      </ScrollView>

      <View style={styles.bottom}>
        <TouchableOpacity
          testID="checkin-confirm-done"
          onPress={goToDashboard}
          activeOpacity={0.85}
          style={styles.doneBtn}
          accessibilityRole="button"
          accessibilityLabel="Done, return to Family Dashboard"
        >
          <Text style={styles.doneBtnText}>Done</Text>
        </TouchableOpacity>
      </View>
    </SafeAreaView>
  );
}

const styles = StyleSheet.create({
  safe: { flex: 1, backgroundColor: Colors.background },
  scrollContent: { paddingHorizontal: 20, paddingTop: 28, paddingBottom: 20 },
  centerBox: {
    flex: 1,
    alignItems: 'center',
    justifyContent: 'center',
    paddingHorizontal: 32,
  },
  loadingText: {
    marginTop: 14,
    fontSize: 16,
    fontWeight: '600',
    color: Colors.textSecondary,
  },
  neutralCircle: {
    width: 96,
    height: 96,
    borderRadius: 48,
    backgroundColor: Colors.tertiary,
    alignItems: 'center',
    justifyContent: 'center',
  },
  unavailableTitle: {
    marginTop: 20,
    fontSize: 22,
    fontWeight: '800',
    color: Colors.textPrimary,
    textAlign: 'center',
  },
  unavailableSub: {
    marginTop: 8,
    fontSize: 15,
    color: Colors.textSecondary,
    textAlign: 'center',
    lineHeight: 22,
  },
  hero: {
    alignItems: 'center',
    marginBottom: 24,
  },
  checkCircle: {
    width: 116,
    height: 116,
    borderRadius: 58,
    backgroundColor: Colors.primary,
    alignItems: 'center',
    justifyContent: 'center',
    boxShadow: '0px 10px 18px rgba(27,94,53,0.28)',
    elevation: 8,
  },
  heading: {
    marginTop: 20,
    fontSize: 28,
    fontWeight: '800',
    color: Colors.textPrimary,
    textAlign: 'center',
  },
  subtitle: {
    marginTop: 8,
    fontSize: 16,
    color: Colors.textSecondary,
    textAlign: 'center',
    lineHeight: 23,
  },
  card: {
    backgroundColor: Colors.surface,
    borderRadius: 16,
    padding: 16,
    marginBottom: 14,
    borderWidth: 1,
    borderColor: Colors.border,
  },
  cardHeaderRow: {
    flexDirection: 'row',
    alignItems: 'center',
    gap: 8,
    marginBottom: 8,
  },
  cardLabel: {
    fontSize: 13,
    fontWeight: '800',
    color: Colors.textTertiary,
    textTransform: 'uppercase',
    letterSpacing: 0.4,
  },
  cardPrimaryValue: {
    fontSize: 18,
    fontWeight: '800',
    color: Colors.textPrimary,
  },
  cardSecondaryValue: {
    marginTop: 4,
    fontSize: 14,
    fontWeight: '600',
    color: Colors.textSecondary,
  },
  locationAddress: {
    fontSize: 16,
    fontWeight: '700',
    color: Colors.textPrimary,
    marginBottom: 4,
  },
  freshnessText: {
    fontSize: 13.5,
    fontWeight: '600',
    color: Colors.textSecondary,
    marginBottom: 12,
  },
  mapWrap: {
    borderRadius: 12,
    overflow: 'hidden',
    borderWidth: 1,
    borderColor: Colors.border,
    marginBottom: 12,
  },
  directionsBtn: {
    flexDirection: 'row',
    alignItems: 'center',
    justifyContent: 'center',
    gap: 8,
    minHeight: 50,
    borderRadius: 12,
    backgroundColor: Colors.tertiary,
    borderWidth: 1,
    borderColor: Colors.primary,
  },
  directionsBtnText: {
    fontSize: 16,
    fontWeight: '800',
    color: Colors.primary,
  },
  bottom: {
    paddingHorizontal: 20,
    paddingTop: 10,
    paddingBottom: 20,
    backgroundColor: Colors.background,
  },
  doneBtn: {
    height: 60,
    borderRadius: 18,
    backgroundColor: Colors.primary,
    alignItems: 'center',
    justifyContent: 'center',
  },
  doneBtnText: {
    fontSize: 18,
    fontWeight: '800',
    color: Colors.surface,
  },
});
