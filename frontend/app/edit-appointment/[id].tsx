import React, { useEffect, useState } from 'react';
import {
  ActivityIndicator,
  Alert,
  KeyboardAvoidingView,
  Platform,
  StyleSheet,
  Text,
  TouchableOpacity,
  View,
} from 'react-native';
import { SafeAreaView } from 'react-native-safe-area-context';
import { Stack, useLocalSearchParams, useRouter } from 'expo-router';
import { Icon } from '../../src/Icon';
import { Colors } from '../../src/theme';
import { AppointmentForm } from '../../src/AppointmentForm';
import { Appointment, AppointmentCreatePayload, getAppointment, updateAppointment } from '../../src/api';

export default function EditAppointmentScreen() {
  const router = useRouter();
  const { id } = useLocalSearchParams<{ id: string }>();
  const [appt, setAppt] = useState<Appointment | null>(null);
  const [loading, setLoading] = useState(true);
  const [submitting, setSubmitting] = useState(false);

  useEffect(() => {
    if (!id) return;
    let alive = true;
    void getAppointment(String(id))
      .then(data => {
        if (alive) setAppt(data);
      })
      .catch((e: any) => {
        if (alive) {
          Alert.alert('Could not load appointment', e?.response?.data?.detail || 'Please try again.');
          router.back();
        }
      })
      .finally(() => {
        if (alive) setLoading(false);
      });
    return () => {
      alive = false;
    };
  }, [id, router]);

  const handleSubmit = async (payload: AppointmentCreatePayload) => {
    if (!id) return;
    setSubmitting(true);
    try {
      await updateAppointment(String(id), payload);
      router.back();
    } catch (e: any) {
      Alert.alert('Could not update appointment', e?.response?.data?.detail || e?.message || 'Please try again.');
    } finally {
      setSubmitting(false);
    }
  };

  return (
    <SafeAreaView style={styles.safe} edges={['top', 'bottom']}>
      <Stack.Screen options={{ headerShown: false }} />
      <KeyboardAvoidingView style={{ flex: 1 }} behavior={Platform.OS === 'ios' ? 'padding' : 'height'}>
        <View style={styles.header}>
          <TouchableOpacity
            testID="edit-appt-close"
            onPress={() => router.back()}
            style={styles.iconBtn}
            accessibilityRole="button"
            accessibilityLabel="Close"
          >
            <Icon name="close" size={26} color={Colors.textPrimary} />
          </TouchableOpacity>
          <Text style={styles.title}>Edit Appointment</Text>
          <View style={{ width: 48 }} />
        </View>

        {loading || !appt ? (
          <View style={styles.center}>
            <ActivityIndicator size="large" color={Colors.primary} />
          </View>
        ) : (
          <AppointmentForm
            initial={{
              title: appt.title,
              local_date: appt.local_date,
              local_time: appt.local_time,
              timezone: appt.timezone,
              provider_name: appt.provider_name || '',
              location_address: appt.location_address || '',
              notes: appt.notes || '',
              advance_minutes: appt.advance_minutes,
              notify_caregivers: appt.notify_caregivers,
              escalate_if_unacked: appt.escalate_if_unacked,
              escalation_delay_minutes: appt.escalation_delay_minutes,
            }}
            submitLabel="Save Changes"
            submitting={submitting}
            onSubmit={handleSubmit}
          />
        )}
      </KeyboardAvoidingView>
    </SafeAreaView>
  );
}

const styles = StyleSheet.create({
  safe: { flex: 1, backgroundColor: Colors.background },
  center: { flex: 1, alignItems: 'center', justifyContent: 'center' },
  header: {
    flexDirection: 'row',
    alignItems: 'center',
    justifyContent: 'space-between',
    paddingHorizontal: 12,
    paddingVertical: 8,
  },
  iconBtn: { width: 48, height: 48, alignItems: 'center', justifyContent: 'center' },
  title: { fontSize: 19, fontWeight: '800', color: Colors.textPrimary },
});
