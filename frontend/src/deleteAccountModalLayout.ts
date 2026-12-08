export type SafeAreaVerticalInsets = {
  top?: number;
  bottom?: number;
};

export type DeleteAccountKeyboardAvoidingProps = {
  enabled: boolean;
  behavior?: 'padding';
};

const MIN_VERTICAL_EDGE_PADDING = 16;
const EXTRA_SAFE_AREA_CLEARANCE = 12;

function sanitizeInset(value?: number): number {
  return typeof value === 'number' && Number.isFinite(value) && value > 0 ? value : 0;
}

export function getDeleteAccountModalBackdropInsets(insets: SafeAreaVerticalInsets): {
  paddingTop: number;
  paddingBottom: number;
} {
  const safeTop = sanitizeInset(insets.top);
  const safeBottom = sanitizeInset(insets.bottom);
  return {
    paddingTop: Math.max(MIN_VERTICAL_EDGE_PADDING, safeTop + EXTRA_SAFE_AREA_CLEARANCE),
    paddingBottom: Math.max(MIN_VERTICAL_EDGE_PADDING, safeBottom + EXTRA_SAFE_AREA_CLEARANCE),
  };
}

/**
 * Android Modal windows already resize/pan natively for the soft keyboard.
 * Enabling KeyboardAvoidingView with behavior="height" on Android inside a
 * Modal conflicts with native IME layout and causes vertical jumps / clipping.
 */
export function getDeleteAccountModalKeyboardAvoidingProps(
  platformOS: string,
): DeleteAccountKeyboardAvoidingProps {
  if (platformOS === 'ios') {
    return { enabled: true, behavior: 'padding' };
  }
  return { enabled: false, behavior: undefined };
}
