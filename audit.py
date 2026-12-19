"""Inspect proposed GenAI trigger markers in a local OTLP trace export."""

import argparse
import base64
import json
import sys
from collections import Counter
from pathlib import Path

from google.protobuf.json_format import ParseDict, ParseError
from google.protobuf.message import DecodeError
from opentelemetry.proto.collector.trace.v1.trace_service_pb2 import (
    ExportTraceServiceRequest,
)

KEY = "gen_ai.attribution.link_type"  # Experimental proposal, OpenTelemetry GenAI #370.
TRIGGER = "CAUSED_BY_GENERATION"
OPERATION = "gen_ai.operation.name"
VERDICTS = ("single_recorded", "observed_only", "multiple_recorded", "unknown")


def string_attr(attributes, name):
    values = [item.value for item in attributes if item.key == name]
    if not values:
        return None
    if len(values) != 1 or not values[0].HasField("string_value"):
        raise ValueError("ambiguous attribute")
    return values[0].string_value


def classify(span):
    """Count distinct marked targets, even when the target spans arrived separately."""
    targets = set()
    gap = bool(span.dropped_links_count)
    for link in span.links:
        if (
            len(link.trace_id) != 16
            or not any(link.trace_id)
            or len(link.span_id) != 8
            or not any(link.span_id)
        ):
            raise ValueError("invalid link target")
        if string_attr(link.attributes, KEY) == TRIGGER:
            targets.add((link.trace_id, link.span_id))
        elif link.dropped_attributes_count:
            # One of the missing attributes could have been the marker.
            gap = True
    if not targets:
        verdict = "unknown"
    elif len(targets) > 1:
        verdict = "multiple_recorded"
    elif gap:
        verdict = "observed_only"
    else:
        verdict = "single_recorded"
    return verdict, targets


def spans(request):
    for resource in request.resource_spans:
        for scope in resource.scope_spans:
            yield from scope.spans


def summarize(request):
    counts = Counter(dict.fromkeys(VERDICTS, 0))
    for span in spans(request):
        if string_attr(span.attributes, OPERATION) == "execute_tool":
            counts[classify(span)[0]] += 1
    return dict(tool_spans=counts.total(), **counts)


def parse_export(raw, binary=False):
    if binary:
        return ExportTraceServiceRequest.FromString(raw)
    doc = json.loads(raw)
    # OTLP JSON encodes IDs as hex. The Protobuf JSON decoder expects base64.
    for resource in doc["resourceSpans"]:
        for scope in resource.get("scopeSpans", []):
            for span in scope.get("spans", []):
                for record in [span, *span.get("links", [])]:
                    for key in ("traceId", "spanId", "parentSpanId"):
                        if key in record:
                            value = bytes.fromhex(record[key])
                            record[key] = base64.b64encode(value).decode("ascii")
    return ParseDict(doc, ExportTraceServiceRequest(), ignore_unknown_fields=True)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("file", type=Path, help="one OTLP ExportTraceServiceRequest")
    parser.add_argument(
        "--protobuf", action="store_true", help="read raw binary instead of JSON"
    )
    parser.add_argument(
        "--require-single",
        action="store_true",
        help="fail unless every detected tool span has one recorded target without a visible gap",
    )
    parser.add_argument(
        "--expect-tools",
        type=int,
        metavar="N",
        help="fail if the export contains a different number of detected tool spans",
    )
    options = parser.parse_args(argv)
    if options.expect_tools is not None and options.expect_tools < 1:
        parser.error("--expect-tools requires a positive count")
    try:
        report = summarize(parse_export(options.file.read_bytes(), options.protobuf))
    except (
        OSError,
        DecodeError,
        ParseError,
        ValueError,
        TypeError,
        AttributeError,
        KeyError,
        RecursionError,
    ):
        # A protobuf error can include the original input. Never copy it to a CI log.
        print(
            "Cannot read this OTLP export. Check the encoding and link fields.",
            file=sys.stderr,
        )
        return 2
    print(json.dumps(report))
    if not report["tool_spans"]:
        return 2
    if (
        options.expect_tools is not None
        and report["tool_spans"] != options.expect_tools
    ):
        return 1
    return int(
        options.require_single and report["single_recorded"] != report["tool_spans"]
    )


if __name__ == "__main__":
    sys.exit(main())
