"""Public CLI and real OTLP response checks. All data is synthetic."""

import io
import json
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path

from audit import KEY, TRIGGER, main, parse_export, summarize

HERE = Path(__file__).resolve().parent
EXAMPLE = (HERE / "examples/complete.json").read_bytes()
LOSSY = (HERE / "examples/lossy.json").read_bytes()


class AuditTests(unittest.TestCase):
    def setUp(self):
        self.export = parse_export(EXAMPLE)
        self.tool = self.export.resource_spans[0].scope_spans[0].spans[0]
        self.a, self.b = self.tool.links

    def cli(self, raw, *args):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "trace"
            path.write_bytes(raw)
            out, err = io.StringIO(), io.StringIO()
            with redirect_stdout(out), redirect_stderr(err):
                code = main([str(path), *args])
        self.assertNotIn("sensitive-example", out.getvalue() + err.getvalue())
        return code, json.loads(out.getvalue()) if out.getvalue() else None

    def test_projection_matches_in_both_encodings(self):
        for raw, expected, code in [
            (EXAMPLE, "single_recorded", 0),
            (LOSSY, "observed_only", 1),
        ]:
            with self.subTest(expected):
                wire = parse_export(raw).SerializeToString()
                actual = self.cli(raw, "--require-single")
                self.assertEqual(
                    actual, self.cli(wire, "--protobuf", "--require-single")
                )
                self.assertEqual(actual[0], code)
                self.assertEqual(actual[1][expected], 1)
                self.assertEqual(self.cli(raw)[0], 0)

    def test_lost_link(self):
        self.tool.dropped_links_count = 1
        self.assertEqual(summarize(self.export)["observed_only"], 1)

    def test_loss_on_marked_link_does_not_hide_another_target(self):
        self.b.dropped_attributes_count = 1
        self.assertEqual(summarize(self.export)["single_recorded"], 1)

    def test_no_marker(self):
        self.b.attributes.clear()
        self.assertEqual(summarize(self.export)["unknown"], 1)

    def test_deduplicate_by_trace_and_span(self):
        duplicate = self.tool.links.add()
        duplicate.CopyFrom(self.b)
        self.assertEqual(summarize(self.export)["single_recorded"], 1)
        duplicate.trace_id = b"x" * 16
        self.assertEqual(summarize(self.export)["multiple_recorded"], 1)

    def test_multiple_scopes_and_unrelated_spans(self):
        scope = self.export.resource_spans.add().scope_spans.add()
        scope.spans.add().CopyFrom(self.tool)
        scope.spans.add().name = "execute_tool fake"
        self.assertEqual(summarize(self.export)["tool_spans"], 2)

    def test_expected_count(self):
        self.assertEqual(self.cli(EXAMPLE, "--expect-tools", "1")[0], 0)
        self.assertEqual(self.cli(EXAMPLE, "--expect-tools", "2")[0], 1)

    def test_no_detected_tools_is_not_a_pass(self):
        for raw in [b'{"resourceSpans":[]}', EXAMPLE.replace(b"execute_tool", b"chat")]:
            self.assertEqual(self.cli(raw)[0], 2)

    def test_malformed_input_and_unusable_ids(self):
        for raw in [
            b"sensitive-example",
            b"null",
            b'{"resourceSpans":[42]}',
            EXAMPLE.replace(b"aaaaaaaaaaaaaaaa", b"0000000000000000"),
            EXAMPLE.replace(b"bbbbbbbbbbbbbbbb", b"sensitive-example"),
        ]:
            self.assertEqual(self.cli(raw), (2, None))

    def test_duplicate_markers_rejected(self):
        self.b.attributes.add(key=KEY).value.string_value = TRIGGER
        self.assertEqual(
            self.cli(self.export.SerializeToString(), "--protobuf"), (2, None)
        )

    def test_content_excluded_from_report(self):
        self.tool.attributes.add(
            key="gen_ai.tool.call.arguments"
        ).value.string_value = "sensitive-example"
        code, result = self.cli(self.export.SerializeToString(), "--protobuf")
        self.assertEqual(code, 0)
        self.assertEqual(
            result,
            {
                "tool_spans": 1,
                "single_recorded": 1,
                "observed_only": 0,
                "multiple_recorded": 0,
                "unknown": 0,
            },
        )
