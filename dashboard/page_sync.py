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
"""


def use_build_lists(D, E):
    """D: the page's data block; E: the same build's embed.json (or None). Returns (D, note); note is None when nothing changed."""
    if not E or "nets" not in E or "fac" not in E: return D, None
    have, new = D["nets"], E["nets"]
    if len(new) <= len(have): return D, None
    if new[:len(have)] != have: return D, None            # not just added at the end: do not guess
    if len(E["fac"]) != len(D["fac"]): return D, None     # a different provider list: not the same build
    D = dict(D); D["nets"] = new
    for k in ("dates", "urls"):
        if isinstance(E.get(k), list) and len(E[k]) == len(new): D[k] = E[k]
    return D, f"the deployed page lists {len(have)} networks and the build lists {len(new)}; using the build's list (the first {len(have)} are the same)"
