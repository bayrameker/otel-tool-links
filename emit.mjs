// Read creation-time links from stdin and return base64-encoded OTLP requests.
import { readFileSync } from "node:fs";
import { ROOT_CONTEXT, trace } from "@opentelemetry/api";
import {
  InMemorySpanExporter,
  SimpleSpanProcessor,
  TracerProvider,
} from "@opentelemetry/sdk-trace";
import { ProtobufTraceSerializer } from "@opentelemetry/otlp-transformer";

const rows = [];
for (const spec of JSON.parse(readFileSync(0, "utf8"))) {
  const sink = new InMemorySpanExporter();
  const provider = new TracerProvider({
    spanLimits:
      spec.limits == null
        ? {}
        : {
            linkCountLimit: spec.limits[0],
            attributePerLinkCountLimit: spec.limits[1],
          },
    spanProcessors: [new SimpleSpanProcessor({ exporter: sink })],
  });
  const tracer = provider.getTracer("tool-link-lab");
  const root = tracer.startSpan("invoke_agent");
  const ctx = trace.setSpan(ROOT_CONTEXT, root);
  const links = spec.links.map((attributes) => {
    const chat = tracer.startSpan(
      "chat",
      { attributes: { "gen_ai.operation.name": "chat" } },
      ctx,
    );
    chat.end();
    return { context: chat.spanContext(), attributes };
  });
  const tool = tracer.startSpan(
    "execute_tool lookup",
    { links, attributes: spec.tool },
    ctx,
  );
  tool.end();
  root.end();
  await provider.forceFlush();
  const wire = ProtobufTraceSerializer.serializeRequest(
    sink.getFinishedSpans(),
  );
  rows.push(Buffer.from(wire).toString("base64"));
  await provider.shutdown();
}
process.stdout.write(JSON.stringify(rows));
