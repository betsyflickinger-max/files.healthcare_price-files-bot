"""Keep an area's network list in step with its rate files (Dec 12, 2026).

dashboard/build_network.py reads Dallas-Fort Worth's provider and network lists from the deployed Price Finder page, and its
rates from the current build's per-code files. Those files number each network by its place in the BUILD's list (embed.json).
When networks are added to a build after the page was last deployed, the page's list is shorter than the build's, and a rate
row can name a network the page does not have: the job stopped with "index 49 is out of bounds for axis 1 with size 42" on
every run from Dec 9 to Dec 11, 2026.

use_build_lists(D, E) fixes the one safe case: the page's list is the start of the build's list (networks were only added at
the end) and both list the same providers. Then the build's network list, file dates and source links are used. In every other
case D is returned unchanged and the caller stops with a plain message, because guessing which network a number means would
put providers in the wrong network.

Dec 12, 2026 (later the same day): the first version also required the same NUMBER of providers, and did nothing on the real
DFW build. site/merge_build.py adds new networks AND providers new to the area at the end of the build's lists, so the build
has more of both. Now the build's provider list is used too, when the page's providers are its start (same kind, in the same
places). describe(D, E) prints the sizes, so a run that still stops says why.
"""


def _kind(f): return f[2] if isinstance(f, (list, tuple)) and len(f) > 2 else None


def describe(D, E):
    """one line of sizes for the log: page vs build networks and providers, and where the two network lists first differ"""
    if not E or "nets" not in E or "fac" not in E: return "no usable embed.json for this build"
    a, b = D["nets"], E["nets"]; n = min(len(a), len(b))
    diff = next((i for i in range(n) if a[i] != b[i]), None)
    kd = next((i for i in range(min(len(D["fac"]), len(E["fac"]))) if _kind(D["fac"][i]) != _kind(E["fac"][i])), None)
    return (f"page {len(a)} networks / {len(D['fac'])} providers; build {len(b)} networks / {len(E['fac'])} providers; "
            f"network lists {'agree on the shared part' if diff is None else f'first differ at #{diff}'}; "
            f"provider kinds {'agree on the shared part' if kd is None else f'first differ at #{kd}'}")


def use_build_lists(D, E):
    """D: the page's data block; E: the same build's embed.json (or None). Returns (D, note); note is None when nothing changed."""
    if not E or "nets" not in E or "fac" not in E: return D, None
    have, new = D["nets"], E["nets"]
    if len(new) < len(have) or len(E["fac"]) < len(D["fac"]): return D, None    # the page has more than the build: not this case
    if len(new) == len(have) and len(E["fac"]) == len(D["fac"]): return D, None  # nothing was added
    if new[:len(have)] != have: return D, None                                   # not just added at the end: do not guess
    if any(_kind(D["fac"][i]) != _kind(E["fac"][i]) for i in range(len(D["fac"]))): return D, None   # providers moved: do not guess
    out = dict(D); out["nets"] = new; out["fac"] = E["fac"]
    for k in ("dates", "urls"):
        if isinstance(E.get(k), list) and len(E[k]) == len(new): out[k] = E[k]
    return out, (f"the deployed page lists {len(have)} networks and {len(D['fac'])} providers, the build {len(new)} and {len(E['fac'])}; "
                 f"using the build's lists (the page's are their start)")


def same_lists(D, E):
    """True when the page's network and provider lists are the build's (same networks in the same order, same number of
    providers with the same kinds in the same places). False when there is no embed.json to compare with."""
    if not E or "nets" not in E or "fac" not in E: return False
    return D["nets"] == E["nets"] and len(D["fac"]) == len(E["fac"]) and all(_kind(a) == _kind(b) for a, b in zip(D["fac"], E["fac"]))


def newest_file(pairs, dates, urls):
    """pairs: the (date position, link position) pairs a network's rate rows carry; dates/urls: the build's lists they point
    into. Returns (file date, source link) of the newest dated file, or (None, None) when no row names one. A position that
    is missing or outside its list counts as not given: nothing is guessed."""
    best = None
    for pr in pairs:
        di, ui = (pr[0], pr[1]) if isinstance(pr, (list, tuple)) and len(pr) > 1 else (None, None)
        d = dates[di] if isinstance(di, int) and not isinstance(di, bool) and 0 <= di < len(dates) else None
        u = urls[ui] if isinstance(ui, int) and not isinstance(ui, bool) and 0 <= ui < len(urls) else None
        if not d and not u: continue
        k = (str(d or ""), str(u or ""))
        if best is None or k > best: best = k
    return (best[0] or None, best[1] or None) if best else (None, None)
