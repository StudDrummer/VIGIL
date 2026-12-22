/**
 * HOMES_V1 on screen: the real App rendered with two homes signed in. The home and its rooms show, an alert
 * says its room and is answered on that room's camera, and a room that goes silent keeps its open fall.
 */
import React from 'react';
import {it, expect, jest, beforeEach, afterEach} from '@jest/globals';
import renderer, {act} from 'react-test-renderer';

const store: Record<string, string> = {};
jest.mock('@react-native-async-storage/async-storage', () => ({__esModule: true, default: {
  getItem: async (k: string) => (k in mockStore() ? mockStore()[k] : null),
  setItem: async (k: string, v: string) => { mockStore()[k] = v; },
  removeItem: async (k: string) => { delete mockStore()[k]; },
}}));
const mockStore = () => store;
jest.mock('react-native-image-picker', () => ({launchImageLibrary: jest.fn(), launchCamera: jest.fn()}));
jest.mock('react-native-health', () => ({__esModule: true, default: null}));

const calls: string[] = [];
const mockNet = {silent: false, loose: false};
const fall = {id: 7, alert_type: 'fall', detected_at: new Date().toISOString(), payload: {}, seen: 0,
  site_id: 'home02', room: 'Kitchen', key: 'home02:7'};
const SITES = [
  {id: 'home01', name: 'Living room', home: 'Lals Home', online: true},
  {id: 'home02', name: 'Kitchen', home: 'lals home', online: true},
  {id: 'home03', name: 'Bedroom', home: 'Nani flat', online: true},
];
const mockSites = () => SITES.map(x => ({...x, home: mockNet.loose ? '' : x.home}));
const mockReply = (method: string, url: string): any => {
  calls.push(`${method} ${url}`);
  if (url.endsWith('/auth/me')) return {sites: mockSites(), user: {}};
  if (url.includes('/auth/home/') && url.endsWith('/alerts')) return {status: 'ok', home: 'Lals Home',
    alerts: mockNet.silent ? [] : [fall],
    rooms: [{id: 'home01', name: 'Living room', ok: true}, {id: 'home02', name: 'Kitchen', ok: !mockNet.silent}]};
  if (url.includes('/auth/home/') && url.endsWith('/people')) return {people: [
    {name: 'Shivani', is_resident: true, last_seen_at: new Date().toISOString(), last_room: 'Kitchen', last_site_id: 'home02'},
    {name: 'Dad', is_resident: false, last_seen_at: null, last_room: null, last_site_id: null}]};
  if (url.endsWith('/overview')) return {rooms: mockSites().map(s => ({...s, unseen: 0, unseen_falls: 0, person_present: false}))};
  if (url.endsWith('/members')) return {my_role: 'owner', members: []};
  if (url.endsWith('/health')) return {status: 'ok'};
  if (url.endsWith('/persons')) return [{id: url.includes('home01') ? 'a1' : 'b7', name: 'Shivani', is_resident: 1}];
  if (url.endsWith('/rooms') || url.endsWith('/persons/alerts')) return [];
  return {};
};
jest.mock('axios', () => {
  const f = (m: string) => async (url: string) => ({status: 200, data: mockReply(m, url)});
  const c: any = {get: f('GET'), post: f('POST'), delete: f('DELETE'), defaults: {headers: {common: {}}},
    interceptors: {request: {use: () => 0}, response: {use: () => 0}}};
  c.create = () => c;
  return {__esModule: true, default: c};
});

import {AccessibilityInfo} from 'react-native';
(AccessibilityInfo as any).isReduceMotionEnabled = async () => false;
(globalThis as any).XMLHttpRequest = class { open() {} send() {} abort() {} setRequestHeader() {} };
const App = require('../App').default;   // after the stubs above

const text = (t: any): string => {
  if (t == null) return '';
  if (typeof t === 'string') return t;
  if (Array.isArray(t)) return t.map(text).join('');
  return text(t.children) + '\n';
};
const run = async (ms: number) => { for (let i = 0; i < ms; i += 500) await act(async () => { jest.advanceTimersByTime(500); await Promise.resolve(); }); };
const press = async (tree: any, label: string) => {
  const hit = tree.root.findAll((n: any) => typeof n.props.onPress === 'function' && text(tree.toJSON()) &&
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

it('shows one home, answers an alert on its own camera, and keeps a silent room\'s fall', async () => {
  let tree: any;
  await act(async () => { tree = renderer.create(<App />); });
  await run(12000);
  const today = text(tree.toJSON());
  for (const s of ['Lals Home', '2 rooms', 'Switch home', 'Living room', 'Kitchen', 'Where everyone is', 'Shivani', 'Not seen yet'])
    expect(today).toContain(s);
  expect(today).not.toContain('Bedroom');                         // the other home's room is not mixed in
  expect(calls).toContain('POST https://gw.test/auth/home/home01/sync');
  expect(calls).toContain('GET https://gw.test/auth/home/home01/today?name=Shivani');   // her day over every room

  await press(tree, 'Alerts');
  expect(text(tree.toJSON())).toContain('Kitchen, ');
  mockNet.silent = true;
  await run(12000);
  const quiet = text(tree.toJSON());
  expect(quiet).toContain('Could not reach Kitchen just now');
  expect(quiet).toContain('Fall detected');                      // still there, though its room is silent
  await press(tree, 'I am checking on them');
  expect(calls).toContain('POST https://gw.test/s/home02/alerts/7/ack');
  await act(async () => { tree.unmount(); });
});

it('puts cameras that have no home into one home in one step', async () => {
  mockNet.silent = false;
  mockNet.loose = true;
  const RN = require('react-native');
  RN.ActionSheetIOS.showActionSheetWithOptions = (o: any, cb: any) => cb(o.options.indexOf('Homes and rooms'));
  RN.Alert.prompt = (_t: string, _m: string, buttons: any[]) => { buttons[1].onPress('Lals Home'); };
  store['@vigil_cloud_v1'] = JSON.stringify({gateway: 'https://gw.test', token: 't', email: 'e', siteId: 'home01', sites: mockSites()});
  let tree: any;
  await act(async () => { tree = renderer.create(<App />); });
  await run(6000);
  await press(tree, 'Living room. Choose another home');
  expect(text(tree.toJSON())).toContain('3 cameras are not in a home yet');
  calls.length = 0;
  await press(tree, 'Put all 3 in one home');
  for (const id of ['home01', 'home02', 'home03']) expect(calls).toContain(`POST https://gw.test/auth/site/${id}/settings`);
  await act(async () => { tree.unmount(); });
});

it('asks which home a new camera is in, and lets every setup answer be changed later', async () => {
  mockNet.loose = false;
  SITES[2].home = '';                                              // a third camera, not in a home yet
  const RN = require('react-native');
  const asked: any[] = [];
  RN.Alert.alert = (t: string, _m: string, b: any[]) => { asked.push([t, b]); };
  store['@vigil_cloud_v1'] = JSON.stringify({gateway: 'https://gw.test', token: 't', email: 'e', siteId: 'home01', sites: mockSites()});
  let tree: any;
  await act(async () => { tree = renderer.create(<App />); });
  await run(8000);
  const q = asked.filter(x => x[0] === 'Which home is Bedroom in?');
  expect(q).toHaveLength(1);
  await act(async () => { q[0][1].find((b: any) => b.text === 'Choose a home').onPress(); });
  await run(1000);
  expect(text(tree.toJSON())).toContain('Where is this camera?');
  expect(text(tree.toJSON())).toContain('Lals Home');              // the home they already have is offered
  const field = tree.root.findAll((n: any) => n.props.accessibilityLabel === 'Home name' && n.props.onChangeText)[0];
  await act(async () => { field.props.onChangeText('Lals Home'); });
  expect(text(tree.toJSON())).toContain('Joins Living room, Kitchen in Lals Home');
  calls.length = 0;
  await press(tree, 'Save');
  expect(calls).toContain('POST https://gw.test/auth/site/home03/settings');
  expect(text(tree.toJSON())).not.toContain('Where is this camera?');

  await press(tree, 'Settings');
  await press(tree, 'Camera');
  for (const t of ['Home and room', 'People and their details', 'Who has agreed', 'Privacy and camera details'])
    expect(text(tree.toJSON())).toContain(t);
  await press(tree, 'People and their details');
  expect(text(tree.toJSON())).toContain('Who lives here?');
  await press(tree, 'Done');
  expect(text(tree.toJSON())).not.toContain('Who lives here?');
  await act(async () => { tree.unmount(); });
});
