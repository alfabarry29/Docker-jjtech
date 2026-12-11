const assert = require('node:assert/strict');
const { mkdir } = require('node:fs/promises');
const { chromium } = require('playwright');

const voteUrl = process.env.VOTE_URL || 'http://vote/';
const resultUrl = process.env.RESULT_URL || 'http://result/';
const timeout = 20_000;

async function submit(page, option) {
  const response = page.waitForResponse(res => res.request().method() === 'POST', { timeout });
  await page.locator('#' + option).click();
  assert.equal((await response).status(), 200);
}

async function display(page, votes, a, b) {
  const total = votes === 0 ? 'No votes yet' : votes === 1 ? '1 vote' : votes + ' votes';
  await page.waitForFunction(({ total, a, b }) =>
    document.querySelector('#result').textContent === total &&
    document.querySelector('#score-a').textContent === a &&
    document.querySelector('#score-b').textContent === b &&
    getComputedStyle(document.body).opacity === '1',
  { total, a: a.toFixed(1) + '%', b: b.toFixed(1) + '%' }, { timeout });
}

async function main() {
  const browser = await chromium.launch({ executablePath: process.env.PLAYWRIGHT_CHROMIUM_EXECUTABLE });
  try {
    const result = await browser.newPage({ locale: 'en-US' });
    result.setDefaultTimeout(timeout);
    assert.equal((await result.goto(resultUrl)).status(), 200);
    assert.equal((await result.request.get(new URL('/healthz', resultUrl).href)).status(), 200);
    if (process.env.EXPECT_SEEDED === '1') {
      await display(result, Number(process.env.EXPECT_SEEDED_TOTAL || 3000), 67, 33);
    } else {
      await display(result, 0, 50, 50);
      const first = await browser.newPage();
      assert.equal((await first.goto(voteUrl)).status(), 200);
      await submit(first, 'b');
      await display(result, 1, 0, 100);
      const voter = (await first.context().cookies()).find(cookie => cookie.name === 'voter_id').value;
      await submit(first, 'a');
      await display(result, 1, 100, 0);
      assert.equal((await first.context().cookies()).find(cookie => cookie.name === 'voter_id').value, voter);
      const next = await browser.newPage();
      assert.equal((await next.goto(voteUrl)).status(), 200);
      await submit(next, 'b');
      await display(result, 2, 50, 50);
      assert.notEqual((await next.context().cookies()).find(cookie => cookie.name === 'voter_id').value, voter);
      await Promise.all(['a', 'b', 'a', 'b'].map(async option => {
        const page = await browser.newPage();
        try {
          assert.equal((await page.goto(voteUrl)).status(), 200);
          await submit(page, option);
        } finally {
          await page.close();
        }
      }));
      await display(result, 6, 50, 50);
    }
    if (process.env.BROWSER_ARTIFACT_DIR) {
      const path = process.env.BROWSER_ARTIFACT_DIR;
      await mkdir(path, { recursive: true });
      await result.screenshot({ path: path + '/result.png' });
      const vote = await browser.newPage();
      await vote.goto(voteUrl);
      await vote.screenshot({ path: path + '/vote.png' });
    }
    console.log(JSON.stringify({
      status: 'PASS', chromium: browser.version(), architecture: process.arch,
      scenario: process.env.EXPECT_SEEDED === '1' ? 'seeded totals' : 'zero, options, session update, concurrency and DNS'
    }));
  } finally {
    await browser.close();
  }
}

main().catch(error => {
  console.error(error.message);
  process.exitCode = 1;
});
