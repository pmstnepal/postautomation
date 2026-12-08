import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from pipeline import core_facts as cf  # noqa: E402




def test_heading_boundary_and_generic_words_are_not_names():
    """Run 20261208T153121Z: '<h2>Theme</h2><p>Reports differ ...' parsed as the person 'Theme Reports'."""
    html = ('<p>The line-up also includes films from South Asia.</p><h2>Theme</h2><p>Reports differ slightly on the wording of this year\'s theme: '
            'one gave it as "Climate Justice", another as "Disasters".</p><h2>Programme</h2><p>Awards Reports say the festival opens Friday.</p>')
    names = cf.extract_names(cf.plain_text(html))
    assert not any("Theme" in n or "Reports" in n or "Programme" in n or "Awards" in n for n in names), names
    assert cf.extract_names("Director Ram Shrestha said so.") == ["Ram Shrestha"]
