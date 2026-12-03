"""PARAMETRIC test server for the upstream OpenTelemetry Python SDK.

No Datadog library is installed. Like the zero-code setup of customers, the server is started with
opentelemetry-instrument (opentelemetry-distro), which sets up the SDK from the standard OTEL_* environment variables
(OTEL_TRACES_EXPORTER, OTEL_EXPORTER_OTLP_*, OTEL_SERVICE_NAME...). The endpoints must only use the OpenTelemetry
API, except /trace/config, which reads the configuration the SDK resolved.

The HTTP interface is described in docs/understand/weblogs/parametric_weblog.md, and the reference implementation is
utils/build/docker/python/parametric/apm_test_client/server.py.
"""

from collections.abc import Callable, Iterable
import itertools
import logging
from typing import Any, Dict, List, Optional, Tuple, Union

# Starlette's synchronous endpoints access this public submodule through anyio.
# Recent AnyIO releases no longer populate it on importing the parent package.
import anyio.to_thread  # noqa: F401
from fastapi import FastAPI
from opentelemetry import trace
from opentelemetry._logs import get_logger_provider
from opentelemetry.baggage import get_all as get_all_baggage, get_baggage, set_baggage
from opentelemetry.context import Context
from opentelemetry.instrumentation.logging.handler import LoggingHandler
from opentelemetry.metrics import CallbackOptions, Instrument, Meter, Observation, get_meter_provider
from opentelemetry.propagators.textmap import Getter, Setter
from opentelemetry.sdk.metrics import MeterProvider as SdkMeterProvider
from opentelemetry.trace import Link, SpanKind, set_span_in_context
from opentelemetry.trace.span import Span
from pydantic import BaseModel

# opentelemetry.propagate builds its propagators from OTEL_PROPAGATORS on import, and raises for one it can't load
# (unknown, or not installed). The app must still start for the tests that don't use it: keep the error, and raise
# it from the endpoints that need the module.
try:
    from opentelemetry import propagate

    propagate_error: Optional[Exception] = None
except Exception as error:  # noqa: BLE001
    propagate = None
    propagate_error = error


app = FastAPI(
    title="OpenTelemetry Python SDK test server",
    description="PARAMETRIC test server using only the upstream OpenTelemetry Python SDK, without any Datadog library.",
)

spans: Dict[int, Span] = {}
# contexts extracted by /trace/otel/extract_headers, by the parent_id it returned
extracted_contexts: Dict[int, Context] = {}
# the context each span was started in, which keeps any extracted baggage
span_parent_contexts: Dict[int, Context] = {}
# handles for an extracted context without a span context (baggage only), never valid span ids
baggage_handles = itertools.count(-1, -1)
# The span /trace/otel/current_span returns. Requests can run on different threads, so the OpenTelemetry context of a
# request is not the current context of the next one: like the reference server, the server keeps the current span
# itself. A started span becomes current, and when the current span ends, its local parent becomes current again.
current_span: List[Optional[Span]] = [None]
meters: Dict[str, Meter] = {}
instruments: Dict[str, Instrument] = {}
loggers: Dict[str, logging.Logger] = {}


def _propagate() -> Any:
    if propagate_error is not None:
        raise RuntimeError(f"opentelemetry.propagate failed to import: {propagate_error}") from propagate_error
    return propagate


class TraceConfigReturn(BaseModel):
    config: Dict[str, Optional[str]]


@app.get("/trace/config")
def trace_config() -> TraceConfigReturn:
    log_record_processors = getattr(
        getattr(get_logger_provider(), "_multi_log_record_processor", None), "_log_record_processors", ()
    )
    return TraceConfigReturn(
        config={
            "otel_metrics_initialized": str(isinstance(get_meter_provider(), SdkMeterProvider)).lower(),
            "otel_exporter_otlp_traces_timeout_ms": _exporter_timeout(
                getattr(getattr(trace.get_tracer_provider(), "_active_span_processor", None), "_span_processors", ())
            ),
            "otel_exporter_otlp_metrics_timeout_ms": _exporter_timeout(_metric_readers(get_meter_provider())),
            "otel_exporter_otlp_logs_timeout_ms": _exporter_timeout(log_record_processors),
            **_blrp_config(log_record_processors),
        }
    )


def _metric_readers(meter_provider: Any) -> Any:
    # Newer SDKs keep the readers on the provider, older ones in its SDK configuration.
    readers = getattr(meter_provider, "_metric_readers", None)
    if readers is None:
        readers = getattr(getattr(meter_provider, "_sdk_config", None), "metric_readers", ())
    return readers


def _exporter_timeout(processors: Any) -> Optional[str]:
    """Timeout in milliseconds of the single OTLP exporter behind these span/log processors or metric readers"""
    timeouts = []
    for processor in processors:
        batch_processor = getattr(processor, "_batch_processor", processor)
        exporter = getattr(batch_processor, "_exporter", None)
        if exporter is None:
            exporter = getattr(processor, "_exporter", None)
        if exporter is None or not any(
            cls.__module__.startswith("opentelemetry.exporter.otlp.") for cls in type(exporter).__mro__
        ):
            continue
        timeout = getattr(exporter, "_timeout", None)
        if timeout is None:
            # Newer SDKs keep it on the HTTP client of the HTTP exporters.
            timeout = getattr(getattr(exporter, "_client", None), "_timeout", None)
        if isinstance(timeout, (int, float)):
            timeouts.append(str(int(timeout * 1000)))
    return timeouts[0] if len(timeouts) == 1 else None


def _blrp_config(processors: Any) -> Dict[str, Optional[str]]:
    batch_processors = [processor for processor in processors if type(processor).__name__ == "BatchLogRecordProcessor"]
    if len(batch_processors) != 1:
        return {}
    # Newer SDKs keep the batch settings in a shared BatchProcessor.
    batch_processor = getattr(batch_processors[0], "_batch_processor", batch_processors[0])
    return {
        "otel_blrp_schedule_delay_ms": str(int(batch_processor._schedule_delay_millis)),
        "otel_blrp_export_timeout_ms": str(int(batch_processor._export_timeout_millis)),
        "otel_blrp_max_queue_size": str(batch_processor._max_queue_size),
        "otel_blrp_max_export_batch_size": str(batch_processor._max_export_batch_size),
    }


class OtelStartSpanArgs(BaseModel):
    name: str
    parent_id: Optional[int] = None
    span_kind: Optional[int] = None
    timestamp: Optional[int] = None
    links: List[Dict]
    events: List[Dict]
    attributes: dict


class OtelStartSpanReturn(BaseModel):
    span_id: int
    trace_id: int


@app.post("/trace/otel/start_span")
def otel_start_span(args: OtelStartSpanArgs) -> OtelStartSpanReturn:
    if args.parent_id in extracted_contexts:
        parent_context = extracted_contexts[args.parent_id]
    elif args.parent_id in spans:
        # The context the parent was started in carries its baggage to the child.
        parent_context = set_span_in_context(spans[args.parent_id], span_parent_contexts.get(args.parent_id))
    else:
        parent_context = Context()
    links = [Link(spans[link["parent_id"]].get_span_context(), link.get("attributes")) for link in args.links]

    span = trace.get_tracer(__name__).start_span(
        args.name,
        context=parent_context,
        kind=SpanKind(args.span_kind or 0),
        attributes=args.attributes,
        links=links,
        # The tests give timestamps in microseconds, the SDK takes nanoseconds.
        start_time=args.timestamp * 1000 if args.timestamp else None,
    )
    for event in args.events:
        span.add_event(event["name"], event.get("attributes"), event.get("timestamp"))

    context = span.get_span_context()
    spans[context.span_id] = span
    span_parent_contexts[context.span_id] = parent_context
    current_span[0] = span
    return OtelStartSpanReturn(span_id=context.span_id, trace_id=context.trace_id)


class OtelEndSpanArgs(BaseModel):
    id: int
    timestamp: Optional[int]


class OtelEndSpanReturn(BaseModel):
    pass


@app.post("/trace/otel/end_span")
def otel_end_span(args: OtelEndSpanArgs) -> OtelEndSpanReturn:
    span = spans[args.id]
    span.end(args.timestamp * 1000 if args.timestamp is not None else None)
    if current_span[0] is span:
        parent = trace.get_current_span(span_parent_contexts.get(args.id))
        # A remote parent (extracted headers) is not a local span that can become current again.
        current_span[0] = parent if spans.get(parent.get_span_context().span_id) is parent else None
    return OtelEndSpanReturn()


class OtelCurrentSpanReturn(BaseModel):
    span_id: int
    trace_id: int


@app.get("/trace/otel/current_span")
def otel_current_span() -> OtelCurrentSpanReturn:
    span = current_span[0]
    context = span.get_span_context() if span is not None else trace.INVALID_SPAN_CONTEXT
    return OtelCurrentSpanReturn(span_id=context.span_id, trace_id=context.trace_id)


class OtelSpanContextArgs(BaseModel):
    span_id: int


class OtelSpanContextReturn(BaseModel):
    span_id: int
    trace_id: str
    trace_flags: str
    trace_state: str
    remote: bool


@app.post("/trace/otel/span_context")
def otel_span_context(args: OtelSpanContextArgs) -> OtelSpanContextReturn:
    context = spans[args.span_id].get_span_context()
    return OtelSpanContextReturn(
        span_id=context.span_id,
        trace_id=f"{context.trace_id:032x}",
        trace_flags=f"{context.trace_flags:02x}",
        trace_state=context.trace_state.to_header(),
        remote=context.is_remote,
    )


class OtelIsRecordingArgs(BaseModel):
    span_id: int


class OtelIsRecordingReturn(BaseModel):
    is_recording: bool


@app.post("/trace/otel/is_recording")
def otel_is_recording(args: OtelIsRecordingArgs) -> OtelIsRecordingReturn:
    return OtelIsRecordingReturn(is_recording=spans[args.span_id].is_recording())


class OtelFlushSpansArgs(BaseModel):
    seconds: int = 1


class OtelFlushSpansReturn(BaseModel):
    success: bool


@app.post("/trace/otel/flush")
def otel_flush_spans(args: OtelFlushSpansArgs) -> OtelFlushSpansReturn:
    tracer_provider = trace.get_tracer_provider()
    # force_flush is not part of the API: the no-op provider (OTEL_SDK_DISABLED) does not have it.
    success = tracer_provider.force_flush(args.seconds * 1000) if hasattr(tracer_provider, "force_flush") else True
    spans.clear()
    extracted_contexts.clear()
    span_parent_contexts.clear()
    current_span[0] = None
    return OtelFlushSpansReturn(success=success)


class OtelExtractHeadersArgs(BaseModel):
    http_headers: List[Tuple[str, str]]


class OtelExtractHeadersReturn(BaseModel):
    span_id: Optional[int]


class _HeaderListGetter(Getter):
    """Reads headers case-insensitively, like HTTP: some propagators look up capitalized names (X-Amzn-Trace-Id)."""

    def get(self, carrier: List[Tuple[str, str]], key: str) -> Optional[List[str]]:
        return [value for name, value in carrier if name.lower() == key.lower()] or None

    def keys(self, carrier: List[Tuple[str, str]]) -> List[str]:
        return [name for name, _ in carrier]


@app.post("/trace/otel/extract_headers")
def otel_extract_headers(args: OtelExtractHeadersArgs) -> OtelExtractHeadersReturn:
    context = _propagate().extract(args.http_headers, context=Context(), getter=_HeaderListGetter())
    span_context = trace.get_current_span(context).get_span_context()
    if span_context.is_valid:
        handle = span_context.span_id
    elif get_all_baggage(context):
        handle = next(baggage_handles)
    else:
        return OtelExtractHeadersReturn(span_id=None)

    extracted_contexts[handle] = context
    return OtelExtractHeadersReturn(span_id=handle)


class OtelInjectHeadersArgs(BaseModel):
    span_id: int


class OtelInjectHeadersReturn(BaseModel):
    http_headers: List[Tuple[str, str]]


class _HeaderListSetter(Setter):
    """Keeps every header write, so a header written twice is visible."""

    def set(self, carrier: List[Tuple[str, str]], key: str, value: str) -> None:
        carrier.append((key, value))


@app.post("/trace/otel/inject_headers")
def otel_inject_headers(args: OtelInjectHeadersArgs) -> OtelInjectHeadersReturn:
    context = set_span_in_context(spans[args.span_id], span_parent_contexts.get(args.span_id))
    headers: List[Tuple[str, str]] = []
    _propagate().inject(headers, context=context, setter=_HeaderListSetter())
    return OtelInjectHeadersReturn(http_headers=headers)


class OtelSetBaggageArgs(BaseModel):
    span_id: int
    key: str
    value: str


class OtelSetBaggageReturn(BaseModel):
    value: Optional[str]


@app.post("/trace/otel/otel_set_baggage")
def otel_set_baggage(args: OtelSetBaggageArgs) -> OtelSetBaggageReturn:
    # Baggage belongs to the context, not to the span: add it to the context the span was started in, which
    # /trace/otel/inject_headers and the span's children use. That context keeps the parent as its span, so
    # /trace/otel/end_span still makes the parent current.
    context = set_baggage(args.key, args.value, span_parent_contexts.get(args.span_id))
    span_parent_contexts[args.span_id] = context
    value = get_baggage(args.key, context)
    return OtelSetBaggageReturn(value=None if value is None else str(value))


class LogCreateLoggerArgs(BaseModel):
    name: str
    level: str
    version: Optional[str] = None
    schema_url: Optional[str] = None
    attributes: Optional[dict] = None


class LogCreateLoggerReturn(BaseModel):
    success: bool


@app.post("/otel/logger/create")
def create_logger(args: LogCreateLoggerArgs) -> LogCreateLoggerReturn:
    """Python applications log with the standard library, the handler of opentelemetry-instrumentation-logging bridges
    its records to the OpenTelemetry logs SDK (see the Dockerfile for why it is not on the root logger).
    """
    if args.name in loggers:
        return LogCreateLoggerReturn(success=False)
    logger = logging.getLogger(args.name)
    logger.setLevel(getattr(logging, args.level.upper()))
    logger.addHandler(LoggingHandler())
    loggers[args.name] = logger
    return LogCreateLoggerReturn(success=True)


class LogGenerateArgs(BaseModel):
    message: str
    level: str
    logger_name: str
    span_id: Optional[int] = None


class LogGenerateReturn(BaseModel):
    success: bool


@app.post("/otel/logger/write")
def write_log(args: LogGenerateArgs) -> LogGenerateReturn:
    logger = loggers[args.logger_name]
    level = getattr(logging, args.level.upper())
    if args.span_id:
        with trace.use_span(spans[args.span_id]):
            logger.log(level, args.message)
    else:
        logger.log(level, args.message)
    return LogGenerateReturn(success=True)


class LogFlushArgs(BaseModel):
    seconds: int


class LogFlushReturn(BaseModel):
    success: bool
    message: str


@app.post("/log/otel/flush")
def otel_flush_logs(args: LogFlushArgs) -> LogFlushReturn:
    logger_provider = get_logger_provider()
    message = type(logger_provider).__name__
    try:
        # force_flush is not part of the API: the no-op provider (OTEL_SDK_DISABLED) does not have it.
        if hasattr(logger_provider, "force_flush"):
            logger_provider.force_flush(timeout_millis=args.seconds * 1000)
        return LogFlushReturn(success=True, message=message)
    except Exception as e:  # noqa: BLE001
        return LogFlushReturn(success=False, message=f"Error: {e}")


class OtelGetMeterArgs(BaseModel):
    name: str
    version: Optional[str]
    schema_url: Optional[str]
    attributes: Optional[dict] = None


class OtelGetMeterReturn(BaseModel):
    pass


@app.post("/metrics/otel/get_meter")
def otel_get_meter(args: OtelGetMeterArgs) -> OtelGetMeterReturn:
    if args.name not in meters:
        meters[args.name] = get_meter_provider().get_meter(
            name=args.name, version=args.version, schema_url=args.schema_url, attributes=args.attributes
        )
    return OtelGetMeterReturn()


class OtelInstrumentArgs(BaseModel):
    meter_name: str
    name: str
    description: str
    unit: str


class OtelMeasurementArgs(OtelInstrumentArgs):
    value: Union[int, float]  # int MUST come first to preserve integer types
    attributes: Optional[dict] = None


class OtelInstrumentReturn(BaseModel):
    pass


def _instrument_key(args: OtelInstrumentArgs, kind: str) -> str:
    return ",".join([args.meter_name, args.name.strip().lower(), kind, args.unit, args.description])


def _register(args: OtelInstrumentArgs, kind: str, instrument: Instrument) -> OtelInstrumentReturn:
    instruments[_instrument_key(args, kind)] = instrument
    return OtelInstrumentReturn()


def _constant_observation(args: OtelMeasurementArgs) -> Callable[[CallbackOptions], Iterable[Observation]]:
    def callback(options: CallbackOptions) -> Iterable[Observation]:  # noqa: ARG001
        yield Observation(args.value, args.attributes)

    return callback


@app.post("/metrics/otel/create_counter")
def otel_create_counter(args: OtelInstrumentArgs) -> OtelInstrumentReturn:
    return _register(args, "counter", meters[args.meter_name].create_counter(args.name, args.unit, args.description))


@app.post("/metrics/otel/counter_add")
def otel_counter_add(args: OtelMeasurementArgs) -> OtelInstrumentReturn:
    instruments[_instrument_key(args, "counter")].add(args.value, args.attributes)
    return OtelInstrumentReturn()


@app.post("/metrics/otel/create_updowncounter")
def otel_create_updowncounter(args: OtelInstrumentArgs) -> OtelInstrumentReturn:
    meter = meters[args.meter_name]
    return _register(args, "updowncounter", meter.create_up_down_counter(args.name, args.unit, args.description))


@app.post("/metrics/otel/updowncounter_add")
def otel_updowncounter_add(args: OtelMeasurementArgs) -> OtelInstrumentReturn:
    instruments[_instrument_key(args, "updowncounter")].add(args.value, args.attributes)
    return OtelInstrumentReturn()


@app.post("/metrics/otel/create_gauge")
def otel_create_gauge(args: OtelInstrumentArgs) -> OtelInstrumentReturn:
    return _register(args, "gauge", meters[args.meter_name].create_gauge(args.name, args.unit, args.description))


@app.post("/metrics/otel/gauge_record")
def otel_gauge_record(args: OtelMeasurementArgs) -> OtelInstrumentReturn:
    instruments[_instrument_key(args, "gauge")].set(args.value, args.attributes)
    return OtelInstrumentReturn()


@app.post("/metrics/otel/create_histogram")
def otel_create_histogram(args: OtelInstrumentArgs) -> OtelInstrumentReturn:
    meter = meters[args.meter_name]
    return _register(args, "histogram", meter.create_histogram(args.name, args.unit, args.description))


@app.post("/metrics/otel/histogram_record")
def otel_histogram_record(args: OtelMeasurementArgs) -> OtelInstrumentReturn:
    instruments[_instrument_key(args, "histogram")].record(args.value, args.attributes)
    return OtelInstrumentReturn()


@app.post("/metrics/otel/create_asynchronous_counter")
def otel_create_asynchronous_counter(args: OtelMeasurementArgs) -> OtelInstrumentReturn:
    counter = meters[args.meter_name].create_observable_counter(
        args.name, [_constant_observation(args)], args.unit, args.description
    )
    return _register(args, "observable_counter", counter)


@app.post("/metrics/otel/create_asynchronous_updowncounter")
def otel_create_asynchronous_updowncounter(args: OtelMeasurementArgs) -> OtelInstrumentReturn:
    counter = meters[args.meter_name].create_observable_up_down_counter(
        args.name, [_constant_observation(args)], args.unit, args.description
    )
    return _register(args, "observable_updowncounter", counter)


@app.post("/metrics/otel/create_asynchronous_gauge")
def otel_create_asynchronous_gauge(args: OtelMeasurementArgs) -> OtelInstrumentReturn:
    gauge = meters[args.meter_name].create_observable_gauge(
        args.name, [_constant_observation(args)], args.unit, args.description
    )
    return _register(args, "observable_gauge", gauge)


class OtelMetricsForceFlushArgs(BaseModel):
    pass


class OtelMetricsForceFlushReturn(BaseModel):
    success: bool


@app.post("/metrics/otel/force_flush")
def otel_metrics_force_flush(args: OtelMetricsForceFlushArgs) -> OtelMetricsForceFlushReturn:
    meter_provider = get_meter_provider()
    # force_flush is not part of the API: the no-op provider (OTEL_SDK_DISABLED) does not have it.
    if hasattr(meter_provider, "force_flush"):
        meter_provider.force_flush()
    return OtelMetricsForceFlushReturn(success=True)


class OtelMetricsShutdownArgs(BaseModel):
    seconds: int = 10


class OtelMetricsShutdownReturn(BaseModel):
    success: bool


@app.post("/metrics/otel/shutdown")
def otel_metrics_shutdown(args: OtelMetricsShutdownArgs) -> OtelMetricsShutdownReturn:
    meter_provider = get_meter_provider()
    # shutdown is not part of the API: the no-op provider (OTEL_SDK_DISABLED) does not have it.
    if not hasattr(meter_provider, "shutdown"):
        return OtelMetricsShutdownReturn(success=False)
    meter_provider.shutdown(timeout_millis=args.seconds * 1000)
    return OtelMetricsShutdownReturn(success=True)
