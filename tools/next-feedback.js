// Home-page feedback (G15 #350), against the local API and database:
//   1. the form sits on the home page and passes axe at 360px;
//   2. an empty message is stopped in the browser and nothing is sent;
//   3. a message with an email is stored exactly once, with the page it came from and no session sent;
//   4. a filled hidden field is answered as received but stored nowhere.
// Usage: DATABASE_URL=... node tools/next-feedback.js http://127.0.0.1:3000
const { execFileSync } = require('node:child_process');
const { chromium } = require('playwright');
const fs = require('node:fs');

const WEB = process.argv[2].replace(/\/$/, '');
const MARK = `e2e-feedback-${Date.now()}`;
const AXE = fs.readFileSync(require.resolve('axe-core/axe.min.js'), 'utf8');
const TAGS = ['wcag2a', 'wcag2aa', 'wcag21a', 'wcag21aa', 'wcag22aa', 'best-practice'];
const problems = [];
const check = (ok, message) => { if (!ok) problems.push(message); };
const psql = statement => execFileSync('psql', [process.env.DATABASE_URL, '-qtAc', statement]).toString().trim();

let browser;
(async () => {
  browser = await chromium.launch();
  const page = await browser.newPage({ viewport: { width: 360, height: 800 } });
  const sent = [];
  page.on('request', request => {
    if (request.method() === 'POST' && request.url().endsWith('/feedback')) sent.push(request);
  });
  await page.goto(`${WEB}/`);
  const form = page.getByRole('region', { name: '意見反應' });
  await form.waitFor();

  // 1. Accessibility of the home page with the form on it.
  await page.addScriptTag({ content: AXE });
  const axe = await page.evaluate(tags => window.axe.run(document, { runOnly: { type: 'tag', values: tags } }), TAGS);
  for (const v of axe.violations) check(false, `axe ${v.id}: ${v.nodes.map(n => n.target.join(' ')).join(', ')}`);

  // 2. Empty message: stopped before any request.
  await form.getByRole('button', { name: '送出意見' }).click();
  await form.getByText('請先寫下你的意見。').waitFor();
  check(sent.length === 0, 'an empty message was sent');

  // 3. A real message with an email.
  await form.getByLabel('你的意見').fill(`${MARK} 表格在手機上被切掉`);
  await form.getByLabel('電子信箱（選填，需要回覆時才填）').fill('reader@example.test');
  const answer = page.waitForResponse(r => r.url().endsWith('/feedback') && r.request().method() === 'POST');
  await form.getByRole('button', { name: '送出意見' }).click();
  check((await answer).status() === 201, 'feedback was not accepted');
  await form.getByText('已收到，謝謝你的意見。').waitFor();
  check(sent.length === 1 && !sent[0].headers().authorization, 'feedback carried a session or was sent twice');
  const row = psql(`select email || '|' || page from app.feedback where message like '${MARK}%'`);
  check(row === 'reader@example.test|/', `stored row was "${row}"`);
  check((await form.getByLabel('你的意見').inputValue()) === '', 'the form was not cleared after sending');

  // 4. A bot filling the hidden field is told it worked, and nothing is stored.
  const bot = await page.evaluate(async api => {
    const response = await fetch(`${api}/feedback`, {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ message: 'bot-trap-e2e', website: 'https://spam.example' }),
    });
    return response.status;
  }, new URL(sent[0].url()).href.replace(/\/feedback$/, ''));
  check(bot === 201, `the hidden-field answer was ${bot}`);
  check(psql("select count(*) from app.feedback where message = 'bot-trap-e2e'") === '0', 'a bot message was stored');

  console.log('feedback: form on the home page, axe at 360px, empty message stopped, message and email stored once');
  console.log('          without a session, hidden field dropped');
  console.log('problems:', problems.length);
  for (const problem of problems) console.log('  -', problem);
  if (problems.length) process.exitCode = 1;
})().catch(error => {
  console.error(error);
  process.exitCode = 1;
}).finally(() => {
  browser?.close();
  try { psql(`delete from app.feedback where message like '${MARK}%'`); } catch { /* database gone */ }
});
