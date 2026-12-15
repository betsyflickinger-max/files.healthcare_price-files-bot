"""Control center: the "Coverage" tab (Dec 14, 2026; Betsy: "can you also add it to control center?").

Shows the daily coverage checklist (insurers/coverage.py): every insurer on the federal list, where we stand on its
price files, and whether its employers are listed. Until now those numbers were only on the workflow run's summary
page on GitHub. The tab leads with the gap that went unseen for two months: companies whose files we know but whose
employers were never pulled out of the index.

patch(d)   adds the tab to <d>/site/control/index.html, after "Research" and before "Project plan", plus
           control_coverage/block.html (styles + script) before </body>. Each step is skipped once done; a missing anchor
           (the page was rebuilt differently) is reported, never fatal. Called by site/home_v2.py after
           control_research.patch, whose Research tab lines it anchors on.
Data: /control/api/data/coverage_insurers (storage control/data/coverage_insurers.json), written daily by coverage.py.
Private like the rest of the control center. Link: files.healthcare/control#coverage.
"""
import os

import control_research as cr

HERE = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'control_coverage')
BTN = '<button type="button" role="tab" data-tab="coverage" aria-selected="false">Coverage</button>'
RD_PAGE = '<div class="page" id="pg-research" hidden></div>'
RD_SHOW = "if (which === 'research' && window.RDTAB) window.RDTAB.show();"
RD_HASH = "which === 'research' ? 'research' : 'top'"

STEPS = [   # (marker that shows the step is done, anchor, replacement)
    ('data-tab="coverage"', cr.BTN + cr.PLAN_BTN, cr.BTN + BTN + cr.PLAN_BTN),
    ('id="pg-coverage"', RD_PAGE, RD_PAGE + '\n  <div class="page" id="pg-coverage" hidden></div>'),
    ("window.COVTAB.show()", RD_SHOW,
     RD_SHOW + "\n"
     "    const pcov = document.getElementById('pg-coverage'); if (pcov) pcov.hidden = which !== 'coverage';\n"
     "    if (which === 'coverage' && window.COVTAB) window.COVTAB.show();"),
    ("which === 'coverage' ? 'coverage'", RD_HASH, "which === 'research' ? 'research' : which === 'coverage' ? 'coverage' : 'top'"),
]
START, END = '<!-- Control center: "Coverage" tab', '<!-- /coverage tab -->'


def patch(d):
    p = os.path.join(d, 'site', 'control', 'index.html')
    if not os.path.isfile(p):
        return False
    s0 = s = open(p, encoding='utf-8').read()
    for done, a, b in STEPS:
        if done in s:
            continue
        if s.count(a) != 1:
            print('control center layout changed; a Coverage tab step was skipped:', done)
            continue
        s = s.replace(a, b)
    block = open(os.path.join(HERE, 'block.html'), encoding='utf-8').read().rstrip()
    if START in s and END in s:   # replace the old copy so edits to block.html go out with the next deploy
        a = s.index(START); b = s.index(END) + len(END)
        s = s[:a] + block + s[b:]
    elif 'data-tab="coverage"' in s:
        s = s.replace('</body>', block + '\n</body>', 1)
    changed = s != s0
    if changed:
        open(p, 'w', encoding='utf-8').write(s)
    return changed
