from datetime import date

import pytest

from pipeline import core_facts, verifier


PUB = date(2026, 12, 8)
KATHMANDU_POST = "The Play-off resumes on Wednesday. Namibia have their third fixture on Thursday."
ONLINEKHABAR = ("Nepal A lost to Bahrain by 6 runs in a match played on Tuesday. "
                "They will play the Maldives on Wednesday.")
RATOPATI = "Nepal is in third place, with 2 points from 2 games."


def corpus(text, published=PUB):
    return core_facts.corpus_for_sources(
        [{"text": text, "date": published.isoformat()}], article_date=PUB)


@pytest.mark.parametrize(("source", "draft"), [
    (KATHMANDU_POST, "The Play-off resumes on Wednesday, December 9. "
                     "Namibia have their third fixture on Thursday, December 10."),
    (ONLINEKHABAR, "Nepal A lost to Bahrain by 6 runs in a match played on Tuesday, December 8. "
                   "They will play the Maldives on Wednesday, December 9."),
])
def test_sports_draft_dates(source, draft):
    assert core_facts.sentence_date_status(draft, corpus(source))[1]


@pytest.mark.parametrize(("source", "draft", "kind"), [
    (KATHMANDU_POST, "The Play-off resumes on Wednesday, December 10.", "weekday"),
    (KATHMANDU_POST, "The Play-off resumed on Wednesday, December 2.", "date"),
    ("The Play-off resumes soon.", "The Play-off resumes on December 9.", "date"),
    ("The match was played on Friday.", "The match was played on December 11.", "date"),
    ("The match is scheduled for Friday.", "The match is scheduled for December 4.", "date"),
])
def test_wrong_or_unsourced_dates(source, draft, kind):
    assert kind in {f["kind"] for f in core_facts.sentence_date_status(draft, corpus(source))[2]}


@pytest.mark.parametrize("day", [4, 11])
def test_ambiguous_weekday_can_support_either_occurrence(day):
    draft = f"The fixture is on Friday, December {day}."
    assert core_facts.sentence_date_status(draft, corpus("The fixture is on Friday."))[1]


def test_weekdays_use_each_sources_publication_date():
    sources = [{"text": "The match will resume on Wednesday.", "date": "2026-12-01"},
               {"text": "The standings were updated.", "date": "2026-12-08"}]
    facts = core_facts.corpus_for_sources(sources, article_date=PUB)
    assert core_facts.sentence_date_status("The match resumed on December 2.", facts)[1]
    assert not core_facts.sentence_date_status("The match resumed on December 9.", facts)[1]


def test_number_words_and_ordinals_match_sources_and_claims():
    draft = {"html": "<p>Nepal won by 12 runs.</p>", "claims": [{"text": "Nepal won by twelve runs."}]}
    assert verifier.find_unclaimed(draft) == []
    assert core_facts.sentence_date_status("Nepal third on two points.", corpus(RATOPATI))[0]
    assert core_facts.sentence_date_status("Nepal 3rd on 2 points.", corpus(RATOPATI))[0]
    assert core_facts.sentence_date_status("Nepal won 2-1.", corpus("Nepal won two to one."))[0]

    assert core_facts.extract_numbers("First, two teams play. One has four points.") == []
    draft["html"] = "<p>Nepal third on four points.</p>"
    assert verifier.find_unclaimed(draft) == []
    findings = core_facts.sentence_date_status("Nepal 4th on two points.", corpus(RATOPATI))[2]
    assert any(f["kind"] == "number" and f["found"] == "4th" for f in findings)
