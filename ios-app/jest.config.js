module.exports = {
  preset: 'react-native',
  setupFiles: ['./jest.setup.js'],
  fakeTimers: {enableGlobally: true},   // the app keeps timers running; none may fire after a test ends
  testTimeout: 60000,   // GitHub's test machines are several times slower than a Mac; a slow run is not a failure
};
