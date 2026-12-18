"""The patient-identifier screen (phi_filter) and its refusal at every public-text endpoint.

Every identifier here is synthetic: ID numbers are generated from the published checksum algorithm with made-up
digits, names are placeholders, addresses use example domains. The API tests at the bottom replace the database with
one that fails on first use, so a 422 here proves the refusal comes before anything is read or stored; the same
endpoints against the real database are in test_forum.py and test_comments.py.
"""

import logging
import sys
from collections.abc import Iterator
from typing import Any
from uuid import UUID

import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient

from guthub_api import errors
from guthub_api.accounts import require_admin
from guthub_api.auth import User, current_user
from guthub_api.db import get_conn
from guthub_api.forum import forum_member
from guthub_api.main import API_PREFIX, create_app
from guthub_api.phi_filter import MESSAGE, normalize, reject_if_phi, scan
from guthub_api.settings import Settings

LETTERS = "ABCDEFGHJKLMNPQRSTUVXYWZIO"  # letter codes 10..35, in the order the ID algorithm assigns them


def fake_id(letter: str, second: str, middle: str) -> str:
    """A checksum-valid, made-up ID number: `letter`, `second` (1/2/8/9 or A-D), seven `middle` digits, check digit."""
    code = LETTERS.index(letter) + 10
    first = int(second) if second.isdigit() else (LETTERS.index(second) + 10) % 10
    digits = [code // 10, code % 10, first, *map(int, middle)]
    partial = sum(d * w for d, w in zip(digits, (1, 9, 8, 7, 6, 5, 4, 3, 2, 1), strict=True))
    return f"{letter}{second}{middle}{(10 - partial % 10) % 10}"


def full_width(text: str) -> str:
    return "".join(chr(ord(ch) + 0xFEE0) if "!" <= ch <= "~" else ch for ch in text)


def bad_check_digit(number: str) -> str:
    return number[:-1] + str((int(number[-1]) + 1) % 10)


FAKE_ID = fake_id("F", "2", "0481357")
FAKE_PHONE = "0900-135-246"
FAKE_EMAIL = "nobody@example.test"
#: (text that must be refused, the part that must never appear in a response or a log line)
LEAKS = [
    (FAKE_ID, FAKE_ID),
    ("病歷號：12345678", "12345678"),
    (FAKE_PHONE, FAKE_PHONE),
    ("生日 1985/03/12", "1985/03/12"),
    (FAKE_EMAIL, FAKE_EMAIL),
    ("病人王小明先生", "王小明"),
]
#: A case discussion with numbers everywhere and no identifier.
CASE = (
    "這位 65 歲男性直腸癌病人，cT3N1M0，距肛門 5 公分，接受 TNT（FOLFOX 6 個週期 + 短程放療 25 Gy/5 次）後達 cCR，"
    "目前 watch and wait 第 18 個月。MRI 無殘存腫瘤，CEA 2.1 ng/mL。請問各位會多久追蹤一次大腸鏡？"
)


# --- national and resident IDs ----------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "number",
    [
        fake_id("A", "1", "0000000"),
        fake_id("Z", "2", "9876543"),
        fake_id("I", "1", "1357913"),  # I and O carry the out-of-order codes 34 and 35
        fake_id("O", "2", "2468024"),
        fake_id("W", "1", "5555555"),
        fake_id("K", "8", "0123456"),  # 2021 resident certificate
        fake_id("Y", "9", "7654321"),
        fake_id("A", "C", "1234567"),  # old resident certificate, letter second
        fake_id("T", "D", "7000001"),
    ],
)
def test_national_and_resident_ids_with_a_valid_checksum(number: str) -> None:
    assert scan(f"身分證字號 {number} 請協助") == {"national_id": 1}
    assert scan(number.lower()) == {"national_id": 1}
    assert scan(full_width(number)) == {"national_id": 1}
    assert scan(f"ID:{number}。") == {"national_id": 1}


@pytest.mark.parametrize("number", [fake_id("A", "1", "0000000"), fake_id("A", "C", "1234567")])
def test_ids_need_the_checksum_and_their_own_boundaries(number: str) -> None:
    assert scan(bad_check_digit(number)) == {}
    assert scan(f"X{number}") == {}  # part of a longer code
    assert scan(f"{number}7") == {}
    assert scan(number[0] + "3" + number[2:]) == {}  # second digit 3-7 is no ID


def test_the_generator_follows_the_published_algorithm() -> None:
    # The textbook worked example of the algorithm: letter A (10), digits 1-8, check digit 9.
    assert fake_id("A", "1", "2345678") == "A" + "123456789"


# --- chart numbers ----------------------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "text",
    [
        "病歷號：12345678",
        "病歷號碼 0098765",
        "病歷 1234567 的病人",
        "病例號 A1234567",
        "病歷號碼是 1234-5678",
        "病歷號：１２３４５６７８",
        "Chart No. 2345678",
        "chart #23456789",
        "MRN: 12345678",
        "mrn12345678",
        "medical record number 7654321",
        "MR no. 1234567",
    ],
)
def test_chart_numbers_after_a_cue(text: str) -> None:
    assert scan(text) == {"chart_number": 1}


@pytest.mark.parametrize(
    "text", ["病歷 3 份", "病歷號 12345", "chart review of 1234567 visits", "MRI 12345678", "共 1234567 筆病歷資料"]
)
def test_chart_cues_without_a_chart_number(text: str) -> None:
    assert scan(text) == {}


# --- phones -----------------------------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "text",
    [
        "0900-135-246",
        "0900135246",
        "0900 135 246",
        "0900-135246",
        "+886 900 135 246",
        "+886-900-135-246",
        "(+886)900135246",
        "+8860900135246",
        "電話０９００－１３５－２４６",
        "0900–135–246",  # en dashes
        "0900​135246",  # a zero-width space slipped in
        "02-2345-6789",
        "(02) 2345-6789",
        "(02)23456789",
        "+886-2-2345-6789",
        "07-123-4567",
        "037-123-456",
        "049-2345678",
        "082-312-345",
    ],
)
def test_phone_numbers(text: str) -> None:
    assert scan(text) == {"phone": 1}


# --- birth dates ------------------------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "text",
    [
        "生日：1985-03-12",
        "出生日期 1985/3/12",
        "生於 1985年3月12日",
        "生於民國74年3月12日",
        "出生 74.03.12",
        "生日 0740312",
        "生日 740312",
        "生日：１９８５年３月１２日",
        "DOB: 03/12/1985",
        "D.O.B. 19850312",
        "date of birth 12 Mar 1985",
        "born on March 12, 1985",
        "Birthday: 12th March 1985",
    ],
)
def test_birth_dates_after_a_cue(text: str) -> None:
    assert scan(text) == {"birth_date": 1}


@pytest.mark.parametrize(
    "text",
    [
        "出生體重 3200 g",
        "出生率逐年下降，2024 年只剩 13 萬",
        "民國113年健保給付修正",
        "生日快樂！",
        "2024/03/12 接受手術",
        "born in 1985",
        "出生年 1985",
    ],
)
def test_dates_without_a_birth_cue_or_a_full_date(text: str) -> None:
    assert scan(text) == {}


# --- email ------------------------------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "text", ["聯絡 nobody@example.test", "first.last+tag@mail.example.org", full_width(FAKE_EMAIL)]
)
def test_email_addresses(text: str) -> None:
    assert scan(text) == {"email": 1}


# --- names ------------------------------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "text",
    [
        "姓名：王小明",
        "病人姓名 陳大同",
        "名字是林小華",
        "病人王小明先生術後第三天",
        "王小明先生，65 歲，直腸癌",
        "陳小美女士今天回診",
        "這位李大同阿伯很配合",
        "歐陽小美小姐",
        "患者林志明，65歲",
        "病人張小芬（女）",
        "病患黃大明 72 y/o",
        "個案吳小玲女性",
    ],
)
def test_names_in_patient_shapes(text: str) -> None:
    assert scan(text) == {"patient_name": 1}


@pytest.mark.parametrize(
    "text",
    [
        "黃醫師的經驗很值得參考",
        "王教授上週的演講",
        "感謝林主任、陳醫師分享 TaTME 經驗",
        "王先生術後第三天出現發燒",  # a surname and a title only
        "林阿姨說傷口不痛了",
        "病人王先生 70 歲，主訴血便",
        "今天門診一位林姓阿嬤 80 歲",
        "病人宋大哥 50 歲",
        "患者陳述 65 歲時開始便血",
        "病人高齡 85 歲合併心衰竭",
        "病人黃疸，女性",
        "病人曾於 2023 年接受右半結腸切除",
        "患者許多為 70 歲以上",
        "病人王小明術後恢復良好",  # documented gap: a name with no title, age or label
    ],
)
def test_text_that_is_not_a_patient_name(text: str) -> None:
    assert scan(text) == {}


# --- what must pass ---------------------------------------------------------------------------------------------------

CLEAN = [
    "10.1056/NEJMoa2034577",
    "https://doi.org/10.1056/NEJMoa2034577",
    "PMID: 34567890",
    "https://pubmed.ncbi.nlm.nih.gov/34567890/",
    "2024 年 ASCO 年會",
    "民國113年",
    "p < 0.001",
    "p=0.03",
    "n = 1234",
    "共 1520 例",
    "完全緩解率 28.5%，3 年 DFS 76.4% vs 69.2%",
    "HR 0.72, 95% CI 0.61-0.85",
    "HR 0.72（95% CI 0.61–0.85）",
    "oxaliplatin 85 mg/m2 q2w，capecitabine 1000 mg/m2 bid d1-14",
    "bevacizumab 5 mg/kg、cetuximab 400 mg/m2 loading 後 250 mg/m2 weekly",
    "短程放療 25 Gy/5 次，長程 50.4 Gy/28 次",
    "cT3N1M0，pT3N0 (0/24)，ypT0N0",
    "stage IIIB (T3N1bM0)",
    "KRAS G12C、BRAF V600E、MSI-H/dMMR",
    "ICD-10 C20, C18.7, K57.30, K50.90",
    "NCT04303780",
    "ClinicalTrials.gov: NCT04303780, jRCT2031210123, ChiCTR2000029308, ISRCTN04536789",
    "https://clinicaltrials.gov/study/NCT04303780",
    "https://example.org/forum/123456?page=2#post-0912345",
    "CEA 2.1 ng/mL，CA19-9 35 U/mL",
    "WBC 15,000/μL，CRP 12.3 mg/dL",
    "腫瘤 4.5 x 3.2 cm，距肛門 5 cm",
    "2010-2020 年間",
    "05-10 mg",
    "黃醫師",
    "王教授",
    CASE,
    "林口長庚與高雄榮總的經驗：腹腔鏡 vs 達文西 LAR，吻合處滲漏率 8.2% vs 6.5%（p = 0.21），住院天數中位數 7 天（IQR 5-9）。",
    "病人術後第 3 天出現發燒 38.5°C，CT 顯示骨盆腔積液 4.5 x 3.2 cm，安排經皮引流，第 7 天出院。",
    "患者高齡 85 歲合併心衰竭，是否仍建議 Hartmann's procedure？",
    "病患在 2024/03/12 入院，2024/03/15 接受 ISR，病理 pT2N0。",
    "依 2023 NCCN Guidelines Version 4.2023 與 JSCCR 2022，cT4b 建議 neoadjuvant chemotherapy。",
    "全民健保自 113 年 3 月 1 日起給付，限 ECOG 0-1、RAS wild-type。",
    "門診時間：週二上午、週四下午，請先掛號。",
    "ERAS 流程：術前 2 小時可喝清流質，術後第 1 天下床。",
]


@pytest.mark.parametrize("text", CLEAN)
def test_clinical_and_bibliographic_text_passes(text: str) -> None:
    assert scan(text) == {}


def test_counts_add_up_per_category() -> None:
    text = f"病人王小明先生，{FAKE_ID}，{fake_id('B', '1', '1111111')}，電話 {FAKE_PHONE}，{FAKE_EMAIL}"
    assert scan(text) == {"national_id": 2, "phone": 1, "email": 1, "patient_name": 1}


def test_normalize() -> None:
    assert normalize("０９１２－３４５—６７８​") == "0912-345-678"
    assert normalize("ＡＢＣ：（１）") == "ABC:(1)"


def test_scan_is_fast_on_the_longest_post() -> None:
    import time

    text = (CASE + "\n") * 40  # about 5000 characters of clinical text
    started = time.perf_counter()
    for _ in range(20):
        assert scan(text) == {}
    assert (time.perf_counter() - started) / 20 < 0.05


# --- the reusable refusal ---------------------------------------------------------------------------------------------

#: Attributes every LogRecord carries on its own, plus the two a Formatter adds.
_LOG_RECORD_BUILTINS = frozenset(logging.LogRecord("", logging.INFO, "", 0, "", None, None).__dict__) | {
    "message",
    "asctime",
}


def logged_text(record: logging.LogRecord) -> str:
    """What the application wrote into `record`: the formatted message, every `extra` attribute, and the traceback
    and stack a handler would print with it (exc_info, a cached exc_text, stack_info).

    LogRecord's own runtime metadata (created, msecs, thread, process, ...) is left out: a timestamp such as
    `created=1796684841.9198568` contains "1985" by chance, which made the PHI checks below fail at random.
    """
    extras = {key: value for key, value in record.__dict__.items() if key not in _LOG_RECORD_BUILTINS}
    parts = [record.getMessage(), str(extras)]
    if record.exc_info:
        parts.append(logging.Formatter().formatException(record.exc_info))
    if record.exc_text:
        parts.append(record.exc_text)
    if record.stack_info:
        parts.append(record.stack_info)
    return " ".join(parts)


def test_logged_text_keeps_message_and_extras_but_not_runtime_metadata() -> None:
    logger = logging.getLogger("guthub_api.test")
    extra = {"where": "test.endpoint", "phi": {"phone": 1}, "note": "生日 1985/03/12"}
    record = logger.makeRecord(
        logger.name, logging.INFO, __file__, 1, "patient %s", ("data refused",), None, extra=extra
    )
    record.created = 1796684841.9198568  # this record only; the logging clock is untouched
    record.message = record.getMessage()  # as a Formatter would set it
    text = logged_text(record)
    for part in ("patient data refused", "test.endpoint", "'phone': 1", "1985/03/12"):
        assert part in text
    for key in ("created", "msecs", "relativeCreated", "thread", "process", "pathname", "lineno", "message"):
        assert key not in text
    assert "9198568" not in text


def test_logged_text_keeps_a_traceback_and_a_stack() -> None:
    logger = logging.getLogger("guthub_api.test")
    try:
        raise ValueError(f"refused {FAKE_PHONE}")
    except ValueError:
        raised = logger.makeRecord(logger.name, logging.ERROR, __file__, 1, "failed", (), sys.exc_info())
    assert FAKE_PHONE in logged_text(raised)
    cached = logger.makeRecord(logger.name, logging.ERROR, __file__, 1, "failed", (), None)
    cached.exc_text = (
        f"Traceback (most recent call last):\nValueError: refused {FAKE_EMAIL}"  # as a Formatter caches it
    )
    assert FAKE_EMAIL in logged_text(cached)
    stacked = logger.makeRecord(logger.name, logging.INFO, __file__, 1, "here", (), None, sinfo=f"Stack: {FAKE_ID}")
    assert FAKE_ID in logged_text(stacked)


def test_reject_if_phi_raises_one_generic_422_and_logs_counts_only(caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.INFO, logger="guthub_api")
    with pytest.raises(HTTPException) as raised:
        reject_if_phi("clean title", None, f"聯絡 {FAKE_PHONE}，{FAKE_EMAIL}", where="test.endpoint")
    assert raised.value.status_code == 422
    assert raised.value.detail == MESSAGE
    [record] = [r for r in caplog.records if r.getMessage() == "patient data refused"]
    assert record.__dict__["where"] == "test.endpoint"
    assert record.__dict__["phi"] == {"phone": 1, "email": 1}
    logged = logged_text(record)
    for secret in (FAKE_PHONE, "0900135246", FAKE_EMAIL, "example.test"):
        assert secret not in logged


def test_reject_if_phi_is_silent_on_clean_text(caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.INFO, logger="guthub_api")
    reject_if_phi(*CLEAN, None, "", where="test.endpoint")
    assert caplog.records == []


# --- every public-text endpoint, without a database -------------------------------------------------------------------


class _NoDatabase:
    def __getattr__(self, _name: str) -> Any:
        raise AssertionError("the database was used before the screen ran")


def _no_database() -> Iterator[_NoDatabase]:
    yield _NoDatabase()


@pytest.fixture
def api() -> Iterator[TestClient]:
    app = create_app(Settings(environment="test"))
    app.dependency_overrides[get_conn] = _no_database
    app.dependency_overrides[forum_member] = lambda: User(id=UUID(int=1))
    app.dependency_overrides[current_user] = lambda: User(id=UUID(int=2))
    app.dependency_overrides[require_admin] = lambda: User(id=UUID(int=3))
    with TestClient(app) as client:
        yield client


POST_ID = "00000000-0000-0000-0000-000000000003"


def public_text_requests(text: str) -> list[tuple[str, str, dict[str, Any]]]:
    """Each endpoint that stores public text, once per text field, with `text` in that field."""
    return [
        ("post", "/forum/threads", {"title": text, "body": "術後追蹤", "anonymous": False}),
        ("post", "/forum/threads", {"title": "術後追蹤", "body": text, "anonymous": True}),
        ("post", f"/forum/threads/{POST_ID}/posts", {"body": text, "anonymous": False}),
        ("patch", f"/forum/posts/{POST_ID}", {"body": text}),
        ("patch", f"/forum/posts/{POST_ID}", {"body": "術後追蹤", "title": text}),
        ("post", "/papers/some-paper/comments", {"body": text, "anonymous": False}),
        ("patch", f"/comments/{POST_ID}", {"body": text}),
        # A correction summary is public too (Q2 #397), though only admins write it.
        ("post", "/admin/corrections", {"targetKind": "paper", "targetId": "x", "kind": "corrected", "summary": text}),
    ]


@pytest.mark.parametrize(
    ("identifier", "secrets"),
    [
        (FAKE_ID, [FAKE_ID]),
        (full_width(FAKE_ID), [FAKE_ID, full_width(FAKE_ID)]),
        ("病歷號：12345678", ["12345678"]),
        (FAKE_PHONE, [FAKE_PHONE, "0900135246"]),
        ("生日 1985/03/12", ["1985/03/12", "1985"]),
        (FAKE_EMAIL, [FAKE_EMAIL]),
        ("病人王小明先生", ["王小明"]),
    ],
)
def test_every_public_text_endpoint_refuses_before_touching_the_database(
    api: TestClient,
    caplog: pytest.LogCaptureFixture,
    monkeypatch: pytest.MonkeyPatch,
    identifier: str,
    secrets: list[str],
) -> None:
    # The response and the log carry a request id. A random one sometimes held "1985" and failed the birthday case
    # (#441), so ids here are hex letters only: no digit, so no secret can appear in one by chance. The PHI
    # assertions below are unchanged.
    monkeypatch.setattr(errors, "uuid4", lambda: UUID("abcdefab-cdef-4bcd-afab-cdefabcdefab"))
    caplog.set_level(logging.DEBUG)
    text = f"想請教大家這個個案：{identifier}，術後第三天發燒。"
    for method, path, payload in public_text_requests(text):
        response = api.request(method, f"{API_PREFIX}{path}", json=payload)
        assert response.status_code == 422, (method, path, response.text)
        error = response.json()["error"]
        assert error["code"] == "validation_error"
        assert error["message"] == MESSAGE
        assert set(error) == {"code", "message", "requestId"}  # no position, no category, no echo
        assert error["requestId"] == "abcdefabcdef4bcdafabcdefabcdefab"  # the fixed id was used (#441)
        assert response.headers["Cache-Control"] == "no-store"
        for secret in secrets:
            assert secret not in response.text
    logged = " ".join(logged_text(r) for r in caplog.records)
    for secret in secrets:
        assert secret not in logged
    refusals = [r for r in caplog.records if r.getMessage() == "patient data refused"]
    assert len(refusals) == len(public_text_requests(text))
    assert {r.__dict__["where"] for r in refusals} == {
        "forum.create_thread",
        "forum.create_reply",
        "forum.update_post",
        "comments.create",
        "comments.update",
        "corrections.create",
    }


def test_clean_text_goes_on_to_the_database(api: TestClient) -> None:
    # Short enough for a title (120 characters), so only the database stands in the way.
    for method, path, payload in public_text_requests(
        "cT3N1M0 直腸癌，TNT 後 cCR，CEA 2.1 ng/mL，HR 0.72 (95% CI 0.61-0.85)"
    ):
        with pytest.raises(AssertionError, match="the database was used"):
            api.request(method, f"{API_PREFIX}{path}", json=payload)
