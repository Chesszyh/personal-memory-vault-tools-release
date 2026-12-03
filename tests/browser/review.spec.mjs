import {test, expect} from './fixtures.mjs';

test.use({serverScript:'tests/browser/serve_review.py'});

test.afterEach(async ({request, serverURL}) => {
  const response=await request.get(serverURL+'/api/candidates?status=pending,confirmed,rejected');
  const payload=await response.json();
  await request.post(serverURL+'/api/decisions', {data:{candidate_ids:payload.items.map(item=>item.candidate_id),status:'pending'}});
});

test('review shortcuts preserve modified keys and confirm only on the plain shortcut', async ({page, serverURL}) => {
  const writes=[];
  page.on('request', request=>{if(request.method()==='POST')writes.push(request.url());});
  await page.goto(serverURL);
  await page.locator('.candidate-card').first().waitFor();
  await page.keyboard.press('j');
  await page.locator('#lifecycle-controls form').first().waitFor();
  await page.keyboard.press('Meta+c');
  await page.keyboard.press('Control+c');
  await page.keyboard.press('Alt+r');
  await page.keyboard.press('/');
  await expect(page.locator('#search-input')).toBeFocused();
  await page.keyboard.press('Escape');
  await page.keyboard.press('e');
  await expect(page.locator('#statement-editor')).toBeFocused();
  await page.keyboard.type('crpx');
  expect(writes).toEqual([]);
  await page.keyboard.press('Escape');
  await Promise.all([
    page.waitForResponse(response=>response.url().endsWith('/api/decisions') && response.ok()),
    page.keyboard.press('c'),
  ]);
  await expect(page.locator('.candidate-card')).toHaveCount(0);
  await page.getByRole('button', {name:/已确认 1/}).click();
  await expect(page.locator('.candidate-card')).toHaveCount(1);
});

test('replacement shortcuts fill the target and require an effective date before sending', async ({page, serverURL}) => {
  await page.goto(serverURL);
  await page.locator('.candidate-card').first().click();
  await page.locator('#lifecycle-controls form').first().waitFor();
  const sent=[];
  await page.route('**/api/relations', route=>{
    sent.push(route.request().postDataJSON());
    return route.fulfill({json:{ok:true}});
  });
  await page.evaluate(()=>window.relateCandidate('memc_synthetic_target','supersedes'));
  await expect(page.getByLabel('另一条候选 ID')).toHaveValue('memc_synthetic_target');
  const effective=page.getByLabel('替代生效日期（替代时必填）');
  await expect(effective).toBeFocused();
  await page.getByRole('button',{name:'由该候选替代本条',exact:true}).click();
  expect(sent).toEqual([]);
  await effective.fill('2026-10-29');
  await Promise.all([
    page.waitForRequest(request=>request.url().endsWith('/api/relations')),
    page.getByRole('button',{name:'由该候选替代本条',exact:true}).click(),
  ]);
  expect(sent[0]).toMatchObject({other_id:'memc_synthetic_target',relation:'supersedes',effective_from:'2026-10-29'});
});

test('automatic memory can be corrected, paused, and restored without candidate review', async ({page, serverURL}) => {
  await page.goto(serverURL);
  await page.getByRole('button', {name:'自动记忆', exact:true}).click();
  const dialog = page.getByRole('dialog', {name:'自动记忆'});
  await expect(dialog.getByText('回答风格偏好为直接简明。')).toBeVisible();
  await expect(dialog.getByRole('link', {name:/中文归档/})).toHaveAttribute('href', /\?source=\d+$/);
  await dialog.getByText('修改记忆', {exact:true}).click();
  await dialog.getByLabel('记忆表述').fill('回答时请先举例。');
  await dialog.getByRole('button', {name:'保存纠正'}).click();
  await expect(dialog.getByText('回答时请先举例。')).toBeVisible();
  await dialog.getByText('修改记忆', {exact:true}).click();
  await dialog.getByRole('button', {name:'停用记忆'}).click();
  await expect(dialog.getByText('未找到记忆')).toBeVisible();
  await dialog.getByLabel('显示历史和停用记忆').check();
  await expect(dialog.getByText(/已停用/)).toBeVisible();
  await dialog.getByText('修改记忆', {exact:true}).click();
  await dialog.getByRole('button', {name:'恢复自动记忆'}).click();
  await expect(dialog.getByText('回答风格偏好为直接简明。')).toBeVisible();
  await page.keyboard.press('Escape');
  await expect(dialog).not.toBeVisible();
  await expect(page.locator('.candidate-card')).toHaveCount(1);
});
