/**
 * SINGLE_USE_CODE_V1: the card's code is never shared again. Inviting family asks the cloud for a one-time code, says
 * what the person will see, shows invites still waiting, and says plainly what went wrong.
 */
import React from 'react';
import {it, expect, jest, beforeEach, afterEach} from '@jest/globals';
import renderer, {act} from 'react-test-renderer';

jest.mock('@react-native-async-storage/async-storage', () => ({__esModule: true, default: {
  getItem: async () => null, setItem: async () => {}, removeItem: async () => {}}}));
jest.mock('react-native-image-picker', () => ({launchImageLibrary: jest.fn(), launchCamera: jest.fn()}));
jest.mock('react-native-health', () => ({__esModule: true, default: null}));
const mockNet: any = {open: 0, fail: null, posts: [] as [string, any][]};
jest.mock('axios', () => {
  const c: any = {
    get: async () => ({data: {invites: Array(mockNet.open).fill({})}}),
    post: async (url: string, body: any) => {
      mockNet.posts.push([url.replace('https://gw.test', ''), body]);
      if (mockNet.fail) throw mockNet.fail;
      if (url.endsWith('/cancel')) { mockNet.open = 0; return {data: {status: 'ok'}}; }
      mockNet.open += 1;
      return {data: {code: 'WXYZ-2345', rooms: ['Bedroom']}};
    },
    defaults: {headers: {common: {}}}, interceptors: {request: {use: () => 0}, response: {use: () => 0}}};
  c.create = () => c;
  return {__esModule: true, default: c};
});
import {Alert, Share} from 'react-native';
const share = jest.spyOn(Share, 'share').mockResolvedValue({action: 'sharedAction'} as any);
const ask = jest.spyOn(Alert, 'alert').mockImplementation(() => {});
const {InviteFamily} = require('../App');

const text = (t: any): string => t == null ? '' : typeof t === 'string' ? t : Array.isArray(t) ? t.map(text).join('') : text(t.children) + '\n';
const run = async (ms: number) => { for (let i = 0; i < ms; i += 500) await act(async () => { jest.advanceTimersByTime(500); await Promise.resolve(); }); };
const press = async (tree: any, label: RegExp) => {
  const hit = tree.root.findAll((n: any) => typeof n.props.onPress === 'function' &&
    n.findAll((x: any) => x.type === 'Text' && label.test(text(x.props.children))).length > 0);
  if (!hit.length) throw new Error('no button ' + label);
  await act(async () => { hit[hit.length - 1].props.onPress(); });
  await run(1000);
};
const ONE = [{id: 'home01', name: 'Bedroom', home: ''}];
const TWO = [{id: 'home01', name: 'Bedroom', home: 'Nani flat 🏠'}, {id: 'home02', name: 'Kitchen', home: 'nani flat 🏠'}, {id: 'home03', name: 'Den', home: 'Else'}];
const open = async (sites: any) => {
  let tree: any;
  await act(async () => { tree = renderer.create(<InviteFamily cfg={{gateway: 'https://gw.test', token: 't', email: 'e', sites, siteId: 'home01'}}/>); });
  await run(1000);
  return tree;
};
const said = () => (share.mock.calls[0][0] as any).message as string;
beforeEach(() => { jest.useFakeTimers(); share.mockClear(); ask.mockClear(); mockNet.open = 0; mockNet.fail = null; mockNet.posts = []; });
afterEach(() => { jest.useRealTimers(); });

it('shares a one-time code made by the cloud', async () => {
  const tree = await open(ONE);
  expect(text(tree.toJSON())).not.toMatch(/not used yet/);
  await press(tree, /^Invite family$/);
  expect(ask).not.toHaveBeenCalled();
  expect(mockNet.posts).toEqual([['/auth/site/home01/invites', {home: false}]]);
  expect(said()).toMatch(/Bedroom[^]*WXYZ-2345[^]*once/);
  expect(text(tree.toJSON())).toMatch(/1 invite not used yet/);
});

it('asks which rooms when the home has several, and only then', async () => {
  const tree = await open(TWO);
  await press(tree, /^Invite family$/);
  expect(mockNet.posts).toEqual([]);
  const buttons = ask.mock.calls[0][2] as any[];
  expect(buttons.map(b => b.text)).toEqual(['All of Nani flat 🏠', 'Only Bedroom', 'Cancel']);
  await act(async () => { buttons[0].onPress(); });
  await run(1000);
  expect(mockNet.posts[0][1]).toEqual({home: true});
  expect(said()).toMatch(/Nani flat/);
});

it('cancels invites that are waiting', async () => {
  mockNet.open = 2;
  const tree = await open(ONE);
  await press(tree, /2 invites not used yet/);
  expect(mockNet.posts[0][0]).toBe('/auth/site/home01/invites/cancel');
  expect(text(tree.toJSON())).not.toMatch(/not used yet/);
});

it('says why when it did not work, and shares nothing', async () => {
  mockNet.fail = {response: {data: {reason: 'only the owner can invite people'}}};
  const tree = await open(ONE);
  await press(tree, /^Invite family$/);
  expect(text(tree.toJSON())).toMatch(/only the owner can invite people/);
  mockNet.fail = new Error('Network Error');
  await press(tree, /^Invite family$/);
  expect(text(tree.toJSON())).toMatch(/Check the internet connection/);
  expect(share).not.toHaveBeenCalled();
});
