/**
 * Pure TypeScript Jalali (Solar Hijri) <-> Gregorian date conversion & formatting utilities.
 * Zero external dependencies; handles Persian (۰-۹), Arabic (٠-٩), and ASCII (0-9) digits.
 */

const PERSIAN_DIGITS = '۰۱۲۳۴۵۶۷۸۹';
const ARABIC_DIGITS = '٠١٢٣٤٥٦٧٨٩';

export function normalizeDigits(input: string): string {
  let out = '';
  for (const ch of input) {
    const pIdx = PERSIAN_DIGITS.indexOf(ch);
    if (pIdx !== -1) {
      out += String(pIdx);
      continue;
    }
    const aIdx = ARABIC_DIGITS.indexOf(ch);
    if (aIdx !== -1) {
      out += String(aIdx);
      continue;
    }
    out += ch;
  }
  return out;
}

export function toPersianDigits(input: string | number): string {
  return String(input).replace(/\d/g, (d) => PERSIAN_DIGITS[Number(d)]);
}

function div(a: number, b: number): number {
  return Math.trunc(a / b);
}

/**
 * Converts a Gregorian (gy, gm, gd) date to Jalali (jy, jm, jd).
 * gm is 1-based (1..12), gd is 1-based (1..31).
 */
export function gregorianToJalali(gy: number, gm: number, gd: number): [number, number, number] {
  const gdm = [0, 31, 59, 90, 120, 151, 181, 212, 243, 273, 304, 334];
  const gy2 = gm > 2 ? gy + 1 : gy;
  let days =
    355666 +
    365 * gy +
    div(gy2 + 3, 4) -
    div(gy2 + 99, 100) +
    div(gy2 + 399, 400) +
    gd +
    gdm[gm - 1];
  let jy = -1595 + 33 * div(days, 12053);
  days %= 12053;
  jy += 4 * div(days, 1461);
  days %= 1461;
  if (days > 365) {
    jy += div(days - 1, 365);
    days = (days - 1) % 365;
  }
  const jm = days < 186 ? 1 + div(days, 31) : 7 + div(days - 186, 30);
  const jd = 1 + (days < 186 ? days % 31 : (days - 186) % 30);
  return [jy, jm, jd];
}

/**
 * Converts a Jalali (jy, jm, jd) date to Gregorian (gy, gm, gd).
 * jm is 1-based (1..12), jd is 1-based (1..31).
 */
export function jalaliToGregorian(jy: number, jm: number, jd: number): [number, number, number] {
  const jyAdj = jy + 1595;
  let days =
    -355668 +
    365 * jyAdj +
    div(jyAdj, 33) * 8 +
    div((jyAdj % 33) + 3, 4) +
    jd +
    (jm < 7 ? (jm - 1) * 31 : (jm - 7) * 30 + 186);
  let gy = 400 * div(days, 146097);
  days %= 146097;
  if (days > 36524) {
    gy += 100 * div(--days, 36524);
    days %= 36524;
    if (days >= 365) days++;
  }
  gy += 4 * div(days, 1461);
  days %= 1461;
  if (days > 365) {
    gy += div(days - 1, 365);
    days = (days - 1) % 365;
  }
  let gd = days + 1;
  const salA = [
    0,
    31,
    (gy % 4 === 0 && gy % 100 !== 0) || gy % 400 === 0 ? 29 : 28,
    31,
    30,
    31,
    30,
    31,
    31,
    30,
    31,
    30,
    31,
  ];
  let gm = 0;
  for (; gm < 13 && gd > salA[gm]; gm++) {
    gd -= salA[gm];
  }
  return [gy, gm, gd];
}

/**
 * Formats an ISO-8601 date/timestamp string into YYYY/MM/DD (Jalali, ASCII digits for input editing
 * or Persian digits for display).
 */
export function isoToJalaliInput(isoString: string | null | undefined): string {
  if (!isoString) return '';
  const date = new Date(isoString);
  if (Number.isNaN(date.getTime())) return '';
  const [jy, jm, jd] = gregorianToJalali(
    date.getUTCFullYear(),
    date.getUTCMonth() + 1,
    date.getUTCDate()
  );
  return `${jy}/${String(jm).padStart(2, '0')}/${String(jd).padStart(2, '0')}`;
}

export function formatJalaliDisplay(isoString: string | null | undefined): string {
  const ascii = isoToJalaliInput(isoString);
  return ascii ? toPersianDigits(ascii) : '';
}

/**
 * Parses a Jalali date string (YYYY/MM/DD or YYYY-MM-DD, Persian or ASCII digits)
 * into an ISO-8601 UTC midnight string, or returns null if invalid.
 */
export function jalaliInputToIso(jalaliStr: string | null | undefined): string | null {
  if (!jalaliStr) return null;
  const normalized = normalizeDigits(jalaliStr.trim()).replace(/-/g, '/');
  const match = /^(\d{4})\/(\d{1,2})\/(\d{1,2})$/.exec(normalized);
  if (!match) return null;
  const jy = Number(match[1]);
  const jm = Number(match[2]);
  const jd = Number(match[3]);
  if (jy < 1300 || jy > 1500 || jm < 1 || jm > 12 || jd < 1 || jd > 31) {
    return null;
  }
  if (jm > 6 && jd > 30) {
    return null;
  }
  const [gy, gm, gd] = jalaliToGregorian(jy, jm, jd);
  // Round-trip check for Esfand 30 in non-leap years
  const [rjy, rjm, rjd] = gregorianToJalali(gy, gm, gd);
  if (rjy !== jy || rjm !== jm || rjd !== jd) {
    return null;
  }
  return new Date(Date.UTC(gy, gm - 1, gd, 0, 0, 0)).toISOString();
}

export function todayJalaliInput(): string {
  return isoToJalaliInput(new Date().toISOString());
}
