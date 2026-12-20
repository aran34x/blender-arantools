// Renders every SVG in this folder to ../<name>.png (64 x 64, transparent)
// and writes a contact sheet to the path given as the first argument.
const { chromium } = require('playwright');
const fs = require('fs'), path = require('path');
(async () => {
  const dir = __dirname, out = path.join(dir, '..');
  const names = fs.readdirSync(dir).filter(f => f.endsWith('.svg')).map(f => f.slice(0, -4)).sort();
  const browser = await chromium.launch();
  const page = await browser.newPage({ viewport: { width: 64, height: 64 }, deviceScaleFactor: 1 });
  for (const n of names) {
    const svg = fs.readFileSync(path.join(dir, n + '.svg'), 'utf8');
    await page.setContent(`<body style="margin:0;background:transparent">${svg}</body>`);
    await page.screenshot({ path: path.join(out, n + '.png'), omitBackground: true, clip: { x: 0, y: 0, width: 64, height: 64 } });
  }
  if (process.argv[2]) {
    const cells = names.map(n => { const s = fs.readFileSync(path.join(dir, n + '.svg'), 'utf8');
      return `<div style="display:inline-block;margin:6px;text-align:center;font:11px sans-serif;color:#ccc;width:96px"><div style="background:#545454;border-radius:4px;padding:6px;display:flex;gap:10px;align-items:center;justify-content:center"><div style="width:64px;height:64px">${s}</div><div style="width:20px;height:20px">${s.replace('width="64" height="64"', 'width="20" height="20"')}</div></div>${n}</div>`; }).join('');
    await page.setViewportSize({ width: 1140, height: 1040 });
    await page.setContent(`<body style="margin:0;background:#303030">${cells}</body>`);
    await page.screenshot({ path: process.argv[2] });
  }
  await browser.close();
})();
