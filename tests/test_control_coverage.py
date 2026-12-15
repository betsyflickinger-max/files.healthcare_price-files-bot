"""Coverage tab patch (Dec 14, 2026): the coverage checklist on the control center, after the Research tab."""
import os, sys
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "site"))
import control_coverage as cc
import control_research as cr

PAGE = """<html><body>
<div class="tabs" id="tabs" role="tablist">""" + cr.GH_BTN + cr.PLAN_BTN + """</div>
  """ + cr.GH_PAGE + """
  <div class="page" id="pg-plan" hidden></div>
<script>
  function show(which) {
    """ + cr.GH_SHOW + """
    dash.setLink(""" + cr.GH_HASH + """);
  }
</script>
</body></html>"""


def page(tmp_path, research_first=True):
    p = tmp_path / "site" / "control"
    p.mkdir(parents=True)
    (p / "index.html").write_text(PAGE, encoding="utf-8")
    if research_first:
        cr.patch(str(tmp_path))
    return str(tmp_path), p / "index.html"


def test_adds_tab_once_after_research(tmp_path):
    d, f = page(tmp_path)
    assert cc.patch(d) is True
    s = f.read_text(encoding="utf-8")
    assert s.index(cr.BTN) < s.index(cc.BTN) < s.index(cr.PLAN_BTN)
    assert s.count('id="pg-coverage"') == 1 and s.count("window.COVTAB.show()") == 1
    assert "which === 'research' ? 'research' : which === 'coverage' ? 'coverage' : 'top'" in s
    assert s.count(cc.END) == 1 and s.index(cc.END) < s.index("</body>")
    assert s.count("window.RDTAB.show()") == 1 and s.count(cr.END) == 1   # the Research tab is untouched
    assert cc.patch(d) is False   # second run changes nothing
    assert f.read_text(encoding="utf-8") == s


def test_research_patch_still_a_no_op_after_coverage(tmp_path):
    d, f = page(tmp_path)
    cc.patch(d)
    s = f.read_text(encoding="utf-8")
    assert cr.patch(d) is False and f.read_text(encoding="utf-8") == s


def test_new_block_replaces_old_copy(tmp_path):
    d, f = page(tmp_path)
    cc.patch(d)
    s = f.read_text(encoding="utf-8")
    a, b = s.index(cc.START), s.index(cc.END) + len(cc.END)
    f.write_text(s[:a] + cc.START + " old -->" + cc.END + s[b:], encoding="utf-8")
    assert cc.patch(d) is True
    assert f.read_text(encoding="utf-8") == s


def test_without_the_research_tab_it_reports_and_leaves_the_page_alone(tmp_path, capsys):
    d, f = page(tmp_path, research_first=False)
    before = f.read_text(encoding="utf-8")
    assert cc.patch(d) is False
    assert f.read_text(encoding="utf-8") == before
    assert "a Coverage tab step was skipped" in capsys.readouterr().out


def test_the_block_reads_the_checklist_file_and_names_the_gap():
    b = open(os.path.join(cc.HERE, "block.html"), encoding="utf-8").read()
    assert b.startswith(cc.START) and b.rstrip().endswith(cc.END)
    assert "/control/api/data/coverage_insurers" in b
    assert "employers_listed" in b and "index_found" in b and "prices_read" in b
