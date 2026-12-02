import React from 'react';
import { act, create } from 'react-test-renderer';

const mockPost = jest.fn();
const mockAccept = jest.fn();
const mockReplace = jest.fn();
let mockURL: string | null = null;
let mockUser: any = null;
const state = 'a'.repeat(64);
jest.mock('react-native', () => ({
  ActivityIndicator: 'ActivityIndicator', ScrollView: 'ScrollView', Text: 'Text',
  TextInput: 'TextInput', TouchableOpacity: 'TouchableOpacity', View: 'View',
}));
jest.mock('react-native-safe-area-context', () => ({ SafeAreaView: 'SafeAreaView' }));
jest.mock('expo-router', () => ({ useRouter: () => ({ replace: mockReplace }) }));
jest.mock('expo-linking', () => ({ useURL: () => mockURL }));
jest.mock('../EmailSignInScreen', () => ({ styles: {} }));
jest.mock('../AuthContext', () => ({ useAuth: () => ({ loading: false, user: mockUser, acceptEmailSession: mockAccept }) }));
jest.mock('../pendingInvite', () => ({
  getPendingInvite: jest.fn().mockResolvedValue(null),
  setPendingInvite: jest.fn().mockResolvedValue(undefined),
  clearPendingInvite: jest.fn().mockResolvedValue(undefined),
  markInviteConsumed: jest.fn().mockResolvedValue(undefined),
}));
jest.mock('expo-secure-store', () => ({
  getItemAsync: async () => JSON.stringify({ ['a'.repeat(64)]: { verifier: 'b'.repeat(64), at: Date.now() } }),
}));
jest.mock('../api', () => ({ api: { post: (...args: any[]) => mockPost(...args) } }));
import Callback from '../../app/auth/email-link';
import { captureEmailLink, clearReceivedEmailLink, getReceivedEmailLink } from '../emailLinks';

(globalThis as any).IS_REACT_ACT_ENVIRONMENT = true;
const link = (token: string) => `kinnship://auth/email-link#token=${token}&state=${state}`;

describe('real email callback screen cold and warm delivery', () => {
  let tree: ReturnType<typeof create> | null;
  beforeEach(() => {
    jest.clearAllMocks();
    mockURL = null; mockUser = null; tree = null;
    const previous = getReceivedEmailLink();
    if (previous) clearReceivedEmailLink(previous.token);
    mockAccept.mockResolvedValue(undefined);
    mockPost.mockResolvedValue({ data: { access_token: 'session', user: { id: 'self' } } });
  });
  afterEach(async () => { if (tree) await act(async () => tree!.unmount()); });

  it('redeems a cold-start URL without code entry', async () => {
    mockURL = link('1'.repeat(64));
    await act(async () => { tree = create(<Callback />); });
    expect(mockPost).toHaveBeenCalledTimes(1);
    expect(mockAccept).toHaveBeenCalledWith({ access_token: 'session', user: { id: 'self' } });
    expect(mockReplace).toHaveBeenCalledWith('/(tabs)/dashboard');
  });
  it('receives a warm link even when the native initial URL is unrelated', async () => {
    mockURL = 'kinnship://invite/INV-OLD';
    await act(async () => { tree = create(<Callback />); });
    expect(mockPost).not.toHaveBeenCalled();
    await act(async () => { captureEmailLink(link('2'.repeat(64))); });
    expect(mockPost.mock.calls[0][1].token).toBe('2'.repeat(64));
    expect(mockAccept).toHaveBeenCalledTimes(1);
  });
  it('receives a warm link captured before the callback mounted', async () => {
    mockURL = 'kinnship://invite/INV-OLD';
    captureEmailLink(link('3'.repeat(64)));
    await act(async () => { tree = create(<Callback />); });
    expect(mockPost.mock.calls[0][1].token).toBe('3'.repeat(64));
    expect(mockReplace).toHaveBeenCalledWith('/(tabs)/dashboard');
  });
  it('does not replace an existing signed-in identity', async () => {
    mockUser = { id: 'already-signed-in' };
    mockURL = link('4'.repeat(64));
    await act(async () => { tree = create(<Callback />); });
    expect(mockPost).not.toHaveBeenCalled();
    expect(mockAccept).not.toHaveBeenCalled();
    expect(mockReplace).toHaveBeenCalledWith('/(tabs)/dashboard');
  });
  it('keeps missing-account creation explicit after email proof', async () => {
    mockPost.mockResolvedValueOnce({ data: { needs_profile: true } });
    mockURL = link('5'.repeat(64));
    await act(async () => { tree = create(<Callback />); });
    expect(JSON.stringify(tree!.toJSON())).toContain('Create my family');
    expect(mockAccept).not.toHaveBeenCalled();
  });
  const discovered = (multiple = false, needsProfile = false) => ({
    needs_invitation_confirmation: true, needs_profile: needsProfile,
    previous_family_id: needsProfile ? null : 'previous',
    previous_family_name: 'Previous Family', can_defer: !needsProfile,
    invitations: [
      { token: 'INV-ONE', family_group_id: 'target', family_name: "Charles's Family", inviter_name: 'Charles' },
      ...(multiple ? [{ token: 'INV-TWO', family_group_id: 'other', family_name: 'Other Family', inviter_name: 'Other' }] : []),
    ],
  });
  it('finds an existing account invitation without an original invitation URL and requires confirmation', async () => {
    mockPost.mockResolvedValueOnce({ data: discovered() });
    mockURL = link('7'.repeat(64));
    await act(async () => { tree = create(<Callback />); });
    expect(mockAccept).not.toHaveBeenCalled();
    expect(JSON.stringify(tree!.toJSON())).toContain('You will leave Previous Family');
    expect(mockPost.mock.calls[0][1].discover_invitations).toBe(true);
    await act(async () => { await tree!.root.findByProps({ testID: 'confirm-discovered-invitation' }).props.onPress(); });
    expect(mockPost.mock.calls[1][1]).toMatchObject({
      selected_invite_token: 'INV-ONE', expected_family_id: 'target',
      previous_family_id: 'previous', confirmed: true, create_family: false,
    });
    expect(mockAccept).toHaveBeenCalledTimes(1);
  });
  it('does not choose automatically among multiple invitations', async () => {
    mockPost.mockResolvedValueOnce({ data: discovered(true) });
    mockURL = link('8'.repeat(64));
    await act(async () => { tree = create(<Callback />); });
    expect(tree!.root.findByProps({ testID: 'confirm-discovered-invitation' }).props.disabled).toBe(true);
    expect(mockAccept).not.toHaveBeenCalled();
    await act(async () => { tree!.root.findByProps({ testID: 'invitation-choice-INV-TWO' }).props.onPress(); });
    await act(async () => { await tree!.root.findByProps({ testID: 'confirm-discovered-invitation' }).props.onPress(); });
    expect(mockPost.mock.calls[1][1].selected_invite_token).toBe('INV-TWO');
  });
  it('collects a genuinely new account name without offering independent family creation', async () => {
    mockPost.mockResolvedValueOnce({ data: discovered(false, true) });
    mockURL = link('9'.repeat(64));
    await act(async () => { tree = create(<Callback />); });
    expect(JSON.stringify(tree!.toJSON())).not.toContain('Create my family');
    expect(tree!.root.findByProps({ testID: 'confirm-discovered-invitation' }).props.disabled).toBe(true);
    await act(async () => { tree!.root.findByType('TextInput' as any).props.onChangeText('Joyce'); });
    await act(async () => { await tree!.root.findByProps({ testID: 'confirm-discovered-invitation' }).props.onPress(); });
    expect(mockPost.mock.calls[1][1]).toMatchObject({
      full_name: 'Joyce', create_family: false, confirmed: true, previous_family_id: null,
    });
  });
  it('preserves the invitation choice after an interrupted confirmation', async () => {
    mockPost.mockResolvedValueOnce({ data: discovered() }).mockRejectedValueOnce(new Error('Network interrupted'));
    mockURL = link('a'.repeat(64));
    await act(async () => { tree = create(<Callback />); });
    await act(async () => { await tree!.root.findByProps({ testID: 'confirm-discovered-invitation' }).props.onPress(); });
    // onPress returns void; flush its asynchronous redemption too.
    await act(async () => {});
    expect(mockAccept).not.toHaveBeenCalled();
    expect(JSON.stringify(tree!.toJSON())).toContain('Network interrupted');
    expect(tree!.root.findByProps({ testID: 'confirm-discovered-invitation' }).props.disabled).toBe(false);
    await act(async () => { await tree!.root.findByProps({ testID: 'confirm-discovered-invitation' }).props.onPress(); });
    expect(mockAccept).toHaveBeenCalledTimes(1);
  });
  it('lets an existing account continue without joining', async () => {
    mockPost.mockResolvedValueOnce({ data: discovered() });
    mockURL = link('b'.repeat(64));
    await act(async () => { tree = create(<Callback />); });
    await act(async () => { await tree!.root.findByProps({ testID: 'defer-discovered-invitations' }).props.onPress(); });
    expect(mockPost.mock.calls[1][1].defer_invitations).toBe(true);
    expect(mockPost.mock.calls[1][1].confirmed).toBeUndefined();
    expect(mockAccept).toHaveBeenCalledTimes(1);
  });
  it('completes an invited profile without offering or requesting a separate family', async () => {
    mockPost.mockResolvedValueOnce({ data: { needs_profile: true, invited: true } });
    mockURL = link('6'.repeat(64));
    await act(async () => { tree = create(<Callback />); });
    expect(JSON.stringify(tree!.toJSON())).toContain('Join my family');
    expect(JSON.stringify(tree!.toJSON())).not.toContain('Create my family');
    await act(async () => { tree!.root.findByType('TextInput' as any).props.onChangeText('Invited Person'); });
    const button = tree!.root.findAllByType('TouchableOpacity' as any).find((node: any) =>
      node.findAllByType('Text' as any).some((text: any) => text.children.join('') === 'Join my family'));
    await act(async () => { await button!.props.onPress(); });
    expect(mockPost.mock.calls[1][1]).toMatchObject({ full_name: 'Invited Person', create_family: false });
    expect(mockAccept).toHaveBeenCalledTimes(1);
  });

  it('saves deferred invitation context before installing an existing-account session', async () => {
    const { setPendingInvite } = require('../pendingInvite');
    mockPost.mockResolvedValueOnce({ data: {
      access_token: 'session', user: { id: 'existing', family_group_id: 'solo' },
      invite_pending: true, invite_token: 'INV-DEFERRED',
    } });
    mockURL = link('7'.repeat(64));
    await act(async () => { tree = create(<Callback />); });
    expect(setPendingInvite).toHaveBeenCalledWith('INV-DEFERRED');
    expect(setPendingInvite.mock.invocationCallOrder.at(-1)).toBeLessThan(mockAccept.mock.invocationCallOrder[0]);
    expect(mockReplace).toHaveBeenCalledWith('/invite/INV-DEFERRED');
  });
});
