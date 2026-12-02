"""Synonyms and variant characters for search (H13 #364)."""

from guthub_api.search_terms import alternatives, fold, semantic_query


def test_variant_characters_fold_to_the_sites_form() -> None:
    assert fold("肛門廔管") == "肛門瘻管"
    assert fold("直腸陰道瘺") == "直腸陰道瘻"
    assert fold("大腸瘜肉") == "大腸息肉"
    assert fold("Anal FISTULA") == "anal fistula"


def test_a_group_member_brings_the_rest_of_its_group() -> None:
    assert alternatives("肛門廔管")[:2] == ["肛門瘻管", "肛瘻"]
    assert "anal fistula" in alternatives("肛門廔管")
    assert "肛瘻" in alternatives("Anal  Fistula")
    assert alternatives("吻合處滲漏")[1] == "吻合口滲漏"


def test_a_query_outside_the_table_is_only_folded() -> None:
    assert alternatives("NICHE 研究") == ["niche 研究"]


def test_the_semantic_query_names_the_synonyms() -> None:
    assert semantic_query("肛門廔管").startswith("肛門瘻管（肛瘻、")
    assert "anal fistula" in semantic_query("肛門廔管")
    assert semantic_query("NICHE") == "niche"
