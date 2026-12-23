/**
 * SETUP_NOBOX_V1, SETUP_ONLINE_V1, SETUP_CODE_V1, MULTI_CAM_V1: setup never sends anyone looking for a box that does
 * not exist, skips Wi-Fi for a box that is online, and lets a camera use a box the home already has.
 */
import React from 'react';
import {it, expect, jest, beforeEach, afterEach} from '@jest/globals';
import renderer, {act} from 'react-test-renderer';

jest.mock('@react-native-async-storage/async-storage', () => ({__esModule: true, default: {
  getItem: async () => null, setItem: async () => {}, removeItem: async () => {}}}));
jest.mock('react-native-image-picker', () => ({launchImageLibrary: jest.fn(), launchCamera: jest.fn()}));
jest.mock('react-native-health', () => ({__esModule: true, default: null}));
const mockNet: any = {relay: {}, posts: [] as [string, any][]};
jest.mock('axios', () => {
  const c: any = {
    get: async (url: string) => {
      if (url.startsWith('http://10.')) throw new Error('Network Error');
      if (url.endsWith('/members')) return {data: {setup_code: url.includes('home01') ? 'AAAA-1111' : 'BBBB-2222'}};
      if (url.endsWith('/relay')) return {data: mockNet.relay};
      return {data: {}};
    },
    post: async (url: string, body: any) => {
      mockNet.posts.push([url.replace('https://gw.test', ''), body]);
      if (url.endsWith('/relay/box')) mockNet.relay = {...mockNet.relay, box: body.box || 'home02', own_box: !body.box, box_online: true, state: null,
        on_box: ['home01', 'home02'], boxes: []};
      return {data: {status: 'ok', box_online: true}};
    },
    defaults: {headers: {common: {}}}, interceptors: {request: {use: () => 0}, response: {use: () => 0}}};
  c.create = () => c;
  return {__esModule: true, default: c};
});
import {AccessibilityInfo, NativeModules} from 'react-native';
(AccessibilityInfo as any).isReduceMotionEnabled = async () => false;
const mockJoin = jest.fn(async () => true);
NativeModules.VIGILHotspot = {join: mockJoin, leave: jest.fn()};
const {BoxSetup} = require('../App');

const text = (t: any): string => t == null ? '' : typeof t === 'string' ? t : Array.isArray(t) ? t.map(text).join('') : text(t.children) + '\n';
const run = async (ms: number) => { for (let i = 0; i < ms; i += 500) await act(async () => { jest.advanceTimersByTime(500); await Promise.resolve(); }); };
const press = async (tree: any, label: string) => {
  const hit = tree.root.findAll((n: any) => typeof n.props.onPress === 'function' &&
    n.findAll((x: any) => x.type === 'Text' && text(x.props.children).trim() === label).length > 0);
  if (!hit.length) throw new Error('no button ' + label);
  await act(async () => { hit[hit.length - 1].props.onPress(); });
  await run(1000);
};
const SITES = [{id: 'home00', name: 'Den', online: false, no_box: true}, {id: 'home01', name: 'Living room', online: true}, {id: 'home02', name: 'Bedroom', online: false}];
const open = async (siteId: string, relay: any, extra: any = {}) => {
  mockNet.relay = relay; mockNet.posts = [];
  let tree: any;
  await act(async () => { tree = renderer.create(<BoxSetup cfg={{gateway: 'https://gw.test', token: 't', email: 'e', sites: SITES, siteId}} onDone={() => {}} onSkip={() => {}} {...extra}/>); });
  await run(1000);
  return tree;
};
const seen = (tree: any) => text(tree.toJSON());
const opened = () => mockNet.posts.filter((p: any) => p[0].endsWith('/open-setup')).length;
beforeEach(() => { jest.useFakeTimers(); mockJoin.mockClear(); });
afterEach(() => { jest.useRealTimers(); });

it('a camera with no box never asks anyone to look for one', async () => {
  const onSwitch = jest.fn();
  const t = await open('home00', {no_box: true, box_online: false}, {onSwitch});
  expect(seen(t)).toContain('Den has no box');
  expect(seen(t)).not.toContain('VIGIL-home00');
  expect(seen(t)).not.toContain('Set up the box and camera');
  await press(t, 'Bedroom');
  expect(onSwitch).toHaveBeenCalledWith('home02');
  await act(async () => t.unmount());
});

it('a box that is online skips Wi-Fi: only the camera is left, and the box is never taken offline', async () => {
  const t = await open('home02', {box: 'home02', own_box: true, box_online: true, state: 'no_camera', wifi: 'LalsT', on_box: ['home02'], boxes: []});
  await press(t, 'Connect the camera');
  await press(t, 'Yes, Tapo shows its picture');
  expect(seen(t)).toContain('BBBB2222');                    // the code fills itself in
  await press(t, 'I set the camera account');
  await press(t, 'Continue');
  expect(seen(t)).toContain('Bringing VIGIL online');
  expect(seen(t)).toContain('Looking on your Wi-Fi');
  expect(opened()).toBe(0);
  expect(mockJoin).not.toHaveBeenCalled();
  await act(async () => t.unmount());
});

it('a camera can use a box the home already has', async () => {
  const t = await open('home02', {box: 'home02', own_box: true, box_online: false, state: null, on_box: ['home02'], boxes: [
    {box: 'home01', name: 'Living room', cameras: 1, online: true, wifi: 'LalsT', ok: true, why: ''},
    {box: 'home05', name: 'Hall', cameras: 4, online: true, ok: false, why: 'It already has 4 cameras.'}]});
  expect(seen(t)).toContain('Use a box you already have');
  expect(seen(t)).toContain('Hall. It already has 4 cameras.');
  await press(t, 'VIGIL-home01');
  expect(mockNet.posts[0]).toEqual(['/auth/site/home02/relay/box', {box: 'home01'}]);
  await press(t, 'Yes, Tapo shows its picture');
  expect(seen(t)).toContain('BBBB2222');                    // this camera's own code, not the box's
  expect(seen(t)).not.toContain('AAAA1111');
  await press(t, 'I set the camera account');
  await press(t, 'Continue');
  expect(seen(t)).toContain('Bringing VIGIL online');
  expect(opened()).toBe(0);
  await act(async () => t.unmount());
});

it('joins the right box with the right code, and never claims it joined', async () => {
  const t = await open('home02', {box: 'home01', own_box: false, box_online: false, on_box: ['home01', 'home02'], boxes: []});
  expect(seen(t)).toContain('Living room');
  await press(t, 'It worked before');
  await press(t, 'Connect');
  expect(mockJoin).toHaveBeenCalledWith('VIGIL-home01', 'AAAA1111');
  expect(seen(t)).toContain('Looking for VIGIL-home01');
  expect(seen(t)).not.toContain('Joined');
  await run(61000);
  expect(seen(t)).toContain('If it does not connect');
  await act(async () => t.unmount());
});

it('works with a cloud that has not been updated yet', async () => {
  const t = await open('home02', {box_online: false, state: null});
  expect(seen(t)).toContain('VIGIL-home02');
  expect(seen(t)).not.toContain('Use a box you already have');
  await act(async () => t.unmount());
});
