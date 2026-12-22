"""Release adapters for the Pages archive. Never contact a service."""
import hashlib,json,re
from pathlib import Path
def checked_router(root,default):
    root=Path(root)
    pin=root/'procedure-release.json'
    path=root/'functions/costs/[[path]].js'
    text=path.read_text() if path.is_file() else ''
    if not pin.exists():
        if 'const VERSION_ROOT =' in text:
            raise ValueError('Missing procedure release metadata')
        return default, frozenset()
    state=json.loads(pin.read_bytes())
    if hashlib.sha256(default.encode()).hexdigest()!=state['original']:
        # Other workflows may load the default generator. Retain an already
        # reviewed guarded router, without activating it on ordinary archives.
        from procedure_exports import guarded
        if hashlib.sha256(guarded(default).encode()).hexdigest()!=state['original']:
            raise ValueError('Base router changed. Rebase the release.')
    if hashlib.sha256(text.encode()).hexdigest()!=state['active']:
        raise ValueError('Active router drift')
    pairs=json.loads(re.search(r'^const PAIRS = (.*);$',text,re.M)[1])
    if len(pairs)!=state['count'] or not pairs:
        raise ValueError('Incomplete procedure release')
    return text, frozenset(pairs)
