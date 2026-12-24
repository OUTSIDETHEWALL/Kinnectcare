import { locationAlertRoute } from '../locationAlertRoute';

it.each([
  ['location_stale', 'family', 'm2', '/member/m2'],
  ['location_resumed', 'family', 'm2', '/member/m2'],
  ['location_stale', 'self', 'm2', '/(tabs)/dashboard'],
  ['location_stale', 'family', undefined, '/(tabs)/dashboard'],
  ['sos', 'family', 'm2', null],
])('routes %s for %s', (type, audience, member_id, destination) => {
  expect(locationAlertRoute({ type, audience, member_id })).toBe(destination);
});
