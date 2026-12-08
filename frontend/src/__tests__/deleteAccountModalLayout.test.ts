import { readFileSync } from 'fs';
import { join } from 'path';
import {
  getDeleteAccountModalBackdropInsets,
  getDeleteAccountModalCardMaxHeight,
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

  it('caps modal card height inside the visible safe area on compact Android screens', () => {
    // Compact Samsung phone (~640dp tall, 24dp status bar, 48dp navigation bar)
    const maxHeight = getDeleteAccountModalCardMaxHeight(640, { top: 24, bottom: 48 });
    expect(maxHeight).toBe(544);
    expect(maxHeight + 36 + 60).toBeLessThanOrEqual(640);
  });

  it('never collapses below a usable minimum height on invalid dimensions', () => {
    expect(getDeleteAccountModalCardMaxHeight(0, { top: 24, bottom: 48 })).toBe(320);
    expect(getDeleteAccountModalCardMaxHeight(Number.NaN, {})).toBe(320);
  });

  it('wraps the Delete Account dialog in keyboard avoidance, safe-area insets, and an independent ScrollView', () => {
    const modalStart = meSource.indexOf('testID="me-delete-account-modal"');
    expect(modalStart).toBeGreaterThan(-1);
    const modalEnd = meSource.indexOf('</Modal>', modalStart);
    expect(modalEnd).toBeGreaterThan(modalStart);
    const modalWindow = meSource.slice(Math.max(0, modalStart - 500), modalEnd);

    expect(modalWindow).toContain('KeyboardAvoidingView');
    expect(modalWindow).toContain("Platform.OS === 'ios' ? 'padding' : 'height'");
    expect(modalWindow).toContain('deleteModalInsets');
    expect(modalWindow).toContain('maxHeight: deleteModalMaxHeight');
    expect(modalWindow).toContain('testID="me-delete-account-scroll"');
    expect(modalWindow).toContain('keyboardShouldPersistTaps="handled"');
    expect(modalWindow).toContain('testID="me-delete-account-actions"');
    expect(modalWindow).toContain('testID="me-delete-confirm-input"');
    expect(modalWindow).toContain('testID="me-delete-account-confirm"');
    expect(modalWindow).toContain('testID="me-delete-account-cancel"');

    // ScrollView must close BEFORE the fixed footer holding the DELETE input and buttons
    const scrollCloseIdx = modalWindow.indexOf('</ScrollView>');
    const actionsIdx = modalWindow.indexOf('testID="me-delete-account-actions"');
    const confirmIdx = modalWindow.indexOf('testID="me-delete-account-confirm"');
    expect(scrollCloseIdx).toBeGreaterThan(-1);
    expect(actionsIdx).toBeGreaterThan(scrollCloseIdx);
    expect(confirmIdx).toBeGreaterThan(actionsIdx);
  });
});
