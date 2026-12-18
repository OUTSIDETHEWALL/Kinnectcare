import React, { useMemo, useState } from 'react';
import { Alert, KeyboardAvoidingView, Platform, StyleSheet, Text, TouchableOpacity, View } from 'react-native';
import { SafeAreaView } from 'react-native-safe-area-context';
import { Stack, useLocalSearchParams, useRouter } from 'expo-router';
import { Icon } from '../../src/Icon';
import { Colors } from '../../src/theme';
import { AppointmentForm, AppointmentFormInitial, DEFAULT_ADVANCE_MINUTES } from '../../src/AppointmentForm';
import { AppointmentCreatePayload, createAppointment } from '../../src/api';

export default function AddAppointmentScreen() {
  const router = useRouter();
  const params = useLocalSearchParams<{
    memberId: string;
    followUpTitle?: string;
    followUpProvider?: string;
    followUpAddress?: string;
    followUpNotes?: string;
    followUpAdvance?: string;
    followUpNotify?: string;
    followUpEscalate?: string;
  }>();
  const [submitting, setSubmitting] = useState(false);

  const initial = useMemo<AppointmentFormInitial>(() => {
    let parsedAdvance: number[] | undefined;
    if (params.followUpAdvance) {
      try {
        const arr = JSON.parse(params.followUpAdvance);
        if (Array.isArray(arr)) parsedAdvance = arr.filter((n: any) => typeof n === 'number');
      } catch {
        parsedAdvance = DEFAULT_ADVANCE_MINUTES;
      }
    }
    return {
      title: params.followUpTitle || '',
      provider_name: params.followUpProvider || '',
      location_address: params.followUpAddress || '',
      notes: params.followUpNotes || '',
      advance_minutes: parsedAdvance ?? DEFAULT_ADVANCE_MINUTES,
      notify_caregivers: params.followUpNotify !== undefined ? params.followUpNotify === '1' : true,
      escalate_if_unacked: params.followUpEscalate !== undefined ? params.followUpEscalate === '1' : false,
    };
  }, [
    params.followUpTitle,
    params.followUpProvider,
    params.followUpAddress,
    params.followUpNotes,
    params.followUpAdvance,
    params.followUpNotify,
    params.followUpEscalate,
  ]);

  const handleSubmit = async (payload: AppointmentCreatePayload) => {
    if (!params.memberId) return;
    setSubmitting(true);
    try {
      await createAppointment(String(params.memberId), payload);
      router.back();
    } catch (e: any) {
      Alert.alert('Could not save appointment', e?.response?.data?.detail || e?.message || 'Please try again.');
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
            testID="add-appt-close"
            onPress={() => router.back()}
            style={styles.iconBtn}
            accessibilityRole="button"
            accessibilityLabel="Close"
          >
            <Icon name="close" size={26} color={Colors.textPrimary} />
          </TouchableOpacity>
          <Text style={styles.title}>
            {params.followUpTitle ? 'Schedule Follow-Up' : 'Add Appointment'}
          </Text>
          <View style={{ width: 48 }} />
        </View>

        <AppointmentForm
          initial={initial}
          submitLabel="Save Appointment"
          submitting={submitting}
          onSubmit={handleSubmit}
        />
      </KeyboardAvoidingView>
    </SafeAreaView>
  );
}

const styles = StyleSheet.create({
  safe: { flex: 1, backgroundColor: Colors.background },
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
