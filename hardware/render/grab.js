const { chromium } = require('playwright');
(async () => {
  const b = await chromium.launch({ args: ['--use-gl=angle','--use-angle=swiftshader','--enable-unsafe-swiftshader'] });
  const p = await b.newPage({ viewport: { width: 1600, height: 1100 } });
  p.on('pageerror', e => console.log('ERR', e.message)); p.on('console', m => console.log('LOG', m.text()));
  for (const shot of process.argv.slice(2)) {
    await p.goto(`http://127.0.0.1:8765/render/scene.html?shot=${shot}`);
    await p.waitForFunction(() => window.DONE === true, null, { timeout: 120000 });
    const data = await p.evaluate(() => document.querySelector('canvas').toDataURL('image/png'));
    require('fs').writeFileSync(`${shot}.png`, Buffer.from(data.split(',')[1], 'base64'));
    console.log('saved', shot);
  }
  await b.close();
})();
