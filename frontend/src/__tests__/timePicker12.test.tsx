import React from 'react';
import TestRenderer, { act } from 'react-test-renderer';
import { Colors } from '../theme';

jest.mock('react-native', () => ({
  Platform: { OS: 'android', select: (obj: any) => obj.android ?? obj.default },
  View: 'View',
  Text: 'Text',
  TextInput: 'TextInput',
  ScrollView: 'ScrollView',
  TouchableOpacity: 'TouchableOpacity',
  Modal: ({ visible, children }: any) => (visible ? children : null),
  StyleSheet: { create: (s: any) => s },
}));

import { TimePicker12 } from '../TimePicker12';

function flattenStyle(style: any): Record<string, any> {
  if (!style) return {};
  if (Array.isArray(style)) return Object.assign({}, ...style.map(flattenStyle));
  return style;
}

describe('TimePicker12 AM/PM accessibility and 12 AM / 12 PM handling', () => {
  let tree: any = null;

  afterEach(() => {
    if (tree) {
      act(() => {
        tree.unmount();
      });
      tree = null;
    }
  });

  test('opens custom accessible modal on Android with green selected AM/PM and white bold text', async () => {
    const onChange = jest.fn();
    await act(async () => {
      tree = TestRenderer.create(
        <TimePicker12 value="08:30" onChange={onChange} testIDPrefix="tp" />,
      );
    });

    // Open modal
    await act(async () => {
      tree.root.findByProps({ testID: 'tp' }).props.onPress();
    });

    const amBtn = tree.root.findByProps({ testID: 'tp-am' });
    const pmBtn = tree.root.findByProps({ testID: 'tp-pm' });
    expect(amBtn.props.accessibilityRole).toBe('radio');
    expect(amBtn.props.accessibilityState).toEqual({ selected: true, checked: true });
    expect(pmBtn.props.accessibilityState).toEqual({ selected: false, checked: false });
    expect(flattenStyle(amBtn.props.style).backgroundColor).toBe(Colors.primary);
    expect(flattenStyle(pmBtn.props.style).backgroundColor).toBe(Colors.background);

    const amText = amBtn.findByType('Text');
    expect(flattenStyle(amText.props.style).color).toBe(Colors.surface);

    // Tap PM -> immediate highlight & preview update
    await act(async () => {
      pmBtn.props.onPress();
    });
    const pmBtnAfter = tree.root.findByProps({ testID: 'tp-pm' });
    expect(pmBtnAfter.props.accessibilityState).toEqual({ selected: true, checked: true });
    expect(flattenStyle(pmBtnAfter.props.style).backgroundColor).toBe(Colors.primary);
    expect(flattenStyle(pmBtnAfter.findByType('Text').props.style).color).toBe(Colors.surface);

    const preview = tree.root.findByProps({ testID: 'tp-preview' });
    const previewStr = Array.isArray(preview.props.children)
      ? preview.props.children.join('')
      : String(preview.props.children);
    expect(previewStr).toBe('8:30 PM');

    // Cancel must NOT commit
    await act(async () => {
      tree.root.findByProps({ testID: 'tp-cancel' }).props.onPress();
    });
    expect(onChange).not.toHaveBeenCalled();

    // Reopen, tap PM, tap Done -> commits 20:30
    await act(async () => {
      tree.root.findByProps({ testID: 'tp' }).props.onPress();
    });
    await act(async () => {
      tree.root.findByProps({ testID: 'tp-pm' }).props.onPress();
    });
    await act(async () => {
      tree.root.findByProps({ testID: 'tp-done' }).props.onPress();
    });
    expect(onChange).toHaveBeenCalledWith('20:30');
  });

  test('correctly handles 12 AM (00:00) and 12 PM (12:00)', async () => {
    const onChange = jest.fn();
    await act(async () => {
      tree = TestRenderer.create(
        <TimePicker12 value="00:00" onChange={onChange} testIDPrefix="noon" />,
      );
    });

    // 00:00 displays 12:00 AM
    const fieldText = tree.root.findByProps({ testID: 'noon' }).findAllByType('Text')[0];
    expect(fieldText.props.children).toBe('12:00 AM');

    await act(async () => {
      tree.root.findByProps({ testID: 'noon' }).props.onPress();
    });
    expect(tree.root.findByProps({ testID: 'noon-am' }).props.accessibilityState.selected).toBe(true);

    // Switch to 12:00 PM -> emits 12:00
    await act(async () => {
      tree.root.findByProps({ testID: 'noon-pm' }).props.onPress();
    });
    await act(async () => {
      tree.root.findByProps({ testID: 'noon-done' }).props.onPress();
    });
    expect(onChange).toHaveBeenLastCalledWith('12:00');

    // Switch back to 12:00 AM -> emits 00:00
    await act(async () => {
      tree.update(<TimePicker12 value="12:00" onChange={onChange} testIDPrefix="noon" />);
    });
    await act(async () => {
      tree.root.findByProps({ testID: 'noon' }).props.onPress();
    });
    await act(async () => {
      tree.root.findByProps({ testID: 'noon-am' }).props.onPress();
    });
    await act(async () => {
      tree.root.findByProps({ testID: 'noon-done' }).props.onPress();
    });
    expect(onChange).toHaveBeenLastCalledWith('00:00');
  });
});
