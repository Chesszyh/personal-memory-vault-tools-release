import {test, expect} from './fixtures.mjs';

test('uses email and date labels consistently and keeps reading free of explanatory notes', async ({page, serverURL}) => {
  await page.route('**/api/conversations/**', async route => {
    const response = await route.fetch(); const data = await response.json();
    for (const node of data.conversation.current_branch) {
      if (node.message?.role === 'assistant') node.message.name = '';
    }
    await route.fulfill({response,json:data});
  });
  await page.goto(serverURL);
  await page.locator('button.conversation-item').first().click();
  await expect(page.locator('.role-assistant .message-meta strong').first()).toHaveText('ChatGPT');
  await expect(page.locator('.message-current')).toHaveCount(0);
  await expect(page.locator('.sidebar-footer > p')).toHaveCount(0);
  await expect(page.locator('#sidebar')).not.toContainText('按会话保留最后观察版本');
  const select = page.locator('#archive-scope');
  for (const value of ['account:fixture', 'all']) {
    await select.selectOption(value);
    const label = await select.locator('option:checked').innerText();
    await expect(page.locator('#snapshot-summary-title')).toHaveText(label);
    await expect(page.locator('#snapshot-summary-title')).not.toContainText('fixture-newer');
    await expect(page.locator('#snapshot-summary-title')).not.toContainText('fixture-older');
  }
  await expect(select.locator('option')).toHaveCount(2);
  await expect(page.locator('#archive-provider option:checked')).toHaveText('ChatGPT');
  await page.locator('#drawer-toggle').click();
  await expect(page.locator('#drawer-state')).not.toContainText('来源链可回溯');
  await page.locator('#show-snapshots').click();
  await expect(page.locator('#drawer-state')).not.toContainText('快照语义');
  await expect(page.locator('.snapshot-card header').first()).toContainText('2026-08-01 · fixture@example.invalid');
  const history = page.locator('#drawer-state details').filter({hasText: '历史快照'});
  await expect(history.locator('.snapshot-card')).toBeHidden();
  await history.locator('summary').click();
  await expect(history.locator('.snapshot-card')).toBeVisible();
  await page.locator('#close-drawer').click();
  await page.getByRole('link', {name:'网站与文档',exact:true}).click();
  await expect(page.locator('#collection-snapshot option:checked')).toHaveText('2026-08-01 · fixture@example.invalid');
});


test('keeps accounts and snapshot history inside the selected provider', async ({page, serverURL}) => {
  await page.route('**/api/snapshots?*', async route => {
    const response = await route.fetch();
    const data = await response.json();
    const snapshot = data.items[0];
    const deepseek = {provider: 'deepseek', kind: 'deepseek_export', source_key: 'deepseek_export:primary',
      identity_scope: 'primary', account_email: 'deepseek@example.invalid'};
    data.items.unshift({...snapshot, id: 4, source: deepseek});
    data.items.push({...snapshot, id: 3, source: {...deepseek, source_key: 'deepseek_export:legacy',
      identity_scope: 'legacy', account_email: null}});
    data.account_sources = {'deepseek_export:legacy': 'deepseek_export:primary'};
    await route.fulfill({response, json: data});
  });
  await page.goto(serverURL);
  const provider = page.locator('#archive-provider');
  const accounts = page.locator('#archive-scope');
  await expect(provider.locator('option:checked')).toHaveText('ChatGPT');
  await expect(accounts.locator('option')).toHaveText(['全部账号', 'fixture@example.invalid']);
  await expect(page.getByRole('tablist', {name:'ChatGPT 对话类型'}).getByRole('tab', {name:'群聊与Dot'})).toBeVisible();
  const requested = page.waitForRequest(r => r.url().includes('/api/library?')
    && new URL(r.url()).searchParams.get('provider') === 'deepseek');
  await provider.selectOption('deepseek');
  expect(new URL((await requested).url()).searchParams.get('latest')).toBe('1');
  await expect(accounts.locator('option')).toHaveText(['全部账号', 'deepseek@example.invalid']);
  await expect(page.getByRole('tab', {name:'群聊与Dot'})).toHaveCount(0);
  await page.locator('#open-snapshots').click();
  const drawer = page.locator('#drawer-state');
  await expect(drawer.locator('.snapshot-card:visible')).toHaveCount(1);
  await expect(drawer).not.toContainText('fixture@example.invalid');
});
