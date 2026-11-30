"""Keep last month's Price Finder page for every area when a new month goes live (Nov 30, 2026).

Betsy (Nov 29, 2026): the site should always show the newest files, and a visitor should be able to click and see the
previous month, on every city and regional page. This is step 1 of 2: the save. Nothing a visitor sees changes yet.

Each area's page is replaced when its new month is published (city_page.py --deploy for every city, state and regional
page; orchestrate.py publish for DFW). Until now the page it replaced was gone. Now, just before the swap, the outgoing
page is copied to storage with a small note of which build folders its prices load from:

  site/prev/<area>/price-finder.html   the page as it was live
  site/prev/<area>/meta.json           {"month", "t" (insurer per-code folder), "h" (hospital per-code folder), "saved", ...}

Rules
- Saved only when the MONTH changes (the build folder's YYYY-MM). A republish inside the same month (hospital catch-up, a
  layout fix) leaves the saved copy alone, so "previous month" never becomes a second copy of this month.
- One month back by default: the same two files are written over each month, so storage stays flat and nothing is deleted
  by this code. KEEP_MONTHS (env PREV_KEEP_MONTHS) above 1 also writes a dated copy, site/prev/<area>/<YYYY-MM>/, that is
  never written over. Betsy chose one month to start (Nov 30, 2026).
- The build folders the saved page points at are not touched here. City and state build folders are never deleted by the
  site jobs; DFW's cleanup (orchestrate.py) already keeps the live build and the one before it.
- Never blocks a publish: any failure prints one line and the publish goes on.

Step 2 (not in this file): one site function that serves site/prev/<area>/ at /<area>/price-finder/previous/, and the
"See <month>" control on every page.
"""
import json
import os
import re
import shutil
import tempfile
import time

KEEP_MONTHS = int(os.environ.get('PREV_KEEP_MONTHS') or 1)
# The map and rating files the live page reads from its own folder. A publish overwrites them, so they are copied aside
# at the same moment as the page (Nov 30, 2026: without them the saved page showed the new month's map and ratings).
SIDE_FILES = ('pf/q/quality.txt', 'pf/g/geo.json', 'basemap.json')
_PREFIX = re.compile(r'const PREFIX = ("(?:[^"\\]|\\.)*");')
_MONTH = re.compile(r'(20\d{2}-(?:0[1-9]|1[0-2]))(?!\d)')


def month_of(prefix):
    """The month in a build folder name: 'site/every-tx/abilene/tx-2026-10-metros/' -> '2026-10'; '' if none.
    The last one in the path wins (hospital folders can carry an older reference date earlier in the path)."""
    m = _MONTH.findall(prefix or '')
    return m[-1] if m else ''


def prefix_in(js_path):
    """The storage folder a deployed per-code function reads from (the PREFIX line city_page.py writes), or ''."""
    try:
        m = _PREFIX.search(open(js_path, encoding='utf-8').read())
        return json.loads(m.group(1)) if m else ''
    except Exception:
        return ''


def outgoing(deploy_dir, slug):
    """What is live for this area right now, read from the unpacked site before the new page is copied in:
    (page path, insurer folder, hospital folder). Any of them '' when the area has not been published before."""
    base = f'{deploy_dir}/functions/{slug}/price-finder/pf'
    page = f'{deploy_dir}/site/{slug}/price-finder/index.html'
    return (page if os.path.isfile(page) else ''), prefix_in(f'{base}/t/[code].js'), prefix_in(f'{base}/h/[code].js')


def should_save(old_t, new_t):
    """Only when the month changes, and only forward (a rollback to an older build must not save the newer page as 'previous')."""
    a, b = month_of(old_t), month_of(new_t)
    return bool(a and b and a < b)


def copy_aside(base, into):
    """Copy the map and rating files under base (the live page's folder) into the folder `into`, before a publish overwrites them.
    Returns {relative path: copied path} for the ones that exist."""
    got = {}
    for rel in SIDE_FILES:
        src = os.path.join(base, rel)
        if os.path.isfile(src):
            os.makedirs(into, exist_ok=True)
            dst = os.path.join(into, rel.replace('/', '__'))
            shutil.copy(src, dst)
            got[rel] = dst
    return got


def save(s3, B, slug, page, old_t, old_h, new_t, name='', side=None):
    """Copy the outgoing page, its map and rating files, and its note to storage. Returns the month saved, or '' (nothing to save, or it failed)."""
    try:
        if not (page and os.path.isfile(page) and should_save(old_t, new_t)):
            print(f'previous month: nothing saved for {slug} (live {month_of(old_t) or "none"}, new {month_of(new_t) or "?"})', flush=True)
            return ''
        month = month_of(old_t)
        meta = dict(area=slug, name=name, month=month, t=old_t, h=old_h or '', replaced_by=month_of(new_t),
                    page_bytes=os.path.getsize(page), side=sorted(side or {}),
                    saved=time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime()))
        where = [f'site/prev/{slug}/'] + ([f'site/prev/{slug}/{month}/'] if KEEP_MONTHS > 1 else [])
        for w in where:   # the page first, the note last: a note always describes a page that is there
            s3.upload_file(page, B, w + 'price-finder.html', ExtraArgs={'ContentType': 'text/html; charset=utf-8'})
            for rel, local in sorted((side or {}).items()):   # the map and ratings belong with this page
                s3.upload_file(local, B, w + rel)
            s3.put_object(Bucket=B, Key=w + 'meta.json', Body=json.dumps(meta).encode(), ContentType='application/json')
        print(f'previous month: saved the {month} {slug} page ({meta["page_bytes"] / 2**20:.1f} MiB) to site/prev/{slug}/', flush=True)
        return month
    except Exception as e:
        print(f'previous month: NOT saved for {slug} ({type(e).__name__}: {str(e)[:200]}); the publish goes on', flush=True)
        return ''


def keep_outgoing(s3, B, slug, deploy_dir, new_t, name=''):
    """city_page.py: call after the site is unpacked and before the new page is copied over the old one."""
    try:
        page, old_t, old_h = outgoing(deploy_dir, slug)
        side = copy_aside(f'{deploy_dir}/site/{slug}/price-finder', tempfile.mkdtemp(prefix=f'prev-{slug}-'))
    except Exception as e:
        print(f'previous month: could not read the live {slug} page ({type(e).__name__}); the publish goes on', flush=True)
        return ''
    return save(s3, B, slug, page, old_t, old_h, new_t, name, side)
