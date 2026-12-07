"""Command line: python -m app.parsing batch <folder> --out <result folder>."""

from __future__ import annotations

import json
import logging
import shutil
from pathlib import Path

import pytest

from app.models.findings import IngestResult
from app.parsing.__main__ import main
from app.parsing.batch import detect_language, find_documents, masked_form

ROOT = Path(__file__).resolve().parents[2]
KOREAN = ROOT / "tests/fixtures/rag_ko/sample_bakery_sop.md"
SOURCES = {
    language: ROOT / f"tests/fixtures/rag/sample_bakery_sop.{language}.md"
    for language in ("vi", "en", "zh")
}


def _korean(root: Path, name: str) -> None:
    folder = root / name
    folder.mkdir(parents=True)
    shutil.copy(KOREAN, folder / "rag.md")
    (folder / "figure_1.png").write_bytes(b"not read")


def _translated(root: Path, name: str, language: str, with_source: bool = True) -> None:
    folder = root / name
    folder.mkdir(parents=True)
    shutil.copy(KOREAN, folder / "rag_ko.md")
    if with_source:
        shutil.copy(SOURCES[language], folder / "rag.md")


def _run(caplog, *argv: str) -> int:
    with caplog.at_level(logging.DEBUG):
        return main(["batch", *argv])


def _summary(out: Path) -> dict:
    return json.loads((out / "summary.json").read_text("utf-8"))


@pytest.mark.parametrize("language", ["vi", "en", "zh"])
def test_the_language_of_a_sample_is_detected(language):
    assert detect_language(SOURCES[language].read_text("utf-8")) == language


def test_korean_is_detected_and_too_little_text_decides_nothing():
    assert detect_language(KOREAN.read_text("utf-8")) == "ko"
    assert detect_language("") is None
    assert detect_language("Temperature 180 C") is None


def test_mixed_text_decides_nothing():
    half = "가나다라마바사아자차" * 2 + "the quick brown fox jumps over the lazy dog " * 6
    assert detect_language(half) is None  # some Hangul, not enough of it


def test_documents_are_found_in_order_at_any_depth(tmp_path):
    _korean(tmp_path, "b")
    _korean(tmp_path, "a/inner")
    (tmp_path / "empty").mkdir()
    assert find_documents(tmp_path) == [tmp_path / "a/inner", tmp_path / "b"]


def test_a_folder_of_korean_and_translated_documents(caplog, tmp_path):
    root, out = tmp_path / "in", tmp_path / "out"
    _korean(root, "doc-korean")
    _translated(root, "doc-vietnamese", "vi")
    _translated(root, "doc-chinese", "zh")
    assert _run(caplog, str(root), "--out", str(out)) == 0

    summary = _summary(out)
    assert summary["documents"] == 3
    assert summary["statuses"] == {"OK": 3}
    by_number = {entry["number"]: entry for entry in summary["entries"]}
    assert [by_number[n]["original_language"] for n in (1, 2, 3)] == ["zh", "ko", "vi"]
    assert [by_number[n]["language_from"] for n in (1, 2, 3)] == [
        "detected",
        "file names",
        "detected",
    ]
    assert by_number[2]["kind"] == "korean" and by_number[1]["kind"] == "translated"
    assert by_number[1]["elements"] == 49
    assert by_number[1]["findings"] == {"IMAGE_PRESENT": 6}

    names = json.loads((out / "names.json").read_text("utf-8"))
    assert names == {"001": "doc-chinese", "002": "doc-korean", "003": "doc-vietnamese"}
    result = IngestResult.model_validate_json((out / "001.json").read_bytes())
    assert result.status == "OK" and len(result.documents) == 2


def test_the_summary_and_the_log_hold_no_name(caplog, tmp_path):
    root, out = tmp_path / "in", tmp_path / "out"
    _korean(root, "secret-name")
    _run(caplog, str(root), "--out", str(out))
    assert "secret-name" not in (out / "summary.json").read_text("utf-8")
    assert "secret-name" not in caplog.text


def test_a_given_language_is_used_and_no_source_needs_review(caplog, tmp_path):
    root, out = tmp_path / "in", tmp_path / "out"
    _translated(root, "doc", "vi", with_source=False)
    assert _run(caplog, str(root), "--out", str(out), "--original-language", "vi") == 1
    (entry,) = _summary(out)["entries"]
    assert entry["status"] == "REVIEW_REQUIRED"
    assert entry["language_from"] == "given"
    assert entry["findings"]["SOURCE_NOT_PROVIDED"] == 1


def test_a_translation_without_a_known_language_is_skipped(caplog, tmp_path):
    root, out = tmp_path / "in", tmp_path / "out"
    _translated(root, "doc", "vi", with_source=False)
    _korean(root, "korean")
    assert _run(caplog, str(root), "--out", str(out)) == 2
    first, second = _summary(out)["entries"]
    assert (first["status"], first["reason"]) == ("SKIPPED", "LANGUAGE_UNKNOWN")
    assert second["status"] == "OK"  # the other documents are still read
    assert not (out / "001.json").exists()


def test_a_source_in_korean_beside_a_translation_is_skipped(caplog, tmp_path):
    root, out = tmp_path / "in", tmp_path / "out"
    folder = root / "doc"
    folder.mkdir(parents=True)
    shutil.copy(KOREAN, folder / "rag_ko.md")
    shutil.copy(KOREAN, folder / "rag.md")
    assert _run(caplog, str(root), "--out", str(out)) == 2
    assert _summary(out)["entries"][0]["reason"] == "LANGUAGE_UNKNOWN"


def test_a_foreign_document_without_a_translation_is_skipped(caplog, tmp_path):
    root, out = tmp_path / "in", tmp_path / "out"
    folder = root / "doc"
    folder.mkdir(parents=True)
    shutil.copy(SOURCES["en"], folder / "rag.md")
    assert _run(caplog, str(root), "--out", str(out)) == 2
    (entry,) = _summary(out)["entries"]
    assert (entry["status"], entry["reason"]) == ("SKIPPED", "TRANSLATION_MISSING")
    assert entry["original_language"] == "en"


def test_a_file_that_cannot_be_read_fails_its_document_only(caplog, tmp_path):
    root, out = tmp_path / "in", tmp_path / "out"
    (root / "bad").mkdir(parents=True)
    (root / "bad" / "rag.md").write_bytes(b"\xff\xfe not utf-8 \xff")
    _korean(root, "good")
    assert _run(caplog, str(root), "--out", str(out)) == 2
    first, second = _summary(out)["entries"]
    assert first["status"] == "FAILED" and first["reason"] is not None
    assert second["status"] == "OK"


def test_no_document_is_exit_code_2(caplog, tmp_path):
    (tmp_path / "in" / "doc").mkdir(parents=True)
    (tmp_path / "in" / "doc" / "other-name.md").write_text("text", "utf-8")
    assert _run(caplog, str(tmp_path / "in"), "--out", str(tmp_path / "out")) == 2
    assert "no file named rag.md or rag_ko.md under the folder (1 .md files" in caplog.text
    assert "other-name" not in caplog.text
    assert _run(caplog, str(tmp_path / "missing"), "--out", str(tmp_path / "out")) == 2
    assert "the folder was not found" in caplog.text
    assert not (tmp_path / "out").exists()


def test_the_single_document_command_still_works(tmp_path):
    out = tmp_path / "one.json"
    argv = [str(KOREAN), "--doc-id", "D", "--version", "1", "--original-language", "ko"]
    assert main([*argv, "--out", str(out)]) == 0
    assert out.is_file()


def test_the_summary_says_which_rule_left_a_line_alone(caplog, tmp_path):
    root, out = tmp_path / "in", tmp_path / "out"
    folder = root / "doc"
    folder.mkdir(parents=True)
    lines = [
        "[PAGE 1]",
        "# 1. 제목",
        "본문 한 줄",
        "---",
        "```",
        "> 글로 읽는 줄",
        "<div>",
        "<!-- 주석 -->",
        "| 표가 아닌 줄 |",
        "#제목이 아닌 줄",
        "[PAGE 2] 뒤에 글",
        "![](그림.png)",
        "2024. 5. 1 시행",
        "--",
    ]
    (folder / "rag.md").write_bytes("\n".join(lines).encode("utf-8"))
    assert _run(caplog, str(root), "--out", str(out)) == 1

    summary = _summary(out)
    expected = {
        "code_fence": 1,
        "dash_line": 1,
        "heading_like": 1,
        "html_comment": 1,
        "html_tag": 1,
        "image_like": 1,
        "number_dot_number": 1,
        "page_marker_like": 1,
        "pipe_line": 1,
        "rule_line": 1,
    }
    assert summary["unclassified"] == expected
    assert summary["entries"][0]["unclassified"] == expected
    assert summary["findings"]["UNCLASSIFIED_LINE"] == sum(expected.values())
    assert "unclassified: code_fence=1" in caplog.text
    assert "주석" not in caplog.text and "주석" not in (out / "summary.json").read_text("utf-8")


def test_a_folder_without_such_lines_has_an_empty_count(caplog, tmp_path):
    root, out = tmp_path / "in", tmp_path / "out"
    _korean(root, "doc")
    assert _run(caplog, str(root), "--out", str(out)) == 0
    assert _summary(out)["unclassified"] == {}
    assert "unclassified:" not in caplog.text


def test_the_form_of_a_page_like_line_is_shown_without_its_text(caplog, tmp_path):
    root, out = tmp_path / "in", tmp_path / "out"
    folder = root / "doc"
    folder.mkdir(parents=True)
    lines = [
        "[PAGE 1]",
        "![Page 1](<images/page_000.png>)",
        "본문",
        "![Page 2](<images/page_001.png>)",
        "[PAGE 3] 비밀 글",
    ]
    (folder / "rag.md").write_bytes("\n".join(lines).encode("utf-8"))
    assert _run(caplog, str(root), "--out", str(out)) == 1

    summary = _summary(out)
    assert summary["page_like_forms"] == {
        "![Aaaa 9](<aaaaaa/aaaa_999.aaa>)": 2,
        "[AAAA 9] aa a": 1,
    }
    assert summary["page_like_first"] == "![Aaaa 1](<aaaaaa/aaaa_000.aaa>)"
    assert "page_marker_like form (2 lines): ![Aaaa 9](<aaaaaa/aaaa_999.aaa>)" in caplog.text
    assert "first picture line: ![Aaaa 1](<aaaaaa/aaaa_000.aaa>)" in caplog.text
    assert "비밀" not in caplog.text and "images" not in caplog.text


def test_masked_form_keeps_only_the_build_of_a_line():
    assert masked_form("![page 12](Page012.PNG)") == "![aaaa 99](Aaaa999.AAA)"
    assert masked_form("온도 ２５℃", keep_digits=True) == "aa 99?"
