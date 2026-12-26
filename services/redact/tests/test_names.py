"""The names Apple's model finds: how the text is cut for it, what is taken from its answer, and what is painted.

The helper is replaced by a script, so these run on a Mac without the model.

    uv run --project services/redact python -m unittest discover -s services/redact/tests
"""
import json
import pathlib
import tempfile
import unittest
from unittest import mock

from test_service import FakeOcr, data_uri, page  # first: it puts the service on the path

import jobs  # noqa: E402
import redaction  # noqa: E402
from aigw import document  # noqa: E402
from aigw_client.ocr import parse  # noqa: E402
from redaction import Names, Options  # noqa: E402
from redaction.names import pieces  # noqa: E402
from redaction.plan import named_hits, text_findings  # noqa: E402
from test_redaction import line  # noqa: E402


def helper(directory: str, script: str) -> pathlib.Path:
    path = pathlib.Path(directory) / "find-names"
    path.write_text(f"#!/bin/sh\n{script}\n", encoding="utf-8")
    path.chmod(0o755)
    return path


class Asking(unittest.TestCase):
    def test_the_text_is_cut_between_lines_and_nothing_is_lost(self):
        self.assertEqual(list(pieces("ab\ncd\nef", 5)), ["ab\ncd", "ef"])
        self.assertEqual(list(pieces("abcdefg\nh", 3)), ["abc", "def", "g\nh"])
        self.assertEqual(list(pieces("", 5)), [])

    def test_one_character_a_number_and_a_heading_are_not_taken_for_names(self):
        with tempfile.TemporaryDirectory() as directory:
            fake = helper(directory, """echo '{"names": ["王小明", "王", "1234", "姓名", "王小明"]}'""")
            self.assertEqual(redaction.find_names("x", fake), Names(("王小明",), True))

    def test_no_model_a_refusal_or_nonsense_says_the_text_was_not_looked_at(self):
        with tempfile.TemporaryDirectory() as directory:
            for script in ("exit 2", "exit 1", "echo not-json", "echo '[]'"):
                self.assertEqual(redaction.find_names("x", helper(directory, script)), Names((), False), script)
            self.assertEqual(redaction.find_names("x", pathlib.Path(directory) / "absent"), Names((), False))


class Painting(unittest.TestCase):
    def reading(self, *lines):
        body = {"choices": [{"finish_reason": "stop", "message": {"content": json.dumps(page(*lines))}}]}
        return parse(body, True)

    def spans(self, text, *names, others=()):
        return [text[h.start:h.end] for h in named_hits(text, names, others)]

    def test_every_place_a_name_stands_is_a_hit(self):
        self.assertEqual(self.spans("王小明與王小明", "王小明", "小明"), ["王小明", "王小明"])
        self.assertEqual(self.spans("Ann wrote the Annual report", "Ann"), ["Ann"])
        self.assertEqual(self.spans("Ａｍｙ簽收", "Amy"), ["Ａｍｙ"])

    def test_a_name_a_rule_found_is_not_counted_twice(self):
        out = text_findings(self.reading(line("姓名：王小明")), Options(), names=("王小明",))
        self.assertEqual([f.kind for f in out], ["name"])

    def test_names_are_painted_only_when_names_are_asked_for(self):
        reading = self.reading(line("本案由王小明覆核"))
        self.assertEqual([f.kind for f in text_findings(reading, Options(), names=("王小明",))], ["name"])
        self.assertEqual(text_findings(reading, Options(entities=("tw_id",)), names=("王小明",)), [])


class Served(unittest.TestCase):
    def run_job(self, names: Names | None, entities=redaction.ENTITIES, on=True):
        server = FakeOcr(page(line("本案由王小明覆核")))
        self.addCleanup(server.close)
        job = jobs.Job(data_uri(), "pp-ocr", Options(entities=entities), dry_run=True)
        with mock.patch.object(jobs, "OCR_URL", server.url), mock.patch.object(jobs, "NAME_MODEL", on), \
                mock.patch.object(redaction, "find_names", return_value=names) as asked:
            return jobs.run(job), asked

    def test_the_answer_says_that_the_model_looked(self):
        answer, asked = self.run_job(Names(("王小明",), True))
        self.assertEqual((answer["counts"], answer["name_model"]), ({"name": 1}, True))
        asked.assert_called_once_with("本案由王小明覆核")

    def test_without_the_model_the_rules_still_run_and_the_answer_says_so(self):
        answer, _ = self.run_job(Names((), False))
        self.assertEqual(answer["name_model"], False)
        self.assertEqual(document.redacted(answer, data_uri())["warnings"], [{"page": 1, "code": "names_unchecked"}])
        answer, asked = self.run_job(None, on=False)
        self.assertEqual(answer["name_model"], False)
        asked.assert_not_called()

    def test_a_request_without_names_does_not_ask(self):
        answer, asked = self.run_job(None, entities=("tw_id",))
        self.assertIsNone(answer["name_model"])
        self.assertEqual(document.redacted(answer, data_uri())["warnings"], [])
        asked.assert_not_called()


if __name__ == "__main__":
    unittest.main()
