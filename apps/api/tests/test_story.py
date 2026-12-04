"""Story-level collapse for the LINE digest. No database."""

from datetime import date

from guthub_api.daily import Candidate
from guthub_api.story import collapse_same_story


def test_two_outlet_headlines_for_arr217_collapse_to_one_line_pick() -> None:
    arr_a = Candidate(
        "regulatory",
        "news-event:a",
        "FDA 授予 CDH17 標靶 ADC 藥物 ARR-217 快速審查資格，用於復發或難治性轉移性大腸直腸癌",
        "Fast track",
        "/news/events/a/",
        date(2026, 12, 4),
    )
    arr_b = Candidate(
        "regulatory",
        "news-event:b",
        "ARR-217 Receives FDA Fast Track Designation in Relapsed mCRC",
        "Fast track",
        "/news/events/b/",
        date(2026, 12, 4),
    )
    stc = Candidate(
        "regulatory",
        "news-event:c",
        "FDA 授予 STC-1010 併用化療快速審查資格，用於 pMMR/MSS 轉移性大腸直腸癌第一線治療",
        "Fast track",
        "/news/events/c/",
        date(2026, 12, 4),
    )
    kept = collapse_same_story([arr_a, arr_b, stc])
    assert [k.path for k in kept] == ["/news/events/a/", "/news/events/c/"]
    # An already-pushed ARR-217 story suppresses the other outlet too.
    kept = collapse_same_story([arr_b, stc], already_titles=[arr_a.title])
    assert [k.path for k in kept] == ["/news/events/c/"]
