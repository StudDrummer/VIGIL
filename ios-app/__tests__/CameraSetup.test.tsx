/**
 * CAMERA_SPOT_V1, FURNITURE_V2: the setup screen says what is wrong with the camera's spot and when it is good, never
 * holds anyone back, and lets people mark any furniture except places where a fall must alert.
 */
import React from 'react';
import {it, expect, jest, beforeEach, afterEach} from '@jest/globals';
import renderer, {act} from 'react-test-renderer';

jest.mock('@react-native-async-storage/async-storage', () => ({__esModule: true, default: {
  getItem: async () => null, setItem: async () => {}, removeItem: async () => {}}}));
jest.mock('react-native-image-picker', () => ({launchImageLibrary: jest.fn(), launchCamera: jest.fn()}));
jest.mock('react-native-health', () => ({__esModule: true, default: null}));
const mockNet: any = {spot: {}, zones: [], posts: [], status: 0, relay: {}, view: 'video', keep: 99};
jest.mock('axios', () => {
  const c: any = {
    get: async (url: string) => {
      if (url.includes('/camera/spot')) { if (mockNet.status) throw (mockNet.status === 404 ? {response: {status: 404}} : new Error('Network Error')); return {data: mockNet.spot}; }
      if (url.includes('/camera/snapshot')) return {data: {frame: 'AAAA', view: mockNet.view}};
      if (url.endsWith('/zones')) return {data: {zones: mockNet.zones}};
      if (url.endsWith('/relay')) return {data: mockNet.relay};
      return {data: {}};
    },
    post: async (url: string, body: any) => { mockNet.posts.push([url, body]); return {data: {status: 'ok', zones: body.zones.slice(0, mockNet.keep)}}; },
    defaults: {headers: {common: {}}}, interceptors: {request: {use: () => 0}, response: {use: () => 0}}};
  c.create = () => c;
  return {__esModule: true, default: c};
});
import {AccessibilityInfo, Alert, TextInput} from 'react-native';
(AccessibilityInfo as any).isReduceMotionEnabled = async () => false;
const {CameraSetup, notFurniture} = require('../App');

const text = (t: any): string => t == null ? '' : typeof t === 'string' ? t : Array.isArray(t) ? t.map(text).join('') : text(t.children) + '\n';
const run = async (ms: number) => { for (let i = 0; i < ms; i += 250) await act(async () => { jest.advanceTimersByTime(250); await Promise.resolve(); await Promise.resolve(); }); };
const button = (tree: any, label: string) => {
  const hit = tree.root.findAll((n: any) => typeof n.props.onPress === 'function' && n.findAll((x: any) => x.type === 'Text' && text(x.props.children).trim() === label).length > 0);
  if (!hit.length) throw new Error('no button ' + label);
  return hit[hit.length - 1];
};
const press = async (tree: any, label: string) => { await act(async () => { button(tree, label).props.onPress(); }); await run(500); };
const seen = (tree: any) => text(tree.toJSON());
const open = async (start: string, onClose: any = () => {}, cfg: any = null) => {
  let tree: any;
  await act(async () => { tree = renderer.create(<CameraSetup serverUrl="http://cam" start={start} cfg={cfg} onClose={onClose}/>); });
  await run(1000);
  return tree;
};
const draw = async (tree: any, x1 = 20, y1 = 20, dx = 120, dy = 60) => {
  const pad = tree.root.findAll((n: any) => n.props.accessibilityLabel === 'Camera picture. Drag to draw a box over furniture.' && typeof n.props.onResponderGrant === 'function')[0];
  const h = (x: number, y: number) => ({touchBank: [{touchActive: true, startPageX: x1, startPageY: y1, startTimeStamp: 1, currentPageX: x, currentPageY: y, currentTimeStamp: 2, previousPageX: x1, previousPageY: y1, previousTimeStamp: 1}],
    numberActiveTouches: 1, indexOfSingleActiveTouch: 0, mostRecentTimeStamp: 2});
  await act(async () => {
    pad.props.onResponderGrant({nativeEvent: {locationX: x1, locationY: y1, touches: [{}]}, touchHistory: h(x1, y1)});
    pad.props.onResponderMove({nativeEvent: {touches: [{}]}, touchHistory: h(x1 + dx, y1 + dy)});
    pad.props.onResponderRelease({nativeEvent: {touches: []}, touchHistory: h(x1 + dx, y1 + dy)});
  });
};
beforeEach(() => { jest.useFakeTimers(); Object.assign(mockNet, {spot: {}, zones: [], posts: [], status: 0, relay: {}, view: 'video', keep: 99}); });
afterEach(() => { jest.useRealTimers(); });

const FIX = {state: 'fix', headline: 'Tilt the camera down a little', detail: 'Feet are below the edge.', progress: 0.5,
  checks: [{id: 'body', title: 'Head to feet in the picture', ok: false, fix: 'Tilt the camera down a little'}, {id: 'walk', title: 'Someone walked through the room', ok: null}]};
const GOOD = {state: 'good', headline: 'This is a good spot', detail: 'Fix the camera in place.', progress: 1, checks: [{id: 'body', title: 'Head to feet in the picture', ok: true}]};

it('says what to change, then that the spot is good, then moves on to furniture', async () => {
  mockNet.spot = FIX;
  const t = await open('spot');
  expect(seen(t)).toContain('Tilt the camera down a little');
  expect(seen(t)).toContain('Checking');
  expect(seen(t)).toContain('Use this spot anyway');     // never holds anyone back
  mockNet.spot = GOOD;
  await run(1000);
  expect(seen(t)).not.toContain('This is a good spot');  // one answer is not enough to change the words
  await run(2000);
  expect(seen(t)).toContain('This is a good spot');
  await press(t, 'Next: mark the furniture');
  expect(seen(t)).toContain('Mark the furniture');
  await act(async () => t.unmount());
});

it('an older camera, a camera that cannot be reached and a weak box each say so', async () => {
  mockNet.status = 404;
  let t = await open('spot');
  expect(seen(t)).toContain('It needs its next update first');
  expect(seen(t)).toContain('about 2 metres');
  await act(async () => t.unmount());
  mockNet.status = 500;
  t = await open('spot'); await run(4000);
  expect(seen(t)).toContain('Cannot reach the camera');
  mockNet.status = 0; mockNet.spot = GOOD; await run(3000);
  expect(seen(t)).toContain('This is a good spot');
  await act(async () => t.unmount());
  mockNet.relay = {signal_dbm: -85};
  t = await open('spot', () => {}, {gateway: 'https://gw', token: 't', siteId: 'home02', sites: []});
  expect(seen(t)).toContain('The box has weak Wi-Fi');
  await act(async () => t.unmount());
});

it('marks furniture with a name of their own, but never the floor', async () => {
  const onClose = jest.fn();
  const t = await open('furniture', onClose);
  await draw(t);
  expect(seen(t)).toContain('Add Bed');
  await press(t, 'Recliner'); await press(t, 'Add Recliner');
  await press(t, 'Something else'); await draw(t, 200, 40, 80, 80);
  await act(async () => t.root.findByType(TextInput).props.onChangeText('Living room rug'));
  expect(seen(t)).toContain('This cannot be marked');
  expect(button(t, 'Add Living room rug').props.disabled).toBe(true);
  await act(async () => t.root.findByType(TextInput).props.onChangeText("Grandpa's futon"));
  await press(t, "Add Grandpa's futon");
  await press(t, 'Save furniture');
  expect(mockNet.posts[0][1].zones.map((z: any) => z.label)).toEqual(['Recliner', "Grandpa's futon"]);
  expect(onClose).toHaveBeenCalled();
  await act(async () => t.unmount());
});

it('a room without furniture is an answer, a big box is warned about, nothing is lost on Close', async () => {
  const onClose = jest.fn();
  let t = await open('furniture', onClose);
  await press(t, 'Nothing to mark in this room');
  expect(mockNet.posts[0][1]).toEqual({zones: [], none: true});
  await act(async () => t.unmount());
  onClose.mockClear();
  t = await open('furniture', onClose);
  await draw(t, 1, 1, 2000, 2000);
  expect(seen(t)).toContain('This box is very big');
  await press(t, 'Add Bed');
  const ask = jest.spyOn(Alert, 'alert').mockImplementation(() => {});
  await press(t, 'Close');
  expect(ask).toHaveBeenCalled(); expect(onClose).not.toHaveBeenCalled();
  mockNet.keep = 0;
  await press(t, 'Save furniture');
  expect(seen(t)).toContain('Only 0 of 1 were saved');
  await act(async () => t.unmount());
});

it('knows furniture from places where a fall must alert', () => {
  for (const n of ['rug', 'Hallway', 'bathroom', 'the floor', 'yoga mat', 'Stairs']) expect(notFurniture(n)).toBe(true);
  for (const n of ['Mattress on the floor', 'Bean bag', 'Floor cushion', 'Dad’s chair', 'Kitchen couch', 'Window seat']) expect(notFurniture(n)).toBe(false);
});
