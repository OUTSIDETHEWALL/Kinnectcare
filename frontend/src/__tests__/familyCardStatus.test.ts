import { Member } from '../api';
import { getFamilyCardStatus } from '../familyCardStatus';
import { NeedsAttentionIssue } from '../needsAttention';

const NOW = new Date('2026-09-18T12:00:00.000Z').getTime();
const ago = (minutes: number) => new Date(NOW - minutes * 60_000).toISOString();

function member(overrides: Partial<Member> = {}): Member {
  return {
    id: 'member-1',
    user_id: 'user-1',
    name: 'Member One',
    age: 72,
    phone: '',
    gender: '',
    role: 'senior',
    status: 'healthy',
    last_seen: ago(1),
    coordinate_captured_at: ago(1),
    device_presence_at: ago(1),
    is_moving: false,
    battery_level: 0.82,
    battery_updated_at: ago(1),
    is_charging: false,
    location_name: 'Home',
    ...overrides,
  };
}

function issue(kind: 'battery' | 'device', title: string): NeedsAttentionIssue {
  return {
    id: `${kind}:member-1`,
    memberId: 'member-1',
    memberName: 'Member One',
    kind,
    severity: title.includes('Critical') ? 'critical' : 'medium',
    title,
    detail: '',
    action: '',
  };
}

describe('Family card caregiver presentation', () => {
  it('never paints stored healthy status green over a three-hour communication gap', () => {
    expect(getFamilyCardStatus(member({
      status: 'healthy', device_presence_at: ago(180), last_seen: ago(180),
      coordinate_captured_at: ago(180), battery_updated_at: ago(180),
    }), [], NOW)).toMatchObject({ device: { kind: 'delayed' }, indicator: 'warning' });
  });
  it('shows only subtle amber for twelve-hour-old GPS when communication is current', () => {
    expect(getFamilyCardStatus(member({
      coordinate_captured_at: ago(720), is_moving: true,
    }), [], NOW)).toMatchObject({
      indicator: 'warning', gpsWarning: 'Location may be outdated.',
      device: { kind: 'healthy' }, hasActiveProblem: false,
    });
  });
  it('retains privacy neutrality and never paints missing GPS evidence green', () => {
    expect(getFamilyCardStatus(member({ location_sharing_enabled: false }), [], NOW).indicator).toBe('private');
    expect(getFamilyCardStatus(member({ coordinate_captured_at: null }), [], NOW).indicator).toBe('unknown');
  });
  it('preserves critical conditions and recovers green only when evidence recovers', () => {
    expect(getFamilyCardStatus(member({ status: 'critical' }), [], NOW).indicator).toBe('danger');
    expect(getFamilyCardStatus(member(), [issue('battery', 'Battery Low')], NOW).indicator).toBe('warning');
    expect(getFamilyCardStatus(member(), [], NOW).indicator).toBe('healthy');
  });
  it('shows a healthy device with current battery and location', () => {
    expect(getFamilyCardStatus(member(), [], NOW)).toMatchObject({
      device: { label: 'Device communicating' },
      contactLabel: 'Last contact 1 min ago',
      locationLabel: 'Location',
      locationAgeLabel: 'Last location captured 1 min ago',
      battery: { statusText: 'Battery 82%' },
      hasActiveProblem: false,
    });
  });

  it('shows charging in plain English with the current percentage', () => {
    expect(getFamilyCardStatus(member({ battery_level: 0.43, is_charging: true }), [], NOW).battery)
      .toMatchObject({ statusText: 'Charging · 43%' });
  });

  it('uses the active Needs Attention incident for low and critical wording', () => {
    expect(getFamilyCardStatus(
      member({ battery_level: 0.19 }),
      [issue('battery', 'Battery Low')],
      NOW,
    ).battery).toMatchObject({ statusText: 'Battery Low · 19%' });

    expect(getFamilyCardStatus(
      member({ battery_level: 0.14 }),
      [issue('battery', 'Battery Critical')],
      NOW,
    ).battery).toMatchObject({ statusText: 'Battery Critical · 14%' });
  });

  it('keeps an active critical incident visible while the phone is charging', () => {
    expect(getFamilyCardStatus(
      member({ battery_level: 0.14, is_charging: true }),
      [issue('battery', 'Battery Critical')],
      NOW,
    ).battery).toMatchObject({
      statusText: 'Battery Critical · 14% · Charging',
      tone: 'low',
    });
  });

  it('labels delayed information as last known instead of current', () => {
    expect(getFamilyCardStatus(member({
      is_moving: true,
      device_presence_at: ago(11),
      battery_level: 0.72,
    }), [], NOW)).toMatchObject({
      device: { label: 'Update Delayed' },
      contactLabel: 'Last contact 11 min ago',
      locationLabel: 'Location',
      locationAgeLabel: 'Last location captured 1 min ago',
      battery: { statusText: 'Last known battery: 72%' },
    });
  });

  it('does not make an old GPS location current because another device signal is recent', () => {
    expect(getFamilyCardStatus(member({
      device_presence_at: ago(1),
      last_seen: ago(241),
      coordinate_captured_at: ago(241),
    }), [], NOW)).toMatchObject({
      device: { label: 'Device communicating' },
      contactLabel: 'Last contact 1 min ago',
      locationLabel: 'Last known location',
      locationAgeLabel: 'Last location captured 4 hrs ago',
    });
  });

  it('does not invent a low-battery incident from a percentage alone', () => {
    expect(getFamilyCardStatus(member({ battery_level: 0.19 }), [], NOW)).toMatchObject({
      battery: { statusText: 'Battery 19%', tone: 'ok' },
      hasActiveProblem: false,
    });
  });

  it('renders an old low reading neutrally when there is no active incident', () => {
    expect(getFamilyCardStatus(member({
      is_moving: true,
      device_presence_at: ago(25),
      battery_level: 0.19,
      battery_updated_at: ago(25),
    }), [issue('device', 'Device Not Responding')], NOW).battery).toMatchObject({
      statusText: 'Last known battery: 19%',
      tone: 'ok',
    });
  });

  it('labels an old battery sample last known even when device contact is healthy', () => {
    expect(getFamilyCardStatus(member({
      device_presence_at: ago(1),
      battery_level: 0.43,
      battery_updated_at: ago(241),
      is_charging: true,
    }), [], NOW).battery).toMatchObject({
      statusText: 'Last known battery: 43% · was charging',
      tone: 'ok',
    });
  });

  it('uses one clock and safely labels a future battery timestamp', () => {
    const future = new Date(NOW + 60_000).toISOString();
    expect(getFamilyCardStatus(member({
      battery_updated_at: future,
    }), [], NOW).battery).toMatchObject({
      statusText: 'Last known battery: 82%',
      ageLabel: 'Last update unknown',
    });
  });

  it('does not present future device or GPS timestamps as current', () => {
    const future = new Date(NOW + 60_000).toISOString();
    expect(getFamilyCardStatus(member({
      device_presence_at: future,
      last_seen: future,
      coordinate_captured_at: future,
    }), [], NOW)).toMatchObject({
      device: { label: 'Device Status Unknown' },
      contactLabel: null,
      locationLabel: 'Last known location',
      locationAgeLabel: 'Capture time unavailable',
    });
  });

  it('keeps an unresolved critical incident prominent while marking its percentage last known', () => {
    expect(getFamilyCardStatus(
      member({ is_moving: true, device_presence_at: ago(25), battery_level: 0.14 }),
      [
        issue('device', 'Device Not Responding'),
        issue('battery', 'Battery Critical'),
      ],
      NOW,
    ).battery).toMatchObject({
      statusText: 'Battery Critical · last known 14%',
      tone: 'low',
    });
  });

  it('matches a prolonged outage issue and clears when communication resumes', () => {
    const outage = issue('device', 'Device Not Responding');
    const stopped = getFamilyCardStatus(member({ is_moving: true, device_presence_at: ago(25) }), [outage], NOW);
    expect(stopped.device.label).toBe('Device Not Responding');
    expect(stopped.hasActiveProblem).toBe(true);

    const resumed = getFamilyCardStatus(member({ is_moving: true, device_presence_at: ago(1) }), [], NOW);
    expect(resumed.device.label).toBe('Device communicating');
    expect(resumed.hasActiveProblem).toBe(false);
  });

  it('keeps eight members independently readable with only current problems flagged', () => {
    const cards = Array.from({ length: 8 }, (_, index) => getFamilyCardStatus(
      member({ id: `member-${index}`, name: `Member ${index}`, battery_level: 0.8 - index * 0.05 }),
      index === 7 ? [issue('battery', 'Battery Low')] : [],
      NOW,
    ));
    expect(cards).toHaveLength(8);
    expect(cards.filter(card => card.hasActiveProblem)).toHaveLength(1);
    expect(cards.every(card => card.device.label === 'Device communicating')).toBe(true);
  });

  it('highlights every current issue kind represented by Needs Attention', () => {
    const medication = {
      ...issue('device', 'Missed Medication'),
      kind: 'medication' as const,
    };
    expect(getFamilyCardStatus(member(), [medication], NOW).hasActiveProblem).toBe(true);
  });

  it('shows Phone Location Services turned off immediately with amber warning while keeping device, battery, and last known location independent', () => {
    expect(getFamilyCardStatus(member({
      location_services_enabled: false,
      coordinate_captured_at: ago(5),
      device_presence_at: ago(1),
      battery_level: 0.82,
      battery_updated_at: ago(1),
    }), [], NOW)).toMatchObject({
      indicator: 'warning',
      gpsWarning: 'Phone Location Services turned off',
      device: { kind: 'healthy', label: 'Device communicating' },
      battery: { statusText: 'Battery 82%' },
      locationLabel: 'Last known location',
      locationAgeLabel: 'Last location captured 5 min ago',
      hasActiveProblem: false,
    });
  });

  it('replaces the generic stale warning when Location Services are confirmed disabled', () => {
    expect(getFamilyCardStatus(member({
      location_services_enabled: false,
      coordinate_captured_at: ago(180),
    }), [], NOW)).toMatchObject({
      indicator: 'warning',
      gpsWarning: 'Phone Location Services turned off',
      locationLabel: 'Last known location',
      locationAgeLabel: 'Last location captured 3 hrs ago',
    });
  });

  it('retains generic stale-location behavior when Location Services status is enabled or unknown', () => {
    for (const state of [true, null, undefined] as const) {
      expect(getFamilyCardStatus(member({
        location_services_enabled: state,
        coordinate_captured_at: ago(180),
      }), [], NOW)).toMatchObject({
        indicator: 'warning',
        gpsWarning: 'Location may be outdated.',
      });
      expect(getFamilyCardStatus(member({
        location_services_enabled: state,
        coordinate_captured_at: ago(5),
      }), [], NOW)).toMatchObject({
        indicator: 'healthy',
        gpsWarning: null,
      });
    }
  });

  it('preserves Location Sharing Off privacy state and critical danger precedence', () => {
    expect(getFamilyCardStatus(member({
      location_sharing_enabled: false,
      location_services_enabled: false,
    }), [], NOW)).toMatchObject({
      indicator: 'private',
      gpsWarning: null,
    });

    expect(getFamilyCardStatus(member({
      status: 'critical',
      location_services_enabled: false,
    }), [], NOW)).toMatchObject({
      indicator: 'danger',
      gpsWarning: 'Phone Location Services turned off',
    });
  });
});