import React from 'react';
import { Text, TextInput, TouchableOpacity, View } from 'react-native';
import { styles } from './EmailSignInScreen';

export type IncomingInvitation = {
  token: string;
  family_group_id: string;
  family_name: string;
  inviter_name: string;
};
export type InvitationPreview = {
  invitations: IncomingInvitation[];
  needs_profile: boolean;
  can_defer: boolean;
  previous_family_id: string | null;
  previous_family_name?: string;
  full_name?: string;
};

export default function InvitationConfirmation({
  preview, selected, name, busy, onSelect, onName, onConfirm, onDefer,
}: {
  preview: InvitationPreview; selected: string; name: string; busy: boolean;
  onSelect: (token: string) => void; onName: (name: string) => void;
  onConfirm: () => void; onDefer: () => void;
}) {
  const invitation = preview.invitations.find(item => item.token === selected);
  return <View>
    <Text style={styles.copy}>We found {preview.invitations.length === 1 ? 'an invitation' : 'invitations'} for your verified email. Joining is your choice.</Text>
    {preview.invitations.map(item => <TouchableOpacity
      key={item.token} accessibilityRole="radio" accessibilityState={{ checked: selected === item.token, disabled: busy }}
      disabled={busy} style={styles.linkButton} onPress={() => onSelect(item.token)}
      testID={`invitation-choice-${item.token}`}
    ><Text style={styles.link}>{selected === item.token ? 'Selected: ' : ''}{item.family_name} — invited by {item.inviter_name}</Text></TouchableOpacity>)}
    {preview.needs_profile && <>
      <Text style={styles.copy}>Enter your name. You will not create a separate family.</Text>
      <TextInput accessibilityLabel="Your name" style={styles.input} value={name} onChangeText={onName} maxLength={80} editable={!busy} />
    </>}
    {invitation && <Text style={styles.copy}>
      {preview.previous_family_id && preview.previous_family_id !== invitation.family_group_id
        ? `You will leave ${preview.previous_family_name || 'your current family'} and join ${invitation.family_name}. Existing family-transfer and care-record protections still apply.`
        : `Confirm that you want to join ${invitation.family_name}.`}
    </Text>}
    <Text style={styles.copy}>Joining does not turn on location sharing. You choose that separately during setup.</Text>
    <TouchableOpacity accessibilityRole="button" testID="confirm-discovered-invitation"
      disabled={busy || !invitation || (preview.needs_profile && !name.trim())}
      style={styles.button} onPress={onConfirm}
    ><Text style={styles.buttonText}>{busy ? 'Joining…' : invitation ? `Join ${invitation.family_name}` : 'Choose a family to continue'}</Text></TouchableOpacity>
    {preview.can_defer && <TouchableOpacity accessibilityRole="button" testID="defer-discovered-invitations"
      disabled={busy} style={styles.linkButton} onPress={onDefer}
    ><Text style={styles.link}>Continue without joining</Text></TouchableOpacity>}
  </View>;
}
