"""Identity fingerprints for repeat surgeon applications: what counts as the same person, and what never does."""

from guthub_api.surgeon_identity import fingerprints, versioned_fingerprints

KEY = "test-key-not-a-secret"
NAME_HOSPITAL, NAME_DIGITS = 0, 1


def prints(name: str, hospital: str, digits: str, key: str = KEY) -> list[bytes]:
    return fingerprints(key, name, hospital, digits)


def test_two_keyed_sha256_digests_without_the_details() -> None:
    result = prints("陳小華", "雲林長庚紀念醫院", "042")
    assert len(result) == 2 and all(len(f) == 32 for f in result)
    assert result[NAME_HOSPITAL] != result[NAME_DIGITS]
    for f in result:
        for detail in ("陳小華", "長庚", "042"):
            assert detail.encode() not in f


def test_spacing_width_case_and_spelling_of_taiwan_do_not_matter() -> None:
    base = prints("陳小華", "臺北榮民總醫院", "042")
    assert prints(" 陳　小 華 ", "台北榮民總醫院", "０４２") == base  # ideographic space, full-width digits
    assert prints("Chen Hsiao-Hua", "Some Hospital", "042") == prints("chen hsiao-hua", "SOME  HOSPITAL", "042")
    assert prints("ＣＨＥＮ", "ｘ", "042") == prints("chen", "x", "042")  # full-width letters


def test_a_known_hospital_matches_by_any_of_its_names() -> None:
    assert prints("陳小華", "台北榮總", "1")[NAME_HOSPITAL] == prints("陳小華", "臺北榮民總醫院", "2")[NAME_HOSPITAL]
    assert prints("陳小華", "林口長庚", "1")[NAME_HOSPITAL] == prints("陳小華", "雲林長庚紀念醫院", "2")[NAME_HOSPITAL]


def test_one_shared_part_is_not_the_same_person() -> None:
    mine = prints("陳小華", "雲林長庚紀念醫院", "042")
    # The digits alone: one in a thousand share them.
    assert set(prints("林志明", "雲林長庚紀念醫院", "042")).isdisjoint(mine)
    assert set(prints("林志明", "某醫學中心", "042")).isdisjoint(mine)
    # The name alone, elsewhere with other digits: namesakes exist.
    assert set(prints("陳小華", "某醫學中心", "777")).isdisjoint(mine)
    # Each rule on its own.
    assert prints("陳小華", "某醫學中心", "042")[NAME_DIGITS] == mine[NAME_DIGITS]
    assert prints("陳小華", "雲林長庚紀念醫院", "777")[NAME_HOSPITAL] == mine[NAME_HOSPITAL]


def test_the_combinations_cannot_be_confused() -> None:
    # A hospital that reads like the digits does not turn a (name, hospital) print into a (name, digits) one.
    assert prints("陳小華", "042", "999")[NAME_HOSPITAL] != prints("陳小華", "x", "042")[NAME_DIGITS]


def test_another_key_gives_unrelated_digests() -> None:
    assert set(prints("陳小華", "雲林長庚紀念醫院", "042", key="other")).isdisjoint(
        prints("陳小華", "雲林長庚紀念醫院", "042")
    )


def test_each_pepper_version_gives_its_own_digests() -> None:
    by_version = versioned_fingerprints({1: KEY, 2: "rotated"}, "陳小華", "雲林長庚紀念醫院", "042")
    assert by_version == {
        1: prints("陳小華", "雲林長庚紀念醫院", "042"),
        2: prints("陳小華", "雲林長庚紀念醫院", "042", "rotated"),
    }
    # So a digest is only ever meaningful next to the version it was made under.
    assert set(by_version[1]).isdisjoint(by_version[2])
    assert versioned_fingerprints({}, "陳小華", "雲林長庚紀念醫院", "042") == {}
