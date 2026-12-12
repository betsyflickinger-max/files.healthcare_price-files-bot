"""National provider-to-network list (Dec 12, 2026, Betsy: "a universal provider search showing providers and hospitals and
the corresponding networks they are in").

dashboard/build_network.py already works out, every day, which networks list each provider in every live area, and
dashboard/build_xwalk_us.py counts how many providers each pair of networks shares. Neither saves the list itself. This does,
from the same kept folder, so no insurer file is read again.

"Listed" has the Network access tab's meaning: the insurer's file gives this provider a rate, under this network, for at least
one of the 89 featured procedures. A provider missing from a network here was not found in the files read; that is not proof
it is out of network. Counts only come from the files: nothing is estimated.

Input: KEPT_DIR/kept.npz + kept.json (written by build_network.py --kept-out).
Output in OUT_DIR:
  directory_networks.csv            net_id, area, area_name, insurer, network, file_date, source_url, providers
  directory_provider_network.csv.gz npi, kind, net_id      (kind: H hospital, A surgery center, G clinic or group, P clinician)
  directory_us.json                 made, areas, providers, networks, rows, by_kind  (the counts, for a check against the crosswalk)
One row per provider, network and area: the same network name in two areas is two net_ids, each with its own file date and link.
usage: build_directory_us.py KEPT_DIR OUT_DIR
"""
import csv
import gzip
import json
import sys
import time
from pathlib import Path

import numpy as np


def build(kdir, out):
    kdir, out = Path(kdir), Path(out); out.mkdir(parents=True, exist_ok=True)
    meta = json.loads((kdir / "kept.json").read_text()); Z = np.load(kdir / "kept.npz")
    areas, names = meta["areas"], meta.get("names", {})
    dates, urls = meta.get("dates") or [None] * len(areas), meta.get("urls") or [None] * len(areas)
    net_rows, n_rows, seen, by_kind, nid = [], 0, set(), {}, 0
    with gzip.open(out / "directory_provider_network.csv.gz", "wt", newline="", compresslevel=6) as fh:
        fh.write("npi,kind,net_id\n")
        for i, area in enumerate(areas):
            nets = meta["nets"][i]; npi, kind, bits = Z[f"{i}_npi"], Z[f"{i}_kind"], Z[f"{i}_bits"]
            mem = np.unpackbits(bits, axis=1, count=len(nets)).astype(bool)
            d = dates[i] if isinstance(dates[i], list) and len(dates[i]) == len(nets) else [None] * len(nets)
            u = urls[i] if isinstance(urls[i], list) and len(urls[i]) == len(nets) else [None] * len(nets)
            size = mem.sum(axis=0)
            for j, n in enumerate(nets):
                net_rows.append([nid + j, area, names.get(area, area), n[0], n[1] if len(n) > 1 else "", d[j] or "", u[j] if isinstance(u[j], str) else (u[j][0] if u[j] else ""), int(size[j])])
            rr, cc = np.nonzero(mem)
            fh.write("".join(f"{a},{b},{c}\n" for a, b, c in zip(npi[rr].tolist(), kind[rr].tolist(), (cc + nid).tolist())))
            n_rows += len(rr); nid += len(nets)
            for p, k in zip(npi.tolist(), kind.tolist()):
                if p not in seen: seen.add(p); by_kind[k] = by_kind.get(k, 0) + 1
            del mem
    with open(out / "directory_networks.csv", "w", newline="") as fh:
        w = csv.writer(fh); w.writerow(["net_id", "area", "area_name", "insurer", "network", "file_date", "source_url", "providers"]); w.writerows(net_rows)
    info = {"made": time.strftime("%Y-%m-%d %H:%M UTC", time.gmtime()), "areas": len(areas), "providers": len(seen), "networks": len(net_rows),
            "rows": n_rows, "by_kind": by_kind, "with_file_date": sum(1 for r in net_rows if r[5]), "with_source_url": sum(1 for r in net_rows if r[6])}
    (out / "directory_us.json").write_text(json.dumps(info, indent=1))
    return info


if __name__ == "__main__":
    t0 = time.time(); info = build(sys.argv[1], sys.argv[2])
    if not info["rows"]: sys.exit("STOP: the kept folder has no provider-to-network rows")
    print(f"provider directory: {info['providers']:,} providers, {info['networks']:,} network-in-area entries, {info['rows']:,} rows, "
          f"{info['areas']} areas; file date on {info['with_file_date']:,} and source link on {info['with_source_url']:,} of the networks ({round(time.time() - t0)} s)")
