module.exports = {
  preset: 'react-native',
  setupFiles: ['./jest.setup.js'],
  fakeTimers: {enableGlobally: true},   // the app keeps timers running; none may fire after a test ends
};
