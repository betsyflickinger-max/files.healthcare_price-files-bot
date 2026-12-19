"""Admission check for new DigitalOcean machines only. No worker or queue mutations."""
from datetime import datetime, timedelta, timezone
from decimal import Decimal
import json
from pathlib import Path

POLICY = Path(__file__).with_name('build_approvals.json')


def amount(value):
    n = Decimal(str(value))
    if not n.is_finite():
        raise ValueError('nonfinite amount')
    return n


def blocked(balance, *, dfw=False, now=None):
    """Return a reason to wait, or None. Avoid a billing request during a manual hold."""
    try:
        policy = json.loads(POLICY.read_text())
        if policy.get('_new_rentals_enabled') is not True:
            return 'new paid rentals require approval'
        cap = amount(policy['_card_cap']['usd'])
        reserve = amount(policy['_dfw_reserve']['usd'])
        if not 0 <= reserve < cap:
            return 'invalid spending limits'
        data = balance()
        stamp = datetime.fromisoformat(data['generated_at'].replace('Z', '+00:00'))
        now = now or datetime.now(timezone.utc)
        if not timedelta(0) <= now - stamp <= timedelta(hours=24):
            return 'billing report is stale or future dated'
        if stamp.astimezone(timezone.utc).strftime('%Y-%m') != now.strftime('%Y-%m'):
            return 'waiting for a current-month billing report'
        usage = amount(data['month_to_date_usage'])
        if usage < 0:
            return 'invalid usage'
        spent = max(usage + min(amount(data['account_balance']), 0),
                    amount(data['month_to_date_balance']), 0)
        if spent >= cap:
            return 'monthly cap reached'
        if not dfw and spent >= cap - reserve:
            return 'remaining funds reserved for DFW'
    except Exception as exc:
        return 'cannot verify billing or policy (' + type(exc).__name__ + ')'
    return None
