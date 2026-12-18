"""Keep shared file facts separate from measured regional counts."""


def regional(base, scope, rows, roster, no_prices, npis, areas=None):
    # Partial inventories deliberately remain eligible for a full v2 backfill.
    item = {k: base[k] for k in ("header", "source_file", "source_url", "network", "checked_on") if k in base}
    item.update(inventory_level="regional_totals", regional_scope=scope, rows=rows,
                roster_rows=roster, roster_rows_in_scope=roster,
                roster_listed_no_prices=no_prices, roster_npis_in_scope=npis)
    if areas:
        item["shared_read"] = {"areas": areas, "combined": base}
    return item


def view(item, scope):
    """Classify before aggregation. Also guard old inventories copied intact across areas."""
    scope = scope.removeprefix("data_")
    if item.get("inventory_level") == "regional_totals":
        if item.get("regional_scope") == scope and type(item.get("rows")) is int and item["rows"] >= 0:
            return "regional_totals"
        return "unverified"
    if "shared_read" in item:
        return "shared_only"
    if type(item.get("rows")) is not int or item["rows"] < 0:
        return "unverified"
    return "regional"
