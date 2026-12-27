# Which model call triggered the tool?

An OpenTelemetry export can retain **both span links** and lose the one attribute that tells their roles apart. This repository reproduces that case in Python and JavaScript and provides a local check for exported traces.

The experiment uses the [trigger marker proposed in OpenTelemetry GenAI #370](https://github.com/open-telemetry/semantic-conventions-genai/blob/7b4ad938525b88986c797684b6a8e66ed6c8535d/docs/gen-ai/execute-tool.md#attribution-via-span-links). It is an independent contribution to [the discussion in #309](https://github.com/open-telemetry/semantic-conventions-genai/issues/309). The marker is experimental. Existing instrumentation may omit it entirely.

## Try it locally

Use Python 3.12. The audit reads one [OTLP trace export request](https://opentelemetry.io/docs/specs/otlp/#otlphttp) at a time. It prints counts and makes no network requests.

```sh
python3.12 -m venv .venv
. .venv/bin/activate
python -m pip install -r requirements.txt
python audit.py examples/complete.json
python audit.py examples/lossy.json
```

| Example                                           | Links retained | Visible trigger | Result            |
| ------------------------------------------------- | -------------: | --------------- | ----------------- |
| [Complete](examples/complete.json)                |              2 | B               | `single_recorded` |
| [One missing attribute on A](examples/lossy.json) |              2 | B               | `observed_only`   |

Both examples use the same tool call. B is a visible trigger in each. In the second export, A lost an attribute that could have been a trigger marker. A consumer can still show B, but it cannot tell whether B was the only marked target.

What if the consumer stores only the link targets? A and B are still there, but even B's role is now unknown. [Compare the same links before and after that step](EXPERIMENT.md#what-survives-when-a-consumer-keeps-only-link-targets).

## Check a trace in CI

Use this check on a fixture where you expect the proposed marker. Update the count to match the number of tool spans your fixture should produce.

```sh
python audit.py examples/complete.json --expect-tools 1 --require-single
python audit.py examples/lossy.json --expect-tools 1 --require-single  # exits 1
```

For a raw, uncompressed binary `ExportTraceServiceRequest`, add `--protobuf`. The JSON reader expects OTLP's lowerCamelCase keys and hexadecimal IDs. Use one request per file. The script loads the file into memory. Keep production exports outside this repository.

| Result              | What the export shows                                                            |
| ------------------- | -------------------------------------------------------------------------------- |
| `single_recorded`   | One distinct marked target and no visible gap that could hide a second target.   |
| `observed_only`     | One marked target, plus dropped links or dropped attributes on an unmarked link. |
| `multiple_recorded` | More than one distinct marked target.                                            |
| `unknown`           | No visible trigger marker.                                                       |

Exit status is **0** for a readable report that satisfies the requested checks, **1** for a failed count or attribution check, and **2** for an unreadable export, invalid link fields or no detected tool spans. Without flags, ambiguous results are reported without failing the run.

The audit selects spans with `gen_ai.operation.name=execute_tool`. It counts span records and identifies link targets by the pair of trace ID and span ID. It does not need the target span in the same batch. Repeated links to the same target count once. The check relies on recorded markers and drop counters. It cannot detect every missing span, upstream omission, truncated string, or collector rewrite. A recorded trigger gives no evidence that the external operation succeeded.

## Reproduce the SDK experiment

With the Python environment above active and Node.js 24 installed, run the following in a shell without `OTEL_*` overrides.

```sh
npm ci --ignore-scripts
npm test
```

The test runs 11 unit tests, emits 164 synthetic traces per SDK and compares normalized results after OTLP serialization. It writes the results to `results.json`. All 328 traces are synthetic. No API key, model, collector or customer data is needed.

[Experiment design, paired inputs and limitations](EXPERIMENT.md) · [Python checks](check.py) · [JavaScript emitter](emit.mjs)
