/**
 * Tap destination for stale-location and recovery notifications. The tracked
 * member lands on the dashboard, where opening the app already resumes
 * tracking; family members open that person's profile.
 */
export function locationAlertRoute(data: any): string | null {
  if (data?.type !== 'location_stale' && data?.type !== 'location_resumed') return null;
  return data.audience === 'family' && typeof data.member_id === 'string' && data.member_id
    ? `/member/${data.member_id}` : '/(tabs)/dashboard';
}
