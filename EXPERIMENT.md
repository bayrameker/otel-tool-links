# Tool invocation attribution under OpenTelemetry limits

The [OpenTelemetry SDK span limits](https://opentelemetry.io/docs/specs/otel/trace/sdk/#span-limits) control how many links a span retains and how many attributes each link can keep. The cases below exercise both limits independently. They illustrate a consequence of bounded telemetry without assuming that either SDK violates its specification.

Tested on Linux with Python 3.12.13, OpenTelemetry Python SDK 1.46.2, Node.js 24.24.0, JavaScript SDK 3.1.2 and OTLP transformer 0.302.0. [Run the experiment](README.md#reproduce-the-sdk-experiment) with the pinned dependencies.

## Results

| Verdict                               | Python | JavaScript |
| ------------------------------------- | -----: | ---------: |
| Single recorded target                |     18 |         18 |
| One visible target with possible loss |     20 |         20 |
| Multiple recorded targets             |     10 |         10 |
| Unknown                               |    116 |        116 |

The normalized outputs matched for every case. The experiment deliberately includes missing markers, contradictory markers, and zero retention. These are counts in a test matrix.

## Paired inputs

Two chat spans A and B end before a single tool span starts. They share the same parent. The tool has two links at creation and a fixed tool call ID. The chat spans contain no message content that could serve as a second join key.

Define T as `gen_ai.attribution.link_type=CAUSED_BY_GENERATION`, G as a generic context attribute and X as an unrelated attribute. Supply the attributes in this order with space for two links and one attribute per link.

| Case        | Input A | Input B | Export A | Export B | Dropped links | Dropped attributes A, B |
| ----------- | ------- | ------- | -------- | -------- | ------------: | ----------------------- |
| A marked    | X, T    | X, G    | X        | X        |             0 | 1, 1                    |
| B marked    | X, G    | X, T    | X        | X        |             0 | 1, 1                    |
| B marked    | X, G    | T       | X        | T        |             0 | 1, 0                    |
| Both marked | X, T    | T       | X        | T        |             0 | 1, 0                    |

The first pair shows why counting links is insufficient. The second shows why seeing one marked target is weaker than knowing it was the only one supplied. The double marker is a diagnostic control, not a recommendation to attach conflicting markers. With two attributes per link the cases separate again. The same second collision occurs under the tested SDK defaults when 128 attributes precede the marker on A. This is a deliberately constructed boundary case. Attribute retention order is an observation about the pinned versions, not a portability guarantee.

## What survives when a consumer keeps only link targets?

[WildRosesForever suggested checking the same trace twice](https://github.com/open-telemetry/semantic-conventions-genai/issues/309#issuecomment-7918776979). First read the decoded OTLP links. Then keep just the trace ID and span ID of each link and run the same classifier again.

| Markers supplied | Attributes allowed per link | After OTLP decoding | After keeping only targets |
| --- | ---: | --- | --- |
| B | 1 | B recorded, another trigger possible | Unknown |
| A and B | 1 | B recorded, another trigger possible | Unknown |
| B | 2 | B recorded | Unknown |
| A and B | 2 | A and B recorded | Unknown |

The last row isolates what the consumer loses. Both markers survived export. After projection the two links still point to A and B, but neither carries a marker. A consumer that shows B as the trigger here would be guessing.

`npm test` checks all eight mixed cases per SDK (four marker assignments at each limit). All eight produce the same pair of targets after normalizing IDs. The projection models the behavior described in the discussion. It does not run the SIS adapter.

## Scope of the checks

Each SDK processes 160 combinations (10 limit configurations × 4 attribute layouts × 4 marker sets), plus four default-limit boundary cases. Marker sets are none, A, B, or both. The layouts are marker/context alone, first, last, or last on A and alone on B. `limits` is [links per span, attributes per link], or null for SDK defaults. Limits 0, 1 and 2 deliberately stress loss. Cases are equally weighted by construction. Nine of the 41 double-marker inputs per SDK retained only one marker. This fraction has no production prevalence interpretation.

The in-memory exporters feed the SDK OTLP encoders. Both binary requests are decoded by the same Python protobuf reader. No message bodies or tool arguments enter the fixture.

The consumer uses the link type and the two OTLP drop counters. It distinguishes no visible marker, one marker with a possible gap, one marker without a visible gap, and multiple marked targets. Unmarked links with dropped attributes can hide another marker. The consumer never infers a trigger from name or timing. The test oracle groups identical normalized outputs within each configuration and checks that every `single_recorded` verdict is unambiguous in that fixture.

Normalized results use A/B for the two chat span identities and compare link targets, string attributes and drop counters. They exclude timestamps, resource metadata and random IDs. The full wire payloads differ. This checks only evidence recorded on links. Absence of drop counts cannot rule out upstream omission, sampling, or transformations that discard evidence. No trace in this experiment establishes that an external operation took effect.

## Inspect a pair

After running `npm test`, print the two rows where only the first link can lose a marker.

```sh
python - <<'PYTHON'
import json
from pathlib import Path
rows = json.loads(Path("results.json").read_text())["Python"]
for row in rows:
    if row["limits"] == [2, 1] and row["layout"] == "mixed" and row["supplied"] in ("B", "AB"):
        print(row["supplied"], row["observed"], row["verdict"], row["compatible_in_fixture"])
PYTHON
```

```text
B B observed_only ['B', 'AB']
AB B observed_only ['B', 'AB']
```

The labels in `compatible_in_fixture` come from grouping identical normalized observations within one limit and layout configuration. The auditor sees only the exported span. It never receives the input labels.
