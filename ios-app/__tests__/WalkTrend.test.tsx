/**
 * WALK_TREND_V1: a slow change over weeks. VIGIL's "usual" is the last 30 days, so it moves along with a slow
 * decline and hides it; this compares the last two weeks with the month before last, and says nothing it cannot back.
 * LOCAL_DAY_V1: "the last 7 days" are the phone's days, not UTC days.
 */
import {it, expect} from '@jest/globals';
const {walkTrend, localDay} = require('../App');

const today = new Date(2026, 11, 22, 21, 30);           // 9:30 pm: already tomorrow in UTC for the US
const day = (ago: number) => localDay(new Date(2026, 11, 22 - ago, 12));
const make = (f: (ago: number) => number | null, from = 59) =>
  Array.from({length: from + 1}, (_, i) => ({date: day(from - i), avg_speed: f(from - i)}));
const wob = (ago: number) => ((ago * 7) % 5 - 2) * 0.01;   // day-to-day spread of a few cm/s

it('sees a slow decline that a rolling normal hides', () => {
  const series = make(a => 0.80 + a * 0.0025 + wob(a));    // about 10 cm/s slower over 6 weeks
  const t = walkTrend(series, today);
  expect(t.status).toBe('slower');
  expect(t.before).toBeGreaterThan(t.now);
  // Insights' own rule: the last days' average against the last 30 days, noticed from 1.5 spreads on
  const last30 = series.slice(-30).map(d => d.avg_speed as number), avg = (a: number[]) => a.reduce((x, y) => x + y, 0) / a.length;
  const sd = Math.sqrt(last30.reduce((x, y) => x + (y - avg(last30)) ** 2, 0) / 29);
  expect(Math.abs(avg(last30.slice(-3)) - avg(last30)) / sd).toBeLessThan(1.5);                       // why it was missed
});
it('stays quiet when nothing real changed', () => {
  expect(walkTrend(make(a => 1.0 + wob(a)), today).status).toBe('steady');
  expect(walkTrend(make(a => 1.0 + (a < 14 ? -0.02 : 0) + wob(a)), today).status).toBe('steady');        // too small to matter
  expect(walkTrend(make(a => 1.0 + ((a * 13) % 7 - 3) * 0.12 + (a < 14 ? -0.06 : 0)), today).status).toBe('steady');   // lost in the spread
});
it('sees someone getting faster', () => {
  expect(walkTrend(make(a => 0.9 + (a < 14 ? 0.12 : 0) + wob(a)), today).status).toBe('faster');
});
it('says it is still learning, with how far it is, instead of guessing', () => {
  expect(walkTrend([], today)).toMatchObject({status: 'learning', recentDays: 0, earlierDays: 0});
  expect(walkTrend(make(() => 1, 13), today)).toMatchObject({status: 'learning', recentDays: 14, earlierDays: 0});
  expect(walkTrend(make(a => (a % 9 === 0 ? 1 : null)), today).status).toBe('learning');
  expect(walkTrend([{date: 'bad', avg_speed: 1}, {date: day(1), avg_speed: NaN}] as any, today).status).toBe('learning');
});
it('uses the phone\'s own day late in the evening', () => {
  expect(localDay(today)).toBe('2026-12-22');
});
