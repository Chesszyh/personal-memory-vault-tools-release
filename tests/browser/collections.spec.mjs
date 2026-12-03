import {test, expect} from './fixtures.mjs';

test('uses current text after a checkpoint and never substitutes it for an unreadable historical version', async ({page,serverURL}) => {
  await page.route('**/api/archive/work?*', async route => {
    const response = await route.fetch(); const data = await response.json();
    data.current_sequence = 2; data.projection.materialized_search_text = 'Latest projected content';
    if (data.historical) data.document.yjs_state_update = 'invalid';
    await route.fulfill({response,json:data});
  });
  await page.goto(serverURL + '/archive/works?id=page-synthetic');
  await expect(page.locator('.collection-document')).toContainText('Latest projected content');
  const old = await page.getByLabel('文档版本').locator('option').filter({hasText:'版本 0'}).getAttribute('value');
  await page.getByLabel('文档版本').selectOption(old);
  await expect(page.locator('.collection-document')).toContainText('此版本的编辑结构无法读取');
  await expect(page.locator('.collection-document')).not.toContainText('Latest projected content');
});

test('browses website sources and checkpoints without executing archived code', async ({page,serverURL}) => {
  await page.goto(serverURL + '/archive/works');
  await expect(page.locator('.collection-card')).toHaveCount(2);
  await page.getByRole('button', {name:'查看作品'}).click();
  await expect(page.getByRole('heading', {name:'Synthetic website'})).toBeVisible();
  await expect(page.getByRole('link', {name:'下载源码备份'})).toBeVisible();
  await page.getByText('浏览源码', {exact:true}).click();
  await page.getByRole('button', {name:'README.md',exact:true}).click();
  await expect(page.locator('.collection-source-code')).toContainText('Synthetic source');
  await page.getByRole('button', {name:'index.html',exact:true}).click();
  await expect(page.locator('.collection-source-code')).toContainText('<script>');
  expect(await page.evaluate(() => globalThis.__sourceExecuted)).toBeUndefined();
  await page.getByRole('button', {name:'返回网站与文档'}).click();
  await page.getByRole('button', {name:'查看文档'}).click();
  await expect(page.getByRole('heading', {name:'Saved heading'})).toBeVisible();
  await expect(page.locator('.collection-document strong')).toHaveText('document body');
  const old = await page.getByLabel('文档版本').locator('option').filter({hasText:'版本 0'}).getAttribute('value');
  await page.getByLabel('文档版本').selectOption(old);
  await expect(page.locator('.collection-document')).toContainText('checkpoint body');
  await expect(page.locator('.collection-document')).not.toContainText('document body');
  await page.getByText('编辑历史',{exact:true}).click();
  await expect(page.getByText('000000.json',{exact:true})).toBeVisible();
});

test('filters the file catalog, opens metadata and downloads preserved originals', async ({page,serverURL}) => {
  await page.goto(serverURL + '/archive/files');
  await expect(page.locator('.collection-card')).toHaveCount(3);
  await page.getByLabel('文件状态',{exact:true}).selectOption('resolved');
  await page.getByRole('button', {name:'搜索',exact:true}).click();
  await expect(page.locator('.collection-card')).toHaveCount(1);
  await page.getByText('文件详情',{exact:true}).click();
  await expect(page.locator('.collection-fields')).toContainText('file-synthetic-0');
  const pending = page.waitForEvent('download');
  await page.getByRole('link',{name:'下载原件'}).click();
  const download = await pending;
  expect(download.suggestedFilename()).toBe('Synthetic file 0.txt');
  await page.getByRole('button',{name:'清除',exact:true}).click();
  await expect(page.locator('.collection-card')).toHaveCount(3);
  await page.setViewportSize({width:390,height:844});
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true);
  await page.getByText('按日期和项目筛选',{exact:true}).click();
  await page.locator('#file-project').selectOption('g-p-synthetic');
  await page.getByRole('button',{name:'搜索',exact:true}).click();
  await expect(page.locator('.collection-card')).toHaveCount(1);
});

test('shows account settings, associates shares and preserves navigation to conversations', async ({page,serverURL}) => {
  await page.goto(serverURL + '/archive/account');
  await expect(page.locator('#collection-content')).toContainText('fixture@example.invalid');
  await expect(page.locator('#collection-content')).toContainText('synthetic-voice');
  await page.getByText('其他设置',{exact:true}).click();
  await expect(page.locator('#collection-content')).toContainText('unknown_setting');
  await page.getByRole('link',{name:'分享记录',exact:true}).click();
  await expect(page.locator('.collection-card')).toHaveCount(2);
  await page.getByRole('link',{name:'查看原会话'}).click();
  await expect(page.locator('#message-list [data-message-identity-key]').first()).toBeVisible();
  await expect(page.locator('#conversation-summary')).toContainText('1 条分享记录');
  await page.locator('#filter-shared').check();
  await expect(page.locator('#conversation-list .conversation-item')).toHaveCount(1);
  await page.getByRole('tab',{name:'群聊与Dot',exact:true}).click();
  await page.locator('button.conversation-item').click();
  await expect(page.locator('#conversation-title')).toHaveText('dot');
  await page.locator('#drawer-toggle').click();
  await expect(page.locator('#drawer-state')).toContainText('对话详情');
  await expect(page.locator('#drawer-state')).toContainText('自动回复');
  await expect(page.locator('#drawer-state')).toContainText('synthetic-user');
});
