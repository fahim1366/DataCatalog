import { describe, expect, it } from 'vitest';
import {
  formatJalaliDisplay,
  gregorianToJalali,
  isoToJalaliInput,
  jalaliInputToIso,
  jalaliToGregorian,
} from './jalali-date.util';

describe('jalali-date.util', () => {
  it('converts known Gregorian date 2026-12-13 to Jalali 1405/09/22 and back', () => {
    expect(gregorianToJalali(2026, 12, 13)).toEqual([1405, 9, 22]);
    expect(jalaliToGregorian(1405, 9, 22)).toEqual([2026, 12, 13]);
  });

  it('formats ISO string to Jalali input and Persian display', () => {
    const iso = '2026-12-13T10:30:00Z';
    expect(isoToJalaliInput(iso)).toBe('1405/09/22');
    expect(formatJalaliDisplay(iso)).toBe('۱۴۰۵/۰۹/۲۲');
  });

  it('parses Persian or ASCII Jalali input to ISO UTC string and rejects invalid dates', () => {
    expect(jalaliInputToIso('۱۴۰۵/۰۹/۲۲')).toBe('2026-12-13T00:00:00.000Z');
    expect(jalaliInputToIso('1405-09-22')).toBe('2026-12-13T00:00:00.000Z');
    expect(jalaliInputToIso('1405/07/31')).toBeNull();
    expect(jalaliInputToIso('invalid')).toBeNull();
  });
});
