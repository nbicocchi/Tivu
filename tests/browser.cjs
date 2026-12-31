// Run against a local Tivu populated with a recording, channel and guide.
const assert = require('node:assert/strict');
const { chromium } = require('playwright');

async function main() {
  const browser = await chromium.launch();
  try {
    const page = await browser.newPage();
    const errors = [];
    page.on('pageerror', (error) => errors.push(error.message));
    await page.goto(process.env.TIVU_TEST_URL || 'http://127.0.0.1:17864');
    const poster = page.locator('#home-browser .poster-btn[data-action="play"]').first();
    await poster.waitFor();
    assert.equal(await page.locator('#home-browser .details-toggle').count(), 0);
    const cardM3u = page.locator('#home-browser .card-m3u').first();
    await cardM3u.waitFor();
    assert.match(await cardM3u.getAttribute('href'), /^\/api\/media\/.+\/playlist$/);
    await page.locator('#home-browser .poster-reroll-btn').first().waitFor();

    await page.locator('#recording-toggle').waitFor();
    assert.equal(await page.locator('#recording-toggle').getAttribute('aria-pressed'), 'false');
    await page.locator('#recording-toggle').click();
    const pauseConfirm = page.locator('#pause-confirm');
    await pauseConfirm.waitFor();
    assert.equal(await page.locator('#recording-toggle').getAttribute('aria-pressed'), 'false');
    await pauseConfirm.getByRole('button', { name: 'Cancel' }).click();
    await pauseConfirm.waitFor({ state: 'hidden' });
    assert.equal(await page.locator('#recording-toggle').getAttribute('aria-pressed'), 'false');

    const status = await page.request.get(new URL('/api/status', page.url()).href);
    const { version } = await status.json();
    const badge = page.locator('#wordmark #app-version');
    await badge.waitFor({ timeout: 5000 });
    assert.equal(await badge.textContent(), `v${version}`);

    assert.equal(await page.locator('#open-live').count(), 0);
    const rows = page.locator('#home-browser .media-row');
    await rows.last().waitFor();
    assert.equal(await rows.last().getAttribute('data-row'), 'live');
    const posterHeight = await page.locator('#home-browser .poster-frame').first().evaluate(
      (element) => element.getBoundingClientRect().height,
    );
    const channelHeight = await page.locator('#home-browser [data-row="live"] .channel-logo-wrap')
      .first().evaluate((element) => element.getBoundingClientRect().height);
    assert.ok(Math.abs(posterHeight - channelHeight) <= 1,
      `Live TV boxes ${channelHeight}px vs posters ${posterHeight}px`);
    assert.equal(await page.locator('#home-browser .channel-card').count(), 2);
    await page.locator('#home-browser [data-row="live"] .row-title-btn').click();
    const live = page.locator('#view-live');
    await live.waitFor();
    const channels = live.locator('.channel-card');
    await channels.first().waitFor();
    assert.equal(await channels.count(), 3);
    assert.equal(await live.locator('.channel-card.is-disabled').count(), 1);
    assert.equal(await live.locator('.channel-card.is-disabled a').count(), 0);
    const channelSearch = live.getByRole('searchbox', { name: 'Search channels' });
    await channelSearch.fill('tele');
    assert.equal(await channels.count(), 1);
    await live.getByLabel('Country', { exact: true }).selectOption('IT');
    assert.equal(await channels.count(), 0);
    await live.getByRole('button', { name: 'Clear filters' }).click();
    assert.equal(await channels.count(), 3);
    const channel = live.getByRole('link', { name: /Download M3U playlist for Fixture TV/ });
    await channel.hover();
    const logo = await channel.locator('img').evaluate((image) => {
      const style = getComputedStyle(image);
      return {
        fit: style.objectFit,
        inset: image.clientWidth < image.parentElement.clientWidth
          && image.clientHeight < image.parentElement.clientHeight,
        zoom: style.transform !== 'none',
      };
    });
    assert.deepEqual(logo, { fit: 'contain', inset: true, zoom: false });

    const download = page.waitForEvent('download');
    await channel.click();
    assert.match((await download).suggestedFilename(), /\.m3u$/);
    assert.equal(await page.getByRole('dialog').count(), 0);
    const disabledCard = live.locator('.channel-card.is-disabled');
    await disabledCard.getByRole('button', { name: 'Enable Off Air' }).click();
    await live.getByRole('button', { name: 'Disable Off Air' }).waitFor();
    await page.locator('#wordmark').click();

    await poster.click();
    await page.locator('#player-video[src]').waitFor();
    await page.locator('#player-back').click();
    const search = page.locator('#library-search');
    await search.fill('Sea Stories 0');
    await page.locator('#search-results .card').waitFor();
    assert.equal(await page.locator('#search-results .card').count(), 1);
    await search.press('Escape');
    await poster.waitFor();
    const star = page.locator('#home-browser .favorite-btn[data-id="m-0"]').first();
    if (await star.getAttribute('aria-pressed') === 'true') {
      await star.click();
      await page.locator('#home-browser [data-kind="favorites"]').first().waitFor({ state: 'hidden' });
    }
    await star.click();
    await page.locator('#home-browser [data-kind="favorites"]').first().waitFor();
    await page.locator('#home-browser [data-kind="favorites"]').first().click();
    await page.locator('#collection-grid .card').waitFor();
    assert.equal(await page.locator('#collection-grid .details-toggle').count(), 0);

    await page.locator('#open-activity').click();
    const recordingJob = page.locator('[data-job-id="recording-fixture"]');
    await recordingJob.waitFor();
    await recordingJob.locator('[data-action="activity-stop-ask"]').click();
    const stopEncode = recordingJob.locator('[data-action="activity-finish-confirm"]');
    assert.equal(await stopEncode.textContent(), 'Stop & encode');
    await recordingJob.locator('[data-action="activity-stop-cancel"]').click();
    await page.locator('#wordmark').click();
    await page.locator('#open-settings').click();
    await page.locator('#view-settings').waitFor();
    assert.equal(await page.locator('#view-settings #tmdb-enabled').count(), 0);
    assert.equal(await page.locator('#view-settings #tmdb-credential').count(), 0);
    assert.equal(await page.locator('#view-settings #metadata-language').count(), 0);
    assert.equal(await page.locator('#view-settings #exploration').count(), 0);
    assert.equal(await page.locator('#view-settings #settings-advanced').count(), 0);
    assert.equal(await page.locator('#view-settings #encoder').count(), 0);
    assert.equal(await page.locator('#view-settings #service-status').count(), 1);
    await page.locator('#wordmark').click();

    for (const width of [320, 390, 768, 1440]) {
      await page.setViewportSize({ width, height: 900 });
      for (const colorScheme of ['light', 'dark']) {
        await page.emulateMedia({ colorScheme });
        for (const [button, view] of [
          ['wordmark', 'library'], ['open-guide', 'guide'],
          ['open-activity', 'activity'], ['open-settings', 'settings'],
        ]) {
          await page.locator(`#${button}`).click();
          await page.locator(`#view-${view}`).waitFor();
          assert.ok(await page.evaluate(() =>
            document.documentElement.scrollWidth <= window.innerWidth),
          `${view} overflows at ${width}px in ${colorScheme}`);
        }
      }
    }

    await page.locator('#open-guide').click();
    const more = page.locator('#guide-more');
    await more.waitFor();
    const count = await page.locator('.guide-row').count();
    await more.click();
    await page.waitForFunction((previous) =>
      document.querySelectorAll('.guide-row').length > previous, count);
    const row = page.locator('.guide-row').first();
    await row.locator('[data-action="guide-record-ask"]').click();
    await row.locator('[data-action="guide-record-once"]').click();
    await row.locator('[data-action="guide-cancel"]').click();
    await row.locator('[data-action="guide-record-ask"]').waitFor();
    assert.deepEqual(errors, []);
  } finally {
    await browser.close();
  }
}

main().catch((error) => {
  console.error(error);
  process.exitCode = 1;
});
