// Upfront bot timer (Cloudflare Worker, Oct 13, 2026). GitHub's free schedule skips runs when GitHub is busy (on Oct 13
// none fired for hours), so this Worker starts each bot workflow at its time instead. It runs every minute, checks the
// table below (times in UTC, same as the workflows' own cron lines) and asks GitHub to start what is due.
// GitHub's own schedules stay in the workflows as a backup; every workflow that matters has a run lock, so a double start waits.
// Oct 29, 2026: every scheduled workflow is now on this table. After the storage alarm switched jobs off (Oct 28) and
// back on (Oct 29), GitHub's own schedule stopped firing for many of them; the shared state page builder missed every
// hourly run for 30 hours. Repo renamed to files.healthcare_price-files-bot (the old name only redirects).
// Secret GH_TOKEN: a fine-grained GitHub token for this repo with "Actions: read and write".
const REPO = 'betsyflickinger-max/files.healthcare_price-files-bot';
const JOBS = [
  ['7,22,37,52 * * * *', 'board-status.yml'],
  ['*/10 * * * *', 'insurers.yml', { dry_run: 'false', fill: 'true' }],          // quick fill: collect results, start waiting files
  ['47 */6 * * *', 'insurers.yml', { dry_run: 'false', scheduled: 'true' }],     // full check for new insurer files
  ['19 */6 * * *', 'inventory-backfill.yml'],
  // site-build.yml is manual only. state-builds.yml already runs the DFW and Texas steps.
  ['41 * * * *', 'state-pages.yml'],
  ['11 * * * *', 'nc-pages.yml'],
  ['17 9 2 * *', 'catalog.yml', { insurer: 'anthem', cmd: 'build' }],
  ['47 9 2 * *', 'catalog.yml', { insurer: 'cigna', cmd: 'build' }],
  ['17 11 2 * *', 'catalog.yml', { insurer: 'uhc', cmd: 'build' }],
  ['17 10 6 * *', 'catalog.yml', { insurer: 'aetna', cmd: 'build' }],   // Aetna posts on the 5th
  ['23 11 * * *', 'catalog.yml', { cmd: 'newer' }],                     // Nov 30: daily 5:23am Central, all five insurers: rebuild a catalog only if the insurer lists a newer month
  ['17 * 20-28 * *', 'hosp-areas.yml'],
  ['17 9 * * *', 'hospitals.yml'],
  ['37 9 * * *', 'names.yml', { max_codes: '20000' }],
  ['53 11 * * *', 'census-report.yml'],
  ['23 13 * * *', 'calculator.yml'],
  ['40 16 * * *', 'dashboard.yml'],
  ['41 7 * * 0', 'find-sites.yml'],
  ['11 13 5 * *', 'plans.yml'],
  ['41 13 * * *', 'index-watch.yml'],                                           // every insurer index + page, daily
  ['51 14 3 * *', 'index-watch.yml', { deep: 'true' }],                        // monthly deep check: every rate file link (receipts)
  ['23 12 7 * *', 'receipts.yml'],                                             // national file receipts, after catalogs + deep check
  ['33 15 * * *', 'ia-backfill.yml'],                                         // daily: send anything archive.org is missing
  // Added Oct 29 (were on GitHub's schedule only):
  ['36 * * * *', 'state-builds.yml'],                                          // shared state Price Finder pages
  ['26 * * * *', 'ct-pages.yml'],
  ['3,23,43 * * * *', 'gha-fleet.yml'],                                        // small insurer files on free GitHub machines
  ['*/10 * * * *', 'request-codes.yml'],
  ['7,22,37,52 * * * *', 'storage-alarm.yml'],
  ['2,17,32,47 * * * *', 'visitors.yml'],
  ['53 */3 * * *', 'r2-cost.yml'],
  ['41 */3 * * *', 'control-watchdog.yml'],
  ['17 11 * * *', 'procedure-pages.yml'],
  ['17 12 * * *', 'pick-coverage.yml'],
  ['17 15 * * *', 'coverage.yml'],
  ['41 10 * * 1', 'file-check.yml'],
  ['23 9 7 * *', 'insurer-search.yml'],
  ['13 8 6 * *', 'web-search.yml', { retry_not_found: 'true' }],             // schedule meant all outstanding + retry
  ['40 9 12 * *', 'more-pages.yml'],
  ['33 14 12 * *', 'packages.yml'],
  ['23 14 1 2,3,8,9 *', 'nsa-idr.yml'],
  ['50 * * * *', 'build-watchdog.yml'],                                      // Nov 3: stuck-build watchdog (board/build_watchdog.py)
];

function part(spec, v, min, max) {
  return spec.split(',').some(p => {
    let [range, step] = p.split('/'); step = step ? +step : 1;
    let lo = min, hi = max;
    if (range !== '*') { const [a, b] = range.split('-'); lo = +a; hi = b === undefined ? (p.includes('/') ? max : +a) : +b; }
    return v >= lo && v <= hi && (v - lo) % step === 0;
  });
}
function due(cron, d) {
  const [mi, h, dom, mo, dow] = cron.split(/\s+/);
  return part(mi, d.getUTCMinutes(), 0, 59) && part(h, d.getUTCHours(), 0, 23) && part(dom, d.getUTCDate(), 1, 31) &&
         part(mo, d.getUTCMonth() + 1, 1, 12) && part(dow, d.getUTCDay(), 0, 6);
}
async function start(env, wf, inputs) {
  if (!env.GH_TOKEN) { console.log('GH_TOKEN not set; would start', wf); return; }
  const r = await fetch(`https://api.github.com/repos/${REPO}/actions/workflows/${wf}/dispatches`, {
    method: 'POST', body: JSON.stringify({ ref: 'main', inputs: inputs || {} }),
    headers: { Authorization: `Bearer ${env.GH_TOKEN}`, Accept: 'application/vnd.github+json', 'User-Agent': 'upfront-bot-timer',
               'X-GitHub-Api-Version': '2022-11-28', 'Content-Type': 'application/json' } });
  console.log(wf, JSON.stringify(inputs || {}), r.status, r.status === 204 ? 'started' : (await r.text()).slice(0, 200));
}
export default {
  async scheduled(event, env, ctx) {
    const d = new Date(event.scheduledTime);
    for (const [cron, wf, inputs] of JOBS) if (due(cron, d)) ctx.waitUntil(start(env, wf, inputs));
  },
  async fetch() { return new Response('upfront bot timer: ok', { headers: { 'content-type': 'text/plain' } }); },
};
export { due };
