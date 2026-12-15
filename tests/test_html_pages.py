"""Web-page parser tests. All HTML and text are invented; no page content appears here."""

import pytest
from bs4 import BeautifulSoup

from boarding_pass.corpus.html_pages import parse_conditions_page, parse_help_page

HELP = """
<html><body><main><nav>Home &gt; Help</nav><main>
<div class="self-service-helpcenter content-page__container">
  <header class="content__page-title"><h1>Taking Pets</h1></header>
  <div><p>Small pets can fly with <a href="#">our pet service</a>, which costs extra.</p>
       <ul><li>cats</li><li>dogs<br>under 8 kg</li></ul></div>
  <div><div><h3>CARRIER SIZE:</h3><p>Up to <strong>40 cm</strong>.</p></div></div>
  <div class="help-center-feedback"><h5>Did you find this helpful?</h5><button>Yes</button></div>
  <div><div class="accordion-root"><div class="accordion-item">
    <div class="accordion-header"><span>Service dogs</span></div>
    <section class="accordion-content-root"><p>Service dogs fly free.</p>
      <section class="accordion-item__body__footer"><div class="help-center-feedback"><h5>Did you find this helpful?</h5></div></section>
    </section></div></div></div>
  <div><h3>Recommended topics</h3></div>
  <div><h3>Contact Us</h3><p>Call us.</p></div>
</div></main></main><script>var x = 1;</script></body></html>
"""

CONDITIONS = """
<html><body><article id="info"><div><h1>Conditions of Travel</h1></div>
<aside>
  <div><h3>Sample Air Abu Dhabi LLC.</h3></div>
  <div><ul><li>Conditions</li><li>Effective as of 3 May 2024.</li></ul></div>
  <div><div>An old note about this company.</div></div>
  <div><h3>Sample Air Hungary Ltd.</h3></div>
  <div><ul><li><a href="#">Conditions</a></li><li>Effective as of 1 May 2024.</li></ul></div>
  <div><div>Sample Air undertakes not to enforce clauses 7.2.1 and 9.3 against consumers.</div></div>
  <div><h3>Sample Air Malta Ltd.</h3><ul><li>Conditions</li><li>Effective as of 2 May 2024.</li></ul></div>
</aside></article></body></html>
"""


def soup(html):
    s = BeautifulSoup(html, "html.parser")
    for t in s.select("script, style"):
        t.decompose()
    return s


def test_help_page_sections_and_chrome():
    parsed = parse_help_page(soup(HELP))
    d = {x.path: x for x in parsed.drafts}
    assert list(d) == ["intro", "carrier-size", "service-dogs"]
    assert d["intro"].text == (
        "Taking Pets\nSmall pets can fly with our pet service, which costs extra.\n• cats\n• dogs\nunder 8 kg"
    )
    assert d["carrier-size"].text == "CARRIER SIZE:\nUp to 40 cm." and d["carrier-size"].citation == "CARRIER SIZE"
    assert d["service-dogs"].text == "Service dogs\nService dogs fly free."
    assert parsed.removed["Did you find this helpful? Yes"] == 1
    assert parsed.removed["Recommended topics"] == 1 and parsed.removed["Contact Us Call us."] == 1
    assert not any("Call us" in x.text for x in parsed.drafts)


def test_conditions_page_companies_and_notice():
    parsed = parse_conditions_page(soup(CONDITIONS))
    d = {x.path: x for x in parsed.drafts}
    assert list(d) == ["front", "hu", "notice-unenforced-clauses", "mt"]
    assert d["hu"].text == "Sample Air Hungary Ltd.\n• Conditions\n• Effective as of 1 May 2024."
    assert d["hu"].citation == "HU" and d["mt"].citation == "MT"
    assert parsed.removed["out-of-scope company block (ad): lines"] == 4  # heading, 2 items, note
    assert not any("Abu Dhabi" in line or "old note" in line for line in parsed.lines)
    notice = d["notice-unenforced-clauses"]
    assert notice.parent_path == "hu" and notice.refs == ["gcc-hu#7.2.1", "gcc-hu#9.3"]


def test_conditions_page_rejects_unknown_blocks():
    with pytest.raises(ValueError, match="unexpected text block"):
        parse_conditions_page(soup(CONDITIONS.replace("undertakes not to enforce", "may apply")))
