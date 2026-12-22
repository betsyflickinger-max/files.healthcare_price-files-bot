"""Optional content binding for procedure exports, shared by both writers."""
import csv
import hashlib
import io
import os


def enabled():
    return os.environ.get('PROCEDURE_EXPORT_GUARD') == '1'


def csv_bytes(summary,area,today,site):
    if summary.get('csv') is None:
        return None
    stream = io.StringIO(newline='')
    writer = csv.writer(stream)
    writer.writerow([f"# {summary['name']} ({summary['type']} {summary['code']}) in {area['name']}. Source files linked per row. Built {today.isoformat()} by {site['name']}."])
    writer.writerow(['type','provider','city','kind','insurer','network or label','price','file date','source'])
    writer.writerows(summary['csv'])
    return stream.getvalue().encode()


def mark(page, data):
    if '<!--procedure-export:' in page:
        raise ValueError('Duplicate export metadata')
    token = 'none' if data is None else hashlib.sha256(data).hexdigest()
    return page + '\n<!--procedure-export:' + token + '-->\n'


# Only generated for explicitly enabled releases. The HTML is the authority
# for a download. A missing or mismatched peer must not fall back to static.
GUARD = r"""
async function procedureCSV(ctx, key) {
  const stop = status => new Response(null, {status, headers:{'Cache-Control':'no-store'}});
  try {
    const page = await ctx.env.PF.get(PFX + key.slice(0,-10) + 'index.html');
    if (!page) return stop(404);
    const html = await page.text();
    const markers = [...html.matchAll(/<!--procedure-export:([^>]+)-->/g)];
    if (markers.length > 1) return stop(503);
    const pin = markers[0]?.[1];
    const advertised = html.includes('href="/costs/' + key + '"') ||
                       html.includes("href='/costs/" + key + "'");
    if (pin === 'none' || !advertised) return stop(410);
    if (pin && !/^[0-9a-f]{64}$/.test(pin)) return stop(503);
    if (!pin && html.includes('<!--procedure-export:')) return stop(503);
    const obj = await ctx.env.PF.get(PFX + key);
    if (!obj) return stop(503);
    let body = obj.body;
    if (pin) {
      if (obj.size > 16000000) return stop(503);
      body = await obj.arrayBuffer();
      const digest = await crypto.subtle.digest('SHA-256',body);
      const hex = Array.from(new Uint8Array(digest),b=>b.toString(16).padStart(2,'0')).join('');
      if (hex !== pin) return stop(503);
    }
    return new Response(ctx.request.method === 'HEAD' ? null : body, {headers:{
      'Content-Type':TYPES.csv, 'Content-Disposition':'inline','Cache-Control':'no-store'
    }});
  } catch { return stop(503); }
}
"""


def guarded(source):
    # The versioned release handles its own pinned routes first.
    anchor = '  const bare = '
    if source.count(anchor)!=1 or 'async function procedureCSV(' in source:
        raise ValueError('Unexpected procedure router')
    return GUARD + source.replace(anchor, "  if (p.endsWith('/prices.csv')) return procedureCSV(ctx,p);\n"+anchor)
