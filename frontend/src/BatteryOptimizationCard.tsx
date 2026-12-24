import React, { useEffect, useState } from 'react';
import { AppState, Linking, Platform, StyleSheet, Text, TouchableOpacity, View } from 'react-native';
import { BATTERY_STEPS } from './batteryGuidance';
import { checkBatteryOptimization } from './locationEngine';
import { Colors } from './theme';

/** Shown only while Android reports that Kinnship is battery-optimized. */
export function BatteryOptimizationCard() {
  const [exempt, setExempt] = useState<boolean | null>(null);
  useEffect(() => {
    if (Platform.OS !== 'android') return;
    let mounted = true;
    // Re-check on return from Settings so the card clears itself.
    const check = () => {
      void Promise.resolve(checkBatteryOptimization?.()).then(
        value => { if (mounted) setExempt(value ?? null); }, () => {},
      );
    };
    check();
    const subscription = AppState.addEventListener('change', next => { if (next === 'active') check(); });
    return () => { mounted = false; subscription?.remove(); };
  }, []);
  if (exempt !== false) return null;
  return (
    <View style={styles.card} testID="battery-optimization-card">
      <Text style={styles.title}>Location sharing may stop</Text>
      <Text style={styles.body}>{BATTERY_STEPS}</Text>
      <TouchableOpacity accessibilityRole="button" testID="battery-optimization-open"
        style={styles.button} onPress={() => { void Linking.openSettings(); }}>
        <Text style={styles.buttonText}>Open Settings</Text>
      </TouchableOpacity>
    </View>
  );
}

const styles = StyleSheet.create({
  card: { backgroundColor: Colors.surface, borderRadius: 16, borderWidth: 1, borderColor: Colors.error, padding: 16, marginBottom: 16 },
  title: { fontSize: 16, fontWeight: '700', color: Colors.error, marginBottom: 8 },
  body: { fontSize: 15, lineHeight: 21, color: Colors.textSecondary },
  button: { marginTop: 12, minHeight: 44, borderRadius: 10, backgroundColor: Colors.primary, alignItems: 'center', justifyContent: 'center' },
  buttonText: { color: Colors.surface, fontSize: 15, fontWeight: '700' },
});
