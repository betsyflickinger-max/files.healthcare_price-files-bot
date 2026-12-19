import { due } from './worker.js';
const t = (c, iso, want) => { const got = due(c, new Date(iso)); if (got !== want) { console.log('FAIL', c, iso, got); process.exitCode = 1; } };
t('7,22,37,52 * * * *', '2026-10-13T22:22:00Z', true); t('7,22,37,52 * * * *', '2026-10-13T22:23:00Z', false);
t('*/10 * * * *', '2026-10-13T22:40:00Z', true); t('*/10 * * * *', '2026-10-13T22:41:00Z', false);
t('47 */6 * * *', '2026-10-13T18:47:00Z', true); t('47 */6 * * *', '2026-10-13T19:47:00Z', false);
t('17 * 20-28 * *', '2026-10-21T05:17:00Z', true); t('17 * 20-28 * *', '2026-10-13T05:17:00Z', false);
t('41 7 * * 0', '2026-10-18T07:41:00Z', true); t('41 7 * * 0', '2026-10-19T07:41:00Z', false);
t('11 13 5 * *', '2026-11-05T13:11:00Z', true);
t('23 11 * * *', '2026-12-01T11:23:00Z', true); t('23 11 * * *', '2026-12-01T11:24:00Z', false);
console.log(process.exitCode ? 'failed' : 'all cron tests pass');

// Simulate a whole UTC day without sending a dispatch.
import assert from 'node:assert/strict';
import worker from './worker.js';
const calls = [];
const original = globalThis.fetch;
const print = console.log;
try {
  globalThis.fetch = async url => {
    calls.push(url.split('/').at(-2));
    return {status: 204};
  };
  console.log = () => {};
  for (let minute = 0; minute < 1440; minute++) {
    const work = [];
    const scheduledTime = Date.UTC(2026, 11, 30, 0, minute);
    await worker.scheduled({scheduledTime}, {GH_TOKEN:'test'}, {waitUntil:p => work.push(p)});
    await Promise.all(work);
  }
} finally {
  globalThis.fetch = original;
  console.log = print;
}
const count = wf => calls.filter(f => f === wf).length;
assert.equal(count('site-build.yml'), 0);
assert.equal(count('state-builds.yml'), 24);
assert.equal(count('insurers.yml'), 148);
assert.equal(count('storage-alarm.yml'), 96);
console.log('24-hour dispatch checks passed');
