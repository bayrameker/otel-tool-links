"""Measure whether a proposed GenAI trigger link survives two SDKs' OTLP paths."""

import base64
import itertools
import json
import logging
import os
import subprocess
from collections import Counter, defaultdict
from pathlib import Path

from opentelemetry.exporter.otlp.proto.common.trace_encoder import encode_spans
from opentelemetry.proto.collector.trace.v1.trace_service_pb2 import (
    ExportTraceServiceRequest,
)
from opentelemetry.proto.trace.v1.trace_pb2 import Span
from opentelemetry.sdk.trace import SpanLimits, TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
from opentelemetry.trace import Link, set_span_in_context

from audit import KEY, TRIGGER, classify, spans

HERE = Path(__file__).resolve().parent
TOOL = {
    "gen_ai.operation.name": "execute_tool",
    "gen_ai.tool.name": "lookup",
    "gen_ai.tool.call.id": "call_42",
}
LIMITS = [None, *itertools.product((0, 1, 2), repeat=2)]


def recipe(trigger, placement, limits):
    # The alternative link is generic. Balance attribute counts so a dropped
    # attribute count alone cannot identify the original trigger.
    links = []
    for label in "AB":
        tag = {KEY: TRIGGER} if label in trigger else {"lab.context": "related"}
        extra = {"lab.channel": "local"}
        if placement == "first":
            tag = {**tag, **extra}
        elif placement == "last" or (placement == "mixed" and label == "A"):
            tag = {**extra, **tag}
        elif placement == "boundary" and label == "A":
            tag = {**{f"lab.field.{i}": "local" for i in range(128)}, **tag}
        links.append(tag)
    return dict(tool=TOOL, links=links, limits=limits)


def emit_python(spec):
    limit = spec["limits"]
    limits = (
        SpanLimits()
        if limit is None
        else SpanLimits(max_links=limit[0], max_link_attributes=limit[1])
    )
    provider = TracerProvider(span_limits=limits, shutdown_on_exit=False)
    sink = InMemorySpanExporter()
    provider.add_span_processor(SimpleSpanProcessor(sink))
    tracer = provider.get_tracer("tool-link-lab")
    root = tracer.start_span("invoke_agent")
    ctx = set_span_in_context(root)
    links = []
    for attrs in spec["links"]:
        chat = tracer.start_span(
            "chat", context=ctx, attributes={"gen_ai.operation.name": "chat"}
        )
        chat.end()
        links.append(Link(chat.get_span_context(), attrs))
    tracer.start_span(
        "execute_tool lookup", context=ctx, links=links, attributes=spec["tool"]
    ).end()
    root.end()
    wire = encode_spans(sink.get_finished_spans()).SerializeToString()
    provider.shutdown()
    return wire


def emit_js(specs):
    result = subprocess.run(
        ["node", str(HERE / "emit.mjs")],
        input=json.dumps(specs),
        capture_output=True,
        text=True,
    )
    if result.returncode:
        raise RuntimeError(result.stderr)
    return [base64.b64decode(item) for item in json.loads(result.stdout)]


def project(wire, *, targets_only=False):
    # A and B label the two chat spans in emission order, never their relevance.
    data = ExportTraceServiceRequest.FromString(wire)
    batch = list(spans(data))
    assert [s.name for s in batch] == [
        "chat",
        "chat",
        "execute_tool lookup",
        "invoke_agent",
    ]
    a, b, tool, root = batch
    assert all(
        s.trace_id == root.trace_id and s.parent_span_id == root.span_id
        for s in (a, b, tool)
    )
    assert {x.key: x.value.string_value for x in tool.attributes} == TOOL
    ids = {(s.trace_id, s.span_id): name for name, s in zip("AB", [a, b])}
    assert len(ids) == 2
    if targets_only:
        # Model a consumer that stores only the endpoints of each link.
        projected = Span()
        for link in tool.links:
            projected.links.add(trace_id=link.trace_id, span_id=link.span_id)
        tool = projected
    links = []
    for link in tool.links:
        attrs = {a.key: a.value.string_value for a in link.attributes}
        links.append(
            dict(
                target=ids[(link.trace_id, link.span_id)],
                attributes=attrs,
                dropped_attributes=link.dropped_attributes_count,
            )
        )
    verdict, targets = classify(tool)
    view = dict(links=links, dropped_links=tool.dropped_links_count)
    observed = "".join(sorted(ids[t] for t in targets))
    return view, dict(observed=observed, verdict=verdict)


def evaluate(wires, cases):
    rows = []
    groups = defaultdict(list)
    for (limits, layout, marked), wire in zip(cases, wires, strict=True):
        view, report = project(wire)
        observed = report["observed"]
        assert set(observed) <= set(marked)
        if report["verdict"] == "single_recorded":
            assert observed == marked, (marked, report, view)
        if layout != "boundary" and (limits is None or limits == (2, 2)):
            assert observed == marked
        if limits is not None and 0 in limits:
            assert not observed
        row = dict(limits=limits, layout=layout, supplied=marked, **view, **report)
        rows.append(row)
        groups[limits, layout, json.dumps(view, sort_keys=True)].append(row)
    for group in groups.values():
        for row in group:
            row["compatible_in_fixture"] = [s["supplied"] for s in group]
            if row["verdict"] == "single_recorded":
                assert len(group) == 1
    return rows


def verify_pairs(rows):
    for limits, layout in [((1, 2), "only"), ((2, 1), "mixed"), (None, "boundary")]:
        pair = [
            r
            for r in rows
            if r["limits"] == limits
            and r["layout"] == layout
            and r["supplied"] in ("B", "AB")
        ]
        assert len(pair) == 2
        for row in pair:
            assert row["observed"] == "B"
            assert row["compatible_in_fixture"] == ["B", "AB"]
            assert row["verdict"] == "observed_only"
    both_lost = [r for r in rows if r["limits"] == (2, 1) and r["layout"] == "last"]
    assert len(both_lost) == 4
    for row in both_lost:
        assert row["verdict"] == "unknown"
        assert len(row["links"]) == 2 and row["dropped_links"] == 0
        assert [x["dropped_attributes"] for x in row["links"]] == [1, 1]
        assert len(row["compatible_in_fixture"]) == 4


def verify_consumer_projection(wires, rows):
    seen = set()
    for wire, row in zip(wires, rows, strict=True):
        limits = row["limits"]
        if row["layout"] != "mixed" or limits not in ((2, 1), (2, 2)):
            continue
        supplied = row["supplied"]
        seen.add((limits, supplied))
        assert [link["target"] for link in row["links"]] == ["A", "B"]
        assert row["dropped_links"] == 0
        if supplied in ("B", "AB"):
            if limits == (2, 1):
                assert [link["dropped_attributes"] for link in row["links"]] == [1, 0]
                assert (row["observed"], row["verdict"]) == ("B", "observed_only")
            else:
                expected = "single_recorded" if supplied == "B" else "multiple_recorded"
                assert (row["observed"], row["verdict"]) == (supplied, expected)

        view, report = project(wire, targets_only=True)
        assert view["links"] == [
            dict(target=target, attributes={}, dropped_attributes=0) for target in "AB"
        ]
        assert report == {"observed": "", "verdict": "unknown"}, (limits, supplied)
    assert seen == set(itertools.product(((2, 1), (2, 2)), ("", "A", "B", "AB")))


def main():
    if not __debug__:
        raise RuntimeError("Run with Python assertions enabled")
    if any(key.startswith("OTEL_") for key in os.environ):
        raise SystemExit(
            "Run in a clean shell without OTEL_* overrides to test SDK defaults."
        )
    # Python logs one warning per deliberately truncated attribute collection.
    logging.getLogger("opentelemetry.attributes").setLevel(logging.ERROR)
    labels = ("", "A", "B", "AB")
    cases = list(itertools.product(LIMITS, ("only", "first", "last", "mixed"), labels))
    cases.extend((None, "boundary", t) for t in labels)
    specs = [recipe(marked, layout, limit) for limit, layout, marked in cases]
    results = {}
    for sdk, wires in [
        ("Python", [emit_python(s) for s in specs]),
        ("JavaScript", emit_js(specs)),
    ]:
        rows = evaluate(wires, cases)
        verify_pairs(rows)
        verify_consumer_projection(wires, rows)
        hidden_targets = sum(
            len(r["observed"]) == 1 and r["observed"] != r["supplied"] for r in rows
        )
        print(sdk, len(rows), "traces", dict(Counter(r["verdict"] for r in rows)))
        print("Multiple supplied but only one visible:", hidden_targets)
        print("Targets only: all 8 mixed cases retain A and B with unknown trigger")
        results[sdk] = rows
    assert results["Python"] == results["JavaScript"], (
        "different normalized SDK outputs"
    )
    (HERE / "results.json").write_text(json.dumps(results, indent=2) + "\n")


if __name__ == "__main__":
    main()
