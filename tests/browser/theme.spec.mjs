import {test, expect} from './fixtures.mjs';

const sections = ['/', '/archive/works', '/archive/files', '/archive/shares', '/archive/account', '/activities'];
const cases = [
  {name:'saved dark', saved:'dark', system:'light', expected:'dark'},
  {name:'saved light', saved:'light', system:'dark', expected:'light'},
  {name:'system dark', saved:null, system:'dark', expected:'dark'},
  {name:'system dark with unavailable storage', saved:null, system:'dark', expected:'dark', blocked:true},
];

for (const scenario of cases) test(`applies ${scenario.name} before each section can paint`, async ({page, serverURL}) => {
  await page.emulateMedia({colorScheme:scenario.system});
  await page.addInitScript(({saved, blocked}) => {
    if (blocked) Object.defineProperty(window, 'localStorage', {get() {throw new DOMException('Storage unavailable', 'SecurityError');}});
    else if (saved) localStorage.setItem('archive-reader-theme', saved);
    else localStorage.removeItem('archive-reader-theme');
  }, scenario);
  for (const path of sections) {
    let release;
    const gate = new Promise(resolve => {release = resolve;});
    const handler = async route => {await gate; await route.continue();};
    await page.route(/\/static\/(app|collections|activities)\.js$/, handler);
    try {
      await page.goto(serverURL + path, {waitUntil:'commit'});
      await page.locator('body').waitFor({state:'attached'});
      await page.waitForFunction(() => [...document.styleSheets].some(sheet => sheet.href?.endsWith('/styles.css') && sheet.cssRules.length));
      expect(await page.locator('html').getAttribute('data-theme'), path + ' before module startup').toBe(scenario.expected);
      expect(await page.locator('html').evaluate(el => getComputedStyle(el).colorScheme)).toBe(scenario.expected);
    } finally {
      release();
      await page.waitForLoadState('domcontentloaded');
      await page.unroute(/\/static\/(app|collections|activities)\.js$/, handler);
    }
    await expect(page.locator('html')).toHaveAttribute('data-theme', scenario.expected);
  }
});

test('keeps a chosen theme while following section links', async ({page, serverURL}) => {
  await page.emulateMedia({colorScheme:'light'});
  await page.goto(serverURL);
  await page.locator('#theme-toggle').click();
  await expect(page.locator('html')).toHaveAttribute('data-theme', 'dark');
  for (const label of ['网站与文档', '文件库', '分享记录', '账号与设置']) {
    await page.getByRole('link', {name:label, exact:true}).click();
    await expect(page.locator('html')).toHaveAttribute('data-theme', 'dark');
    await page.locator('#collection-content[aria-busy="false"]').waitFor();
  }
  await page.locator('#collection-theme').click();
  await expect(page.locator('html')).toHaveAttribute('data-theme', 'light');
  await page.getByRole('link', {name:'聊天归档', exact:true}).click();
  await expect(page.locator('html')).toHaveAttribute('data-theme', 'light');
});
