export type SafeAreaVerticalInsets = {
  top?: number;
  bottom?: number;
};

const MIN_VERTICAL_EDGE_PADDING = 16;
const EXTRA_SAFE_AREA_CLEARANCE = 12;
const MIN_MODAL_CARD_HEIGHT = 320;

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

export function getDeleteAccountModalCardMaxHeight(
  windowHeight: number,
  insets: SafeAreaVerticalInsets,
): number {
  const { paddingTop, paddingBottom } = getDeleteAccountModalBackdropInsets(insets);
  if (!Number.isFinite(windowHeight) || windowHeight <= 0) {
    return MIN_MODAL_CARD_HEIGHT;
  }
  return Math.max(MIN_MODAL_CARD_HEIGHT, Math.floor(windowHeight - paddingTop - paddingBottom));
}
