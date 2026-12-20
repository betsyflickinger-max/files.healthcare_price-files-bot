"""Separate registry observations from historical events. No network lookups."""
from datetime import date, datetime


def event(value):
    raw = str(value or '').strip()
    if not raw:
        return None
    for fmt in ('%m/%d/%Y', '%Y-%m-%d'):
        try:
            return datetime.strptime(raw, fmt).date()
        except ValueError:
            pass
    raise ValueError('Invalid registry event')


def status(deactivated=None, reactivated=None, *, observed=None, legacy=False, today=None):
    """Observed status must come from the same registry record, never another NPI."""
    if observed is not None:
        return {'A': 'active', 'ACTIVE': 'active', 'D': 'inactive', 'DEACTIVATED': 'inactive',
                'I': 'inactive', 'INACTIVE': 'inactive'}.get(str(observed).strip().upper(), 'review')
    try:
        off, on = event(deactivated), event(reactivated)
    except ValueError:
        return 'review'
    if any(d and d > (today or date.today()) for d in (off, on)):
        return 'review'
    if not off:
        return 'active'
    if off == on or (legacy and not on):
        return 'review'
    return 'active' if on and on > off else 'inactive'


def from_record(row):
    if 'npi_status' in row:
        return status(observed=row['npi_status'] or 'review')
    if 'deactivated' not in row:
        return 'review'
    return status(row['deactivated'], row.get('reactivated'), legacy='reactivated' not in row)
