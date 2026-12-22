// The parts of the iPhone that do not exist in a test. A test file can still replace any of these.
jest.mock('@react-native-async-storage/async-storage', () => ({__esModule: true, default: {
  getItem: async () => null, setItem: async () => {}, removeItem: async () => {}, multiRemove: async () => {}}}));
jest.mock('react-native-image-picker', () => ({launchImageLibrary: jest.fn(), launchCamera: jest.fn()}));
jest.mock('react-native-health', () => ({__esModule: true, default: null}));
jest.mock('axios', () => {
  const no = async () => { throw new Error('Network Error'); };
  const c = {get: no, post: no, delete: no, defaults: {headers: {common: {}}},
    interceptors: {request: {use: () => 0}, response: {use: () => 0}}};
  c.create = () => c;
  return {__esModule: true, default: c};
});
const RN = require('react-native');
RN.AccessibilityInfo.isReduceMotionEnabled = async () => false;
RN.Linking.addEventListener = () => ({remove() {}});
