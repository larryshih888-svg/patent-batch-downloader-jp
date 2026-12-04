"""Unit tests for Google Patents HTML parsing and JP candidate ranking."""

from __future__ import annotations

from app.google_patents import parse_google_patents_html, rank_jp_candidates

SAMPLE_US_PATENT_HTML = """
<!DOCTYPE html>
<html>
<head>
  <meta name="DC.title" content="Semiconductor device and manufacturing method" />
  <meta name="DC.identifier" content="US10123456B2" />
  <meta name="citation_pdf_url" content="https://patentimages.storage.googleapis.com/aa/bb/cc/US10123456B2.pdf" />
</head>
<body>
  <dd itemprop="publicationNumber">US10123456B2</dd>

  <section itemprop="family">
    <table>
      <tr itemprop="application">
        <td itemprop="countryCode">JP</td>
        <td itemprop="documentId">JP2019123456A</td>
        <td><a href="/patent/JP2019123456A/en">JP2019123456A</a></td>
        <td><span itemprop="representativePublication">JP6789012B2</span></td>
      </tr>
      <tr itemprop="application">
        <td itemprop="countryCode">EP</td>
        <td><a href="/patent/EP3456789A1/en">EP3456789A1</a></td>
      </tr>
    </table>
  </section>

  <!-- Cited JP patents must NOT be treated as family counterparts -->
  <section itemprop="citations">
    <table>
      <tr itemprop="backwardReferencesOrig">
        <td><a href="/patent/JP2010999999A/en">JP2010999999A</a></td>
      </tr>
      <tr itemprop="forwardReferencesFamily">
        <td><a href="/patent/JP2023888888A/en">JP2023888888A</a></td>
      </tr>
    </table>
  </section>
</body>
</html>
"""


def test_parse_google_patents_html_excludes_citations() -> None:
    data = parse_google_patents_html(SAMPLE_US_PATENT_HTML, "US10123456B2")
    assert data.publication_number == "US10123456B2"
    assert data.title == "Semiconductor device and manufacturing method"
    assert data.pdf_url == "https://patentimages.storage.googleapis.com/aa/bb/cc/US10123456B2.pdf"
    assert "JP2019123456A" in data.jp_family_members
    assert "JP6789012B2" in data.jp_family_members
    # Citations must be excluded
    assert "JP2010999999A" not in data.jp_family_members
    assert "JP2023888888A" not in data.jp_family_members


def test_rank_jp_candidates_prefer_granted() -> None:
    candidates = ["JP2019123456A", "JP6789012B2", "JP2020111111A", "JP6500000B1"]
    ranked_granted = rank_jp_candidates(candidates, prefer_granted=True)
    assert ranked_granted[0] == "JP6789012B2"
    assert ranked_granted[1] == "JP6500000B1"

    ranked_pub = rank_jp_candidates(candidates, prefer_granted=False)
    assert ranked_pub[0] == "JP2020111111A"
    assert ranked_pub[1] == "JP2019123456A"
