"""SQL expressions for the per-price network reader. Never guess a product."""
def membership(path,predicate):
    escaped=str(path).replace("'","''")
    return f"""(select npi,tin,
        case when count(*)=count(network_name)
             and count(distinct trim(network_name))=1
             then min(trim(network_name)) end network_name
        from read_parquet('{escaped}') where {predicate} group by npi,tin)"""

def network(columns):
    # A row with reference evidence must never fall back to the broader roster.
    if 'price_network' in columns or 'price_reference_map' in columns:
        if not {'price_network','price_reference_map'} <= set(columns):
            raise ValueError('Incomplete price provenance')
        source="case when r.price_reference_map is not null and r.price_reference_map not in ('','{}','null') then r.price_network end"
    else:
        source="m.network_name"
    return f"""case when trim({source}) <> '' and not contains(({source}),'|')
        and upper(trim({source})) not in ('OUT OF NETWORK','OUT-OF-NETWORK','OON')
        then trim({source}) else 'Network unverified' end"""


def hold_unverified(con):
    """Exclude ambiguous rows before comparison. Keep original Parquet intact."""
    held = con.execute("select count(*) from candidate_rates where net = 'Network unverified'").fetchone()[0]
    con.execute("create or replace temp view r2 as select * from candidate_rates where net <> 'Network unverified'")
    return held
