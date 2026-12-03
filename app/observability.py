import os
from contextlib import contextmanager
from threading import Lock

from langchain_core.callbacks import BaseCallbackHandler
from langchain_core.runnables.config import merge_configs
from opentelemetry import trace
from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter
from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import BatchSpanProcessor
from prometheus_client import CollectorRegistry, Counter, Histogram

METRICS = CollectorRegistry()
AGENT_LATENCY = Histogram(
    "lectra_agent_duration_seconds", "Duration of agent actions and conversation turns.",
    ["operation"], registry=METRICS,
    buckets=(.005, .01, .025, .05, .1, .25, .5, 1, 2, 5, 10, 20, 40, 60, 120, 240, 600),
)
RAG_LATENCY = Histogram(
    "lectra_rag_stage_duration_seconds", "Duration of hybrid retrieval stages.",
    ["stage"], registry=METRICS,
    buckets=(.005, .01, .025, .05, .1, .25, .5, 1, 2, 5, 10, 20, 40, 60, 120, 240, 600),
)
MODEL_TOKENS = Counter(
    "lectra_model_tokens", "Tokens reported by the model gateway.",
    ["model", "direction"], registry=METRICS,
)
ERRORS = Counter("lectra_agent_errors", "Failures by agent stage.", ["stage"], registry=METRICS)
RETRIES = Counter("lectra_agent_retries", "Model output repair attempts.", ["stage"], registry=METRICS)

for operation in ("schedule", "retrieval", "draft", "review", "conversation"):
    AGENT_LATENCY.labels(operation)
for stage in ("graph", "gateway", "conversation_output", "draft_output", "review_output"):
    ERRORS.labels(stage)
for stage in ("conversation_output", "draft_output", "review_output"):
    RETRIES.labels(stage)


def record_error(stage: str):
    ERRORS.labels(stage).inc()
    trace.get_current_span().add_event("failure", {"stage": stage})


def record_retry(stage: str):
    RETRIES.labels(stage).inc()
    trace.get_current_span().add_event("retry", {"stage": stage})


@contextmanager
def agent_tracer():
    if not os.getenv("OTEL_EXPORTER_OTLP_TRACES_ENDPOINT"):
        yield trace.NoOpTracer()
        return
    provider = TracerProvider(
        resource=Resource.create({"service.name": "lectra-api"}), shutdown_on_exit=False,
    )
    provider.add_span_processor(BatchSpanProcessor(OTLPSpanExporter(timeout=5)))
    try:
        yield provider.get_tracer(__name__)
    finally:
        provider.shutdown()


class GraphTrace(BaseCallbackHandler):
    run_inline = True

    def __init__(self, tracer, root):
        self.tracer = tracer
        self.root = root
        self.spans = {}
        self.lock = Lock()

    def _start(self, name, run_id, parent_run_id):
        with self.lock:
            parent = self.spans.get(parent_run_id, self.root)
            self.spans[run_id] = self.tracer.start_span(name, context=trace.set_span_in_context(parent))

    def _end(self, run_id, failed=False):
        with self.lock:
            span = self.spans.pop(run_id, None)
        if span is not None:
            if failed:
                span.set_status(trace.StatusCode.ERROR)
            span.end()

    def on_chain_start(self, serialized, inputs, *, run_id, parent_run_id=None, name=None, **kwargs):
        self._start(name or "chain", run_id, parent_run_id)

    def on_chain_end(self, outputs, *, run_id, **kwargs):
        self._end(run_id)

    def on_chain_error(self, error, *, run_id, **kwargs):
        self._end(run_id, failed=True)

    def on_tool_start(self, serialized, input_str, *, run_id, parent_run_id=None, name=None, **kwargs):
        self._start(f"tool.{name or (serialized or {}).get('name', 'call')}", run_id, parent_run_id)

    def on_tool_end(self, output, *, run_id, **kwargs):
        self._end(run_id, failed=getattr(output, "status", None) == "error")

    def on_tool_error(self, error, *, run_id, **kwargs):
        self._end(run_id, failed=True)

    def on_chat_model_start(self, serialized, messages, *, run_id, parent_run_id=None, **kwargs):
        self._start("model.request", run_id, parent_run_id)

    def on_llm_end(self, response, *, run_id, **kwargs):
        self._end(run_id)

    def on_llm_error(self, error, *, run_id, **kwargs):
        self._end(run_id, failed=True)


@contextmanager
def observe_agent(tracer, operation: str, config):
    with AGENT_LATENCY.labels(operation).time(), tracer.start_as_current_span(
        f"agent.{operation}", record_exception=False, set_status_on_exception=False,
    ) as root:
        if root.is_recording():
            config = merge_configs(config, {"callbacks": [GraphTrace(tracer, root)]})
        try:
            yield config
        except Exception:
            record_error("graph")
            root.set_status(trace.StatusCode.ERROR)
            raise
