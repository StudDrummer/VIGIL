/**
 * ALERT_WHO_V1, ALERT_DETAILS_V1, PLAIN_ERROR_V1: an alert only names a person when VIGIL knows who it was,
 * its details are written for a family, and an error says what to do instead of a status code.
 */
import React from 'react';
import {it, expect, jest, beforeEach, afterEach} from '@jest/globals';
import renderer, {act} from 'react-test-renderer';

const store: Record<string, string> = {};
const mockStore = () => store;
jest.mock('@react-native-async-storage/async-storage', () => ({__esModule: true, default: {
  getItem: async (k: string) => (k in mockStore() ? mockStore()[k] : null),
  setItem: async (k: string, v: string) => { mockStore()[k] = v; },
  removeItem: async (k: string) => { delete mockStore()[k]; },
}}));
jest.mock('react-native-image-picker', () => ({launchImageLibrary: jest.fn(), launchCamera: jest.fn()}));
jest.mock('react-native-health', () => ({__esModule: true, default: null}));

const SITES = [{id: 'home01', name: 'Living room', home: 'Lals Home', online: true}];
const mockSites = () => SITES;
const mockAlerts = [
  {id: 7, alert_type: 'fall', detected_at: new Date().toISOString(), seen: 0, site_id: 'home01', room: 'Living room', key: 'home01:7',
    payload: {hip_drop_pct: 0.61, torso_angle: 78.4, message: 'Fall detected by camera'}},
  {id: 8, alert_type: 'health_signal', detected_at: new Date().toISOString(), seen: 0, site_id: 'home01', room: 'Living room', key: 'home01:8',
    payload: {metric: 'Longest still period', day: '2026-12-21', value: 95, baseline: 40, unit: 'min', z_score: 3.1, who: 'Everyone at home', message: 'x'}},
];
const mockUnnamed: any[] = [], mockCleared: string[] = [], mockFresh = {on: true, online: false};
const mockNet = {ackFails: false, newPerson: false, saveFails: false, contact: ''};
const mockReply = (url: string): any => {
  if (url.endsWith('/ack') && mockNet.ackFails) throw new Error('Network Error');
  if (/\/(identify|merge)$/.test(url) && mockNet.saveFails) throw new Error('Network Error');
  if (url.endsWith('/persons/alerts') && mockNet.newPerson) return [{id: 3, alert_type: 'new_person', room_id: 'room_1', person_ids: ['new1'], resolved: 0, created_at: ''}];
  if (url.endsWith('/auth/me')) return {sites: mockSites(), user: {}};
  if (url.includes('/auth/home/') && url.endsWith('/alerts')) return {status: 'ok', home: 'Lals Home', alerts: mockAlerts,
    rooms: [{id: 'home01', name: 'Living room', ok: true}]};
  if (url.endsWith('/alerts/all')) return mockAlerts;
  if (url.includes('/auth/home/') && url.endsWith('/people')) return {people: []};
  if (url.endsWith('/overview')) return {rooms: []};
  if (url.endsWith('/members')) return {my_role: 'owner', members: []};
  if (url.endsWith('/health')) return {status: 'ok'};
  if (url.endsWith('/config')) return {resident_name: 'Shivani', emergency_phone: mockNet.contact || null};
  if (url.endsWith('/persons/unnamed/clear')) { mockCleared.push(url); mockUnnamed.length = 0; return {status: 'ok', cleared: 2}; }
  if (url.endsWith('/persons/in-view')) return {people: [], identifying: 0, others: [], fresh: mockFresh.on};
  if (url.endsWith('/camera/status') && mockFresh.online) return {online: true, person_present: false, person_count: 0, fps: 11};
  if (url.endsWith('/persons')) return [...mockUnnamed, {id: 'a1', name: 'Shivani', is_resident: 1}, {id: 'a2', name: 'Dad', is_resident: 0}];
  if (url.endsWith('/rooms') || url.endsWith('/persons/alerts')) return [];
  return {};
};
jest.mock('axios', () => {
  const f = () => async (url: string) => ({status: 200, data: mockReply(url)});
  const c: any = {get: f(), post: f(), delete: f(), defaults: {headers: {common: {}}},
    interceptors: {request: {use: () => 0}, response: {use: () => 0}}};
  c.create = () => c;
  return {__esModule: true, default: c};
});
import {AccessibilityInfo, Alert} from 'react-native';
(AccessibilityInfo as any).isReduceMotionEnabled = async () => false;
(globalThis as any).XMLHttpRequest = class { open() {} send() {} abort() {} setRequestHeader() {} };
const A = require('../App');
const App = A.default;

const text = (t: any): string => t == null ? '' : typeof t === 'string' ? t : Array.isArray(t) ? t.map(text).join('') : text(t.children) + '\n';
const run = async (ms: number) => { for (let i = 0; i < ms; i += 500) await act(async () => { jest.advanceTimersByTime(500); await Promise.resolve(); }); };
const press = async (tree: any, label: string) => {
  const hit = tree.root.findAll((n: any) => typeof n.props.onPress === 'function' &&
    (n.props.accessibilityLabel === label || n.findAll((x: any) => x.type === 'Text' && text(x.props.children).trim() === label).length > 0));
  if (!hit.length) throw new Error('no button ' + label);
  await act(async () => { hit[hit.length - 1].props.onPress(); });
  await run(1000);
};
beforeEach(() => {
  jest.useFakeTimers();
  store['@vigil_onboarding_v1'] = 'done';
  store.vigil_caregiver_name = 'Rushil';
  store['@vigil_cloud_v1'] = JSON.stringify({gateway: 'https://gw.test', token: 't', email: 'e', sites: SITES, siteId: 'home01'});
});
afterEach(() => { jest.useRealTimers(); });

const two = [{id: 'a1', name: 'Shivani', is_resident: 1}, {id: 'a2', name: 'Dad', is_resident: 0}];
it('names a person only when the alert says who, or when only one person lives there', () => {
  const fall = (payload: any) => ({id: 1, alert_type: 'fall', detected_at: '', seen: 0, payload});
  expect(A.alertWho(fall({}), two, 'Shivani').name).toBeNull();                              // two people: do not guess
  expect(A.alertWho(fall({person_id: 'a2'}), two, 'Shivani').name).toBe('Dad');
  expect(A.alertWho(fall({resident_name: 'Shivani'}), two, '').person.id).toBe('a1');
  expect(A.alertWho(fall({}), two.slice(0, 1), '').name).toBe('Shivani');
  expect(A.alertWho(fall({}), [], 'Shivani').name).toBe('Shivani');                          // nobody introduced: the setup name
  const room = A.alertWho({...fall({who: 'Everyone at home'}), alert_type: 'health_signal'}, two, 'Shivani');
  expect(room.name).toBe('Everyone at home');
  expect(room.person).toBeNull();                                                            // no one's photo on a whole-room number
  expect(A.alertWho({...fall({who: 'Dad'}), alert_type: 'health_signal'}, two, 'Shivani').person.id).toBe('a2');
});

it('writes alert details in plain words', () => {
  const rows = A.alertDetails({id: 1, alert_type: 'fall', detected_at: '2026-12-21T09:05:00', seen: 0, room: 'Kitchen',
    payload: {hip_drop_pct: 0.6, torso_angle: 78, message: 'Person on the floor for over 20 seconds', lab: true, person_id: 'a1'}});
  const t = rows.map((r: string[]) => r.join(': ')).join('\n');
  expect(t).toContain('Room: Kitchen');
  expect(t).toContain('Person on the floor for over 20 seconds');
  expect(t).toContain('Lab test');
  expect(t).not.toMatch(/hip_drop|torso|_|undefined|null|true/);
  const h = A.alertDetails({id: 2, alert_type: 'health_signal', detected_at: '2026-12-21T09:05:00', seen: 0,
    payload: {metric: 'Longest still period', value: 95, baseline: 40, unit: 'min', z_score: 3.1}}).map((r: string[]) => r.join(': ')).join('\n');
  expect(h).toContain('That day: 95 min');
  expect(h).toContain('Usual: 40 min');
  expect(A.alertDetails({id: 3, alert_type: 'stillness', detected_at: 'bad', seen: 0, payload: null})).toEqual([]);
});

it('says what to do instead of a status code', () => {
  expect(A.plainError({message: 'Network Error'})).toMatch(/internet/i);
  expect(A.plainError({message: 'timeout of 8000ms exceeded', code: 'ECONNABORTED'})).toMatch(/too long/i);
  for (const st of [502, 503, 504, 500]) expect(A.plainError({message: 'Request failed with status code ' + st, response: {status: st}})).not.toMatch(/\d/);
  expect(A.plainError({response: {status: 400, data: {reason: 'Use a longer name.'}}})).toBe('Use a longer name.');
  expect(A.plainError(undefined)).toBeTruthy();
});

it('shows this on screen: no guessed name, no raw fields', async () => {
  let tree: any;
  await act(async () => { tree = renderer.create(<App />); });
  await run(12000);
  const today = text(tree.toJSON());
  expect(today).toContain('Someone may have fallen');
  expect(today).not.toContain('Shivani may have fallen');
  await press(tree, 'Alerts');
  await press(tree, 'Details');
  await run(500);
  const alerts = text(tree.toJSON());
  expect(alerts).toContain('Everyone at home');
  expect(alerts).not.toMatch(/hip_drop_pct|z_score|torso_angle/);
  await act(async () => { tree.unmount(); });
});

it('says so when a tap on a fall did not reach VIGIL, and keeps the fall open', async () => {
  let tree: any;
  mockNet.ackFails = true;
  await act(async () => { tree = renderer.create(<App />); });
  await run(12000);
  await press(tree, 'I am checking on them');
  expect(text(tree.toJSON())).toContain('Not recorded yet');
  expect(text(tree.toJSON())).toContain('Someone may have fallen');
  mockNet.ackFails = false;
  await press(tree, 'I am checking on them');
  await run(1000);
  expect(text(tree.toJSON())).not.toContain('Someone may have fallen');
  await act(async () => { tree.unmount(); });
});

it('keeps the "Who is this?" sheet open and says so when a name could not be saved', async () => {
  const said: string[] = [];
  const spy = jest.spyOn(Alert, 'alert').mockImplementation((title: any) => { said.push(title); });
  let tree: any;
  Object.assign(mockNet, {newPerson: true, saveFails: true});
  await act(async () => { tree = renderer.create(<App />); });
  await run(14000);
  if (!text(tree.toJSON()).includes('New person detected')) await press(tree, 'Not now').catch(() => {});
  await run(8000);
  expect(text(tree.toJSON())).toContain('New person detected');
  await press(tree, 'Same as Shivani');
  expect(said).toEqual(['Not saved yet']);
  expect(text(tree.toJSON())).toContain('New person detected');
  const visitor = async () => {   // people chips can also read "Visitor": take the button in the sheet, next to "Not now"
    const row = tree.root.findAll((n: any) => typeof n.type === 'string' && n.type === 'View').filter((n: any) => /^Visitor\s*Not now$/.test(n.findAll((x: any) => x.type === 'Text').map((x: any) => text(x.props.children)).join(' ').trim())).pop();
    await act(async () => { row.findAll((n: any) => typeof n.props.onPress === 'function')[0].props.onPress(); });
    await run(1000);
  };
  await visitor();
  expect(said).toEqual(['Not saved yet', 'Not saved yet']);
  expect(text(tree.toJSON())).toContain('New person detected');
  Object.assign(mockNet, {newPerson: false, saveFails: false});
  await visitor();
  expect(text(tree.toJSON())).not.toContain('New person detected');
  await act(async () => { tree.unmount(); });
  spy.mockRestore();
});

it('says when this phone last tested its alerts, and when it is time again', () => {
  const now = Date.UTC(2026, 11, 22), d = 864e5;
  expect(A.testAge(null, now)).toMatchObject({due: true});
  expect(A.testAge(now - 3 * d, now)).toEqual({due: false, text: 'Last tested 3 days ago. Test once a month.'});
  expect(A.testAge(now, now).text).toContain('today');
  expect(A.testAge(now - 30 * d, now).due).toBe(true);
  expect(A.testAge(now + 400 * d, now).due).toBe(true);      // a phone clock that was wrong
});

it('offers a call button with the number from Settings when the person has no contact of their own', async () => {
  let tree: any;
  mockNet.contact = '+1 206 555 0100';
  await act(async () => { tree = renderer.create(<App />); });
  await run(12000);
  expect(text(tree.toJSON())).toContain('Call emergency contact');
  await act(async () => { tree.unmount(); });
  mockNet.contact = '';      // another home, no number: the one remembered on the phone must not be offered
  store['@vigil_profile_v1'] = store.vigil_profile = JSON.stringify({residentName: 'Shivani', emergencyPhone: '+1 206 555 0100', residentHeight: '165'});
  await act(async () => { tree = renderer.create(<App />); });
  await run(12000);
  expect(text(tree.toJSON())).not.toContain('Call emergency contact');
  await act(async () => { tree.unmount(); });
});

it('promises no text messages anywhere', () => {
  const src = require('fs').readFileSync(require('path').join(__dirname, '..', 'App.tsx'), 'utf8');
  expect(src).not.toMatch(/receives? an? (SMS|text)|Reply STOP|Message and data rates/i);
});

it('never carries a phone number or name from one home to another', async () => {
  const src = require('fs').readFileSync(require('path').join(__dirname, '..', 'App.tsx'), 'utf8');
  const reset = src.slice(src.indexOf('const resetSiteData='), src.indexOf('const enterCloud='));
  for (const f of ['setEmergencyPhone', 'setEmergencyEmail', 'setResidentName']) expect(reset).toContain(f + "('')");
});

it('never says all clear while a camera is offline', async () => {
  const keep = mockAlerts.splice(0); SITES[0].online = false;
  let tree: any;
  await act(async () => { tree = renderer.create(<App/>); });
  await run(6000);
  await press(tree, 'Alerts');
  const t = text(tree.toJSON());
  expect(t).not.toContain('All clear');
  expect(t).toContain('Living room is offline. VIGIL cannot see falls there until it is back.');
  SITES[0].online = true; mockAlerts.push(...keep);
  await act(async () => tree.unmount());
});

it('shows a bathroom sensor, says when it is offline, and lets it be removed', async () => {
  const keep = mockAlerts.splice(0);
  const sen = [{id: 'radar-bath', room: 'Upstairs bath', online: true, quiet_min: 1}];
  (SITES[0] as any).sensors = sen;
  let tree: any;
  await act(async () => { tree = renderer.create(<App/>); });
  await run(6000);
  await press(tree, 'Alerts');
  expect(text(tree.toJSON())).toContain('All clear');
  await act(async () => tree.unmount());
  (SITES[0] as any).sensors = [{...sen[0], online: false, quiet_min: 40}];
  await act(async () => { tree = renderer.create(<App/>); });
  await run(6000);
  await press(tree, 'Alerts');
  const t = text(tree.toJSON());
  expect(t).not.toContain('All clear');
  expect(t).toContain('Upstairs bath sensor is offline. VIGIL cannot see falls there until it is back.');
  const ax = require('axios').default, calls: any[] = [];
  const old = ax.delete;
  ax.delete = async (url: string, o: any) => { calls.push([url, o]); return {status: 200, data: {status: 'ok'}}; };
  await press(tree, 'Today');
  await press(tree, 'Lals Home. Homes and rooms');
  expect(text(tree.toJSON())).toContain('Offline: check it is plugged in and its wires are in place');
  await press(tree, 'Remove the Upstairs bath sensor');
  expect(calls).toHaveLength(1);
  expect(calls[0][0]).toBe('https://gw.test/s/home01/sensors/radar-bath');
  expect(calls[0][1].headers['X-VIGIL-Key']).toBe('t');
  expect(text(tree.toJSON())).not.toContain('Offline: check it is plugged in');
  ax.delete = old; delete (SITES[0] as any).sensors; mockAlerts.push(...keep);
  await act(async () => tree.unmount());
});

it('the "alerts cleared" message sits above the tabs and goes away by itself', async () => {   // TOAST_ABOVE_BAR_V1
  const falls = mockAlerts.splice(0, 1);          // a fall would ask first
  let tree: any;
  await act(async () => { tree = renderer.create(<App/>); });
  await run(6000);
  await press(tree, 'Alerts');
  await press(tree, 'Clear all');
  expect(text(tree.toJSON())).toContain('1 alert cleared');
  const {StyleSheet} = require('react-native');
  const live = tree.root.findAll((n: any) => n.props.accessibilityLiveRegion === 'polite')[0];
  let box = live; while (box && StyleSheet.flatten(box.props.style)?.position !== 'absolute') box = box.parent;
  expect(StyleSheet.flatten(box.props.style).bottom).toBeGreaterThanOrEqual(117);   // the tab bar is 117 pt tall on the test iPhone
  await run(8000);
  expect(text(tree.toJSON())).not.toContain('alert cleared');
  await act(async () => tree.unmount());
  mockAlerts.unshift(...falls);
});

it('clears everyone without a name at once, lets it be undone, and only then forgets them', async () => {   // CLEAR_UNNAMED_V1
  const people = [{id: 'u1', name: null, is_resident: 0}, {id: 'u2', name: null, is_resident: 0}];
  mockUnnamed.push(...people);
  let tree: any;
  await act(async () => { tree = renderer.create(<App/>); });
  await run(6000);
  await press(tree, 'Settings');
  const cam = () => tree.root.findAll((n: any) => n.type === 'Text' && text(n.props.children).trim() === 'Someone not named yet').length;
  if (!text(tree.toJSON()).includes('Not named yet')) await press(tree, 'Camera');
  await run(2000);
  expect(cam()).toBe(2);
  await press(tree, 'Clear everyone not named yet');
  expect(cam()).toBe(0);
  expect(text(tree.toJSON())).toContain('2 people without a name cleared');
  expect(text(tree.toJSON())).toContain('Shivani');
  await press(tree, 'Undo');
  await run(9000);
  expect(cam()).toBe(2);
  expect(mockCleared).toEqual([]);                         // undone: nothing was sent
  await press(tree, 'Clear everyone not named yet');
  await run(9000);
  expect(mockCleared.length).toBe(1);
  expect(text(tree.toJSON())).not.toContain('Not named yet');
  await act(async () => tree.unmount());
  mockUnnamed.length = 0;
});

it('never says it is watching while no picture is being analysed', async () => {   // NOT_WATCHING_V1
  const keep = mockAlerts.splice(0);
  Object.assign(mockFresh, {on: false, online: true});
  let tree: any;
  await act(async () => { tree = renderer.create(<App/>); });
  await run(30000);
  let t = text(tree.toJSON());
  expect(t).toContain('Not watching right now');
  expect(t).not.toContain('Watching. No one in view');
  mockFresh.on = true;
  await run(20000);
  t = text(tree.toJSON());
  expect(t).not.toContain('Not watching right now');
  await act(async () => tree.unmount());
  mockFresh.online = false; mockAlerts.push(...keep);
});
