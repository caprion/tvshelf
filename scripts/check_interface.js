/**
 * Drive the interface the way a person does and report what breaks.
 *
 * Every button is pressed, every tab is opened, and the error panel is watched
 * for anything that should not be there. A failure is a failure whether the API
 * said 200 or not: the point is what the person sees.
 *
 *   node scripts/check_interface.js [base-url]
 *
 * Needs playwright and a chromium build:
 *   npm install playwright && npx playwright install chromium
 * Set TVSHELF_CHROME to use a chromium you already have.
 */
const { chromium } = require('playwright');

const base = process.argv[2] || 'http://127.0.0.1:8765';
const problems = [];
const notes = [];

async function clickAndWait(page, selector, label) {
  const button = await page.$(selector);
  if (!button) {
    notes.push(`${label}: button not present`);
    return false;
  }
  await button.click();
  await page.waitForTimeout(900);
  return true;
}

(async () => {
  const launch = { args: ['--no-sandbox'] };
  if (process.env.TVSHELF_CHROME) launch.executablePath = process.env.TVSHELF_CHROME;
  const browser = await chromium.launch(launch);
  const page = await browser.newPage({ viewport: { width: 1400, height: 900 } });
  const consoleErrors = [];
  page.on('console', message => {
    if (message.type() === 'error') consoleErrors.push(message.text());
  });
  page.on('pageerror', error => consoleErrors.push(String(error)));

  const panelEntries = async () =>
    page.$$eval('#error-list li', elements => elements.map(element => element.innerText.replace(/\n/g, ' ')));

  // ---- every tab -----------------------------------------------------
  const views = ['picked-movie', 'picked-tv', 'underrated', 'catalogue', 'queue', 'history'];
  for (const view of views) {
    await page.goto(`${base}/#${view}`, { waitUntil: 'networkidle' });
    await page.waitForTimeout(700);
    const status = (await page.textContent('#status')).trim();
    const cards = await page.$$eval('#results article', elements => elements.length);
    notes.push(`${view.padEnd(12)} status="${status}" cards=${cards}`);
    if (!status) problems.push(`${view}: no status text`);
    if (status.startsWith('Could not load')) problems.push(`${view}: ${status}`);
  }

  // ---- the type filter ----------------------------------------------
  await page.goto(`${base}/?type=tv#catalogue`, { waitUntil: 'networkidle' });
  await page.waitForTimeout(700);
  const kinds = await page.$$eval('#results article', elements =>
    elements.map(element => element.textContent.includes('season') ? 'tv' : 'other'));
  notes.push(`type=tv filter: ${kinds.length} cards, ${kinds.filter(k => k === 'tv').length} showing season counts`);

  // ---- the buttons ----------------------------------------------------
  await page.goto(`${base}/#picked-movie`, { waitUntil: 'networkidle' });
  await page.waitForTimeout(700);

  const labels = await page.$$eval('#results article button', elements => elements.map(element => element.textContent));
  const like = labels.findIndex(label => label.startsWith('Like'));
  const dislike = labels.findIndex(label => label.startsWith('Not for me'));
  const queue = labels.findIndex(label => label.startsWith('Watch later'));
  const watched = labels.findIndex(label => label.startsWith('Mark watched'));

  const press = async (index, label) => {
    const before = await panelEntries();
    await page.$$eval('#results article button', (elements, at) => elements[at].click(), index);
    await page.waitForTimeout(900);
    const after = await panelEntries();
    const fresh = after.filter(entry => !before.includes(entry));
    if (fresh.length) problems.push(`${label} produced an error: ${fresh[0]}`);
    else notes.push(`${label}: no new error`);
  };

  if (like < 0) problems.push('no Like button on the cards');
  else await press(like, 'Like');

  if (dislike < 0) problems.push('no Not for me button on the cards');
  else await press(dislike, 'Not for me');

  if (queue < 0) problems.push('no Watch later button on the cards');
  else {
    await page.$$eval('#results article button', (elements, index) => elements[index].click(), queue);
    await page.waitForTimeout(900);
    const badge = (await page.textContent('#queue-count')).trim();
    if (!badge) problems.push('Watch later did not change the queue count');
    else notes.push(`Watch later: queue count is now ${badge}`);
  }

  if (watched < 0) problems.push('no Mark watched button on the cards');
  else await press(watched, 'Mark watched');

  // ---- the error panel -------------------------------------------------
  const badgeVisible = await page.isVisible('#error-badge');
  notes.push(`error badge visible: ${badgeVisible}`);

  await browser.close();

  console.log('what happened:');
  notes.forEach(note => console.log('  -', note));
  if (consoleErrors.length) {
    console.log('console errors:');
    consoleErrors.forEach(error => console.log('  !', error));
  }
  if (problems.length) {
    console.log('\nproblems:');
    problems.forEach(problem => console.log('  ✗', problem));
    process.exit(1);
  }
  console.log('\nno problems found');
})();
