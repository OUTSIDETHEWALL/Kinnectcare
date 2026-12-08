import { readFileSync } from 'fs';
import { join } from 'path';
import {
  getDeleteAccountModalBackdropInsets,
  getDeleteAccountModalKeyboardAvoidingProps,
} from '../deleteAccountModalLayout';

const meSource = readFileSync(join(__dirname, '../../app/(tabs)/me.tsx'), 'utf8');

describe('Delete Account confirmation modal layout', () => {
  it('adds safe-area clearance above Android 3-button and gesture navigation bars', () => {
    // Typical Samsung Android 3-button navigation bar (48dp) and status bar (28dp)
    expect(getDeleteAccountModalBackdropInsets({ top: 28, bottom: 48 })).toEqual({
      paddingTop: 40,
      paddingBottom: 60,
    });
    // Compact / web fallback when insets are 0 or negative
    expect(getDeleteAccountModalBackdropInsets({ top: 0, bottom: 0 })).toEqual({
      paddingTop: 16,
      paddingBottom: 16,
    });
    expect(getDeleteAccountModalBackdropInsets({ top: -10, bottom: -5 })).toEqual({
      paddingTop: 16,
      paddingBottom: 16,
    });
  });

  it('disables KeyboardAvoidingView on Android and uses padding avoidance on iOS', () => {
    expect(getDeleteAccountModalKeyboardAvoidingProps('android')).toEqual({
      enabled: false,
      behavior: undefined,
    });
    expect(getDeleteAccountModalKeyboardAvoidingProps('ios')).toEqual({
      enabled: true,
      behavior: 'padding',
    });
    expect(getDeleteAccountModalKeyboardAvoidingProps('web')).toEqual({
      enabled: false,
      behavior: undefined,
    });
  });

  it('uses an Android-stable Modal without statusBarTranslucent, Android height avoidance, or pixel maxHeight', () => {
    const modalAnchor = meSource.indexOf('testID="me-delete-account-modal"');
    expect(modalAnchor).toBeGreaterThan(-1);
    const modalOpenIdx = meSource.lastIndexOf('<Modal', modalAnchor);
    const modalEndIdx = meSource.indexOf('</Modal>', modalAnchor);
    expect(modalOpenIdx).toBeGreaterThan(-1);
    expect(modalEndIdx).toBeGreaterThan(modalAnchor);
    const modalBlock = meSource.slice(modalOpenIdx, modalEndIdx + '</Modal>'.length);

    // Must not reintroduce the PR #248 Android instability triggers
    expect(modalBlock).not.toContain('statusBarTranslucent');
    expect(modalBlock).not.toContain("behavior={Platform.OS === 'ios' ? 'padding' : 'height'}");
    expect(modalBlock).not.toContain("behavior=\"height\"");
    expect(modalBlock).not.toContain('deleteModalMaxHeight');

    // Uses safe-area-padded backdrop + platform-aware KeyboardAvoidingView
    expect(modalBlock).toContain('deleteModalInsets');
    expect(modalBlock).toContain('KeyboardAvoidingView');
    expect(modalBlock).toContain('enabled={deleteModalKeyboardProps.enabled}');
    expect(modalBlock).toContain('behavior={deleteModalKeyboardProps.behavior}');

    // Card height is constrained responsively to 100% of the safe-area-padded backdrop
    const cardStyleStart = meSource.indexOf('deleteModalCard: {');
    const cardStyleEnd = meSource.indexOf('},', cardStyleStart);
    expect(cardStyleStart).toBeGreaterThan(-1);
    const cardStyleBlock = meSource.slice(cardStyleStart, cardStyleEnd);
    expect(cardStyleBlock).toContain("maxHeight: '100%'");

    // Independent ScrollView closes BEFORE the fixed confirmation & action footer
    expect(modalBlock).toContain('testID="me-delete-account-scroll"');
    expect(modalBlock).toContain('keyboardShouldPersistTaps="handled"');
    expect(modalBlock).toContain('testID="me-delete-account-actions"');
    expect(modalBlock).toContain('testID="me-delete-confirm-input"');
    expect(modalBlock).toContain('testID="me-delete-account-confirm"');
    expect(modalBlock).toContain('testID="me-delete-account-cancel"');

    const scrollCloseIdx = modalBlock.indexOf('</ScrollView>');
    const actionsIdx = modalBlock.indexOf('testID="me-delete-account-actions"');
    const confirmIdx = modalBlock.indexOf('testID="me-delete-account-confirm"');
    expect(scrollCloseIdx).toBeGreaterThan(-1);
    expect(actionsIdx).toBeGreaterThan(scrollCloseIdx);
    expect(confirmIdx).toBeGreaterThan(actionsIdx);
  });
});
