import { useState, useEffect } from 'react';
import {
  View, Text, StyleSheet, TextInput, TouchableOpacity, ScrollView,
  KeyboardAvoidingView, Platform, Alert, ActivityIndicator,
} from 'react-native';
import { useRouter, useLocalSearchParams } from 'expo-router';
import { Icon } from '../../src/Icon';
import { SafeAreaView } from 'react-native-safe-area-context';
import { Colors } from '../../src/theme';
import { api, TimeSlot, Reminder } from '../../src/api';
import { TimeSlotsEditor, isValidHHMM } from '../../src/TimeSlotsEditor';
import { useFamilyGroupRole } from '../../src/useFamilyGroupRole';
import {
  RefillReminderFields,
  createInitialRefillState,
  RefillFormState,
} from '../../src/RefillReminderFields';
import { parseIsoDateLocal } from '../../src/refillUtils';

export default function EditMedication() {
  const router = useRouter();
  const { reminderId } = useLocalSearchParams<{ reminderId: string }>();
  const familyRole = useFamilyGroupRole();
  const [name, setName] = useState('');
  const [dosage, setDosage] = useState('');
  const [slots, setSlots] = useState<TimeSlot[]>([]);
  const [category, setCategory] = useState<'medication' | 'routine'>('medication');
  const [refill, setRefill] = useState<RefillFormState>(() => createInitialRefillState());
  const [loading, setLoading] = useState(true);
  const [saving, setSaving] = useState(false);
  const [loadError, setLoadError] = useState(false);
  const [dataLoaded, setDataLoaded] = useState(false);

  useEffect(() => {
    (async () => {
      try {
        // We don't have GET /reminders/{id} so fetch all and find
        const r = await api.get('/reminders');
        const found: Reminder | undefined = (r.data as Reminder[]).find(x => x.id === reminderId);
        if (found) {
          setName(found.title);
          setDosage(found.dosage || '');
          setSlots(found.times.length > 0 ? found.times : [{ time: '08:00', label: null }]);
          setCategory(found.category);
          setRefill(createInitialRefillState(found));
          setDataLoaded(true);
        } else {
          // Reminder not found in list — treat as load error so the form
          // does not render blank and risk a silent data overwrite on save.
          setLoadError(true);
        }
      } catch (_e) {
        setLoadError(true);
      }
      setLoading(false);
    })();
  }, [reminderId]);

  const onSubmit = async () => {
    if (!familyRole.isOwner) return;
    if (!name.trim()) { Alert.alert('Missing', 'Enter a name.'); return; }
    if (slots.length === 0) { Alert.alert('Missing', 'Add at least one time.'); return; }
    for (const s of slots) {
      if (!isValidHHMM(s.time)) {
        Alert.alert('Invalid time', `"${s.time}" is not a valid HH:MM time.`);
        return;
      }
    }
    if (category === 'medication' && refill.refillEnabled && !parseIsoDateLocal(refill.nextRefillDate)) {
      Alert.alert('Invalid refill date', 'Please select a valid next refill date.');
      return;
    }
    setSaving(true);
    try {
      await api.put(`/reminders/${reminderId}`, {
        title: name.trim(),
        dosage: dosage.trim() || null,
        times: slots.map(s => ({ time: s.time, label: s.label || null })),
        ...(category === 'medication'
          ? {
              refill_enabled: refill.refillEnabled,
              ...(refill.refillEnabled
                ? {
                    next_refill_date: refill.nextRefillDate,
                    refill_reminder_days: refill.refillReminderDays,
                    notify_caregivers_on_refill: refill.notifyCaregiversOnRefill,
                  }
                : {
                    notify_caregivers_on_refill: false,
                  }),
            }
          : {}),
      });
      router.back();
    } catch (e: any) {
      Alert.alert('Failed', e?.response?.data?.detail || 'Try again.');
    } finally {
      setSaving(false);
    }
  };

  if (loading) {
    return (
      <SafeAreaView style={styles.safe}>
        <View style={{ flex: 1, justifyContent: 'center', alignItems: 'center' }}>
          <ActivityIndicator color={Colors.primary} size="large" />
        </View>
      </SafeAreaView>
    );
  }

  if (familyRole.loading) {
    return (
      <SafeAreaView style={styles.safe} edges={['top', 'bottom']}>
        <View style={{ flex: 1, justifyContent: 'center', alignItems: 'center' }} testID="edit-med-role-loading">
          <ActivityIndicator color={Colors.primary} />
        </View>
      </SafeAreaView>
    );
  }

  if (!familyRole.isOwner) {
    return (
      <SafeAreaView style={styles.safe} edges={['top', 'bottom']}>
        <View style={styles.header}>
          <TouchableOpacity testID="edit-med-close" onPress={() => router.back()} style={styles.iconBtn}>
            <Icon name="close" size={26} color={Colors.textPrimary} />
          </TouchableOpacity>
          <Text style={styles.title}>Edit</Text>
          <View style={{ width: 44 }} />
        </View>
        <View style={{ padding: 24 }} testID="edit-med-access-denied">
          <Text style={styles.subhelp}>Only family owners can edit medications and routines.</Text>
        </View>
      </SafeAreaView>
    );
  }

  if (loadError) {
    const retry = () => {
      setLoadError(false);
      setLoading(true);
      (async () => {
        try {
          const r = await api.get('/reminders');
          const found: Reminder | undefined = (r.data as Reminder[]).find(x => x.id === reminderId);
          if (found) {
            setName(found.title);
            setDosage(found.dosage || '');
            setSlots(found.times.length > 0 ? found.times : [{ time: '08:00', label: null }]);
            setCategory(found.category);
            setRefill(createInitialRefillState(found));
            setDataLoaded(true);
          } else {
            setLoadError(true);
          }
        } catch (_e) {
          setLoadError(true);
        }
        setLoading(false);
      })();
    };
    return (
      <SafeAreaView style={styles.safe} edges={['top', 'bottom']}>
        <View style={styles.header}>
          <TouchableOpacity testID="edit-med-close" onPress={() => router.back()} style={styles.iconBtn}>
            <Icon name="close" size={26} color={Colors.textPrimary} />
          </TouchableOpacity>
          <Text style={styles.title}>Edit</Text>
          <View style={{ width: 44 }} />
        </View>
        <View style={{ flex: 1, alignItems: 'center', justifyContent: 'center', paddingHorizontal: 32 }}>
          <Icon name="cloud-offline-outline" size={48} color={Colors.error} />
          <Text style={{ fontSize: 18, fontWeight: '700', color: Colors.textPrimary, marginTop: 16, textAlign: 'center' }}>
            Couldn&apos;t load medication details.
          </Text>
          <Text style={{ fontSize: 14, color: Colors.textSecondary, marginTop: 8, textAlign: 'center' }}>
            Please check your connection. Without the current details, saving would overwrite your data with blank values.
          </Text>
          <TouchableOpacity
            testID="edit-med-retry"
            onPress={retry}
            activeOpacity={0.85}
            style={{ marginTop: 24, paddingHorizontal: 32, paddingVertical: 14, backgroundColor: Colors.primary, borderRadius: 999 }}
          >
            <Text style={{ color: Colors.surface, fontWeight: '700', fontSize: 15 }}>Retry</Text>
          </TouchableOpacity>
        </View>
      </SafeAreaView>
    );
  }

  const isRoutine = category === 'routine';

  return (
    <SafeAreaView style={styles.safe} edges={['top', 'bottom']}>
      <KeyboardAvoidingView style={{ flex: 1 }} behavior={Platform.OS === 'ios' ? 'padding' : 'height'}>
        <View style={styles.header}>
          <TouchableOpacity testID="edit-med-close" onPress={() => router.back()} style={styles.iconBtn}>
            <Icon name="close" size={26} color={Colors.textPrimary} />
          </TouchableOpacity>
          <Text style={styles.title}>{isRoutine ? '🌿 Edit Routine' : '💊 Edit Medication'}</Text>
          <View style={{ width: 44 }} />
        </View>

        <ScrollView contentContainerStyle={{ padding: 24, paddingBottom: 48 }} keyboardShouldPersistTaps="handled">
          <Text style={styles.label}>{isRoutine ? 'Routine name' : 'Medication name'}</Text>
          <TextInput
            testID="edit-med-name"
            style={styles.input}
            value={name}
            onChangeText={setName}
            placeholderTextColor={Colors.textTertiary}
          />

          {!isRoutine && (
            <>
              <Text style={styles.label}>Dosage (optional)</Text>
              <TextInput
                testID="edit-med-dosage"
                style={styles.input}
                value={dosage}
                onChangeText={setDosage}
                placeholder="e.g. 500mg, 1 pill"
                placeholderTextColor={Colors.textTertiary}
              />
            </>
          )}

          <Text style={styles.label}>Reminder times</Text>
          <Text style={styles.subhelp}>Edit, add, or remove times — each can have an optional label.</Text>
          <TimeSlotsEditor slots={slots} onChange={setSlots} testIDPrefix="edit-med" />

          {!isRoutine && (
            <RefillReminderFields value={refill} onChange={setRefill} testIDPrefix="edit-med-refill" />
          )}

          <TouchableOpacity
            testID="edit-med-submit"
            onPress={onSubmit}
            activeOpacity={0.85}
            style={styles.cta}
            disabled={saving}
          >
            {saving ? <ActivityIndicator color={Colors.surface} /> : <Text style={styles.ctaText}>Save Changes</Text>}
          </TouchableOpacity>
        </ScrollView>
      </KeyboardAvoidingView>
    </SafeAreaView>
  );
}

const styles = StyleSheet.create({
  safe: { flex: 1, backgroundColor: Colors.background },
  header: { flexDirection: 'row', alignItems: 'center', justifyContent: 'space-between', paddingHorizontal: 16, paddingTop: 8, paddingBottom: 8 },
  iconBtn: { width: 52, height: 52, borderRadius: 26, alignItems: 'center', justifyContent: 'center', backgroundColor: Colors.surface, borderWidth: 1, borderColor: Colors.border },
  title: { fontSize: 18, fontWeight: '700', color: Colors.textPrimary },
  label: { fontSize: 13, fontWeight: '700', color: Colors.textSecondary, marginTop: 18, marginBottom: 8, textTransform: 'uppercase', letterSpacing: 0.6 },
  subhelp: { fontSize: 13, color: Colors.textTertiary, marginBottom: 12, marginTop: -4 },
  input: { backgroundColor: Colors.surface, borderRadius: 14, padding: 16, fontSize: 16, color: Colors.textPrimary, borderWidth: 1, borderColor: Colors.border },
  cta: { marginTop: 28, height: 58, backgroundColor: Colors.primary, borderRadius: 18, alignItems: 'center', justifyContent: 'center' },
  ctaText: { color: Colors.surface, fontSize: 17, fontWeight: '700' },
});
