import ctypes
import itertools
from multiprocessing import context
from typing import Dict
from typing import List
from typing import Optional
from typing import Tuple
from typing import Any
from typing import Union
import logging
import os
import enum
import threading

# Starlette's synchronous endpoints access this public submodule through anyio.
# Recent AnyIO releases no longer populate it on importing the parent package.
import anyio.to_thread
from fastapi import FastAPI
from fastapi import Request
from fastapi.responses import JSONResponse
import opentelemetry.trace
from pydantic import BaseModel
from urllib.parse import urlparse

import opentelemetry
from openfeature.evaluation_context import EvaluationContext
from opentelemetry.metrics import CallbackOptions
from opentelemetry.metrics import Meter
from opentelemetry.metrics import Observation
from opentelemetry.metrics import Instrument
from opentelemetry.metrics import get_meter_provider
from opentelemetry.sdk.metrics import MeterProvider as SdkMeterProvider
from opentelemetry.trace import set_tracer_provider
from opentelemetry.trace.span import NonRecordingSpan as OtelNonRecordingSpan
from opentelemetry.trace import SpanKind
from opentelemetry.trace.span import Span as OtelSpan
from opentelemetry.trace.span import StatusCode
from opentelemetry.trace.span import TraceFlags
from opentelemetry.trace.span import TraceState
from opentelemetry.trace.span import SpanContext as OtelSpanContext
from opentelemetry.trace import set_span_in_context
from ddtrace.opentelemetry import TracerProvider
from opentelemetry.baggage import set_baggage
from opentelemetry.baggage import get_baggage
from opentelemetry.baggage import get_all as get_all_otel_baggage
from opentelemetry.context import Context as OtelContext
from opentelemetry.propagators.textmap import Getter
from opentelemetry.propagators.textmap import Setter

# opentelemetry.propagate builds its propagators from OTEL_PROPAGATORS on import, and raises for one it can't load
# (unknown, or not installed). The app must still start for the tests that don't use it: keep the error, and raise
# it from the endpoints that need the module.
try:
    from opentelemetry import propagate as otel_propagate

    otel_propagate_error: Optional[Exception] = None
except Exception as error:  # noqa: BLE001
    otel_propagate = None
    otel_propagate_error = error

import ddtrace
from ddtrace import config
from ddtrace.contrib.trace_utils import set_http_meta
from ddtrace.constants import ERROR_MSG
from ddtrace.constants import ERROR_STACK
from ddtrace.constants import ERROR_TYPE
from ddtrace.constants import MANUAL_DROP_KEY
from ddtrace.constants import MANUAL_KEEP_KEY
from ddtrace.propagation.http import HTTPPropagator
from ddtrace.internal.utils.version import parse_version

try:
    from ddtrace.internal.settings.profiling import config as profiling_config
except ImportError:
    from ddtrace.settings.profiling import config as profiling_config

try:
    from ddtrace.trace import Span
    from ddtrace.trace import Context
    from ddtrace._trace.sampling_rule import SamplingRule
except ImportError:
    from ddtrace import Span
    from ddtrace.context import Context
    from ddtrace.sampling_rule import SamplingRule

from opentelemetry._logs import get_logger_provider

from .llmobs import router as llmobs_router

log = logging.getLogger(__name__)

# OpenFeature client initialization.
#
# The configuration-source contract requires lazy activation: no configuration
# delivery may happen before the provider is accessed through /ffe/start. When any
# Feature Flagging configuration variable is set, skip this eager initialization and
# leave provider setup to /ffe/start. Tests that predate that contract keep the
# original eager behavior.
_FFE_CONFIGURATION_ENVVARS = (
    "DD_FEATURE_FLAGS_ENABLED",
    "DD_FEATURE_FLAGS_CONFIGURATION_SOURCE",
    "DD_FEATURE_FLAGS_CONFIGURATION_SOURCE_AGENTLESS_BASE_URL",
    "DD_FEATURE_FLAGS_CONFIGURATION_SOURCE_AGENTLESS_POLL_INTERVAL_SECONDS",
    "DD_FEATURE_FLAGS_CONFIGURATION_SOURCE_AGENTLESS_REQUEST_TIMEOUT_SECONDS",
)
openfeature_client = None
if os.environ.get("DD_EXPERIMENTAL_FLAGGING_PROVIDER_ENABLED") == "true" and not any(
    name in os.environ for name in _FFE_CONFIGURATION_ENVVARS
):
    try:
        from openfeature import api
        from ddtrace.openfeature import DataDogProvider

        api.set_provider(DataDogProvider())
        openfeature_client = api.get_client()
    except ImportError:
        pass

spans: Dict[int, Span] = {}
ddcontexts: Dict[int, Context] = {}
otel_spans: Dict[int, OtelSpan] = {}
# contexts extracted by /trace/otel/extract_headers, by the parent_id it returned
otel_extracted_contexts: Dict[int, OtelContext] = {}
# the context each OpenTelemetry span was started in, which keeps any extracted baggage
otel_span_parent_contexts: Dict[int, OtelContext] = {}
# handles for an extracted context without a span context (baggage only), never valid span ids
otel_baggage_handles = itertools.count(-1, -1)
otel_meters: Dict[str, Meter] = {}
otel_meter_instruments: Dict[str, Instrument] = {}
logger_dict: Dict[str, Any] = {}
# Store the active span for each tracer in an array to allow for easy global access
# FastAPI resets the contextvar containing the active span after each request
active_ddspan = [None]
active_otel_span = [None]
app = FastAPI(
    title="APM library test server",
    description="""
The reference implementation of the APM Library test server.

Implement the API specified below to enable your library to run all of the shared tests.
""",
)

# Ensures the Datadog and OpenTelemetry tracers are interoperable
opentelemetry.trace.set_tracer_provider(TracerProvider())


def create_instrument_key(meter_name: str, name: str, kind: str, unit: str, description: str) -> Instrument:
    return ",".join([meter_name, name.strip().lower(), kind, unit, description])


try:
    # ddtrace.internal.agent.config is only available in ddtrace>=3.3.0
    from ddtrace.internal.agent import config as agent_config

    def trace_agent_url():
        return agent_config.trace_agent_url

    def dogstatsd_url():
        return agent_config.dogstatsd_url

except ImportError:
    # TODO: Remove this block once we stop running parametric tests for ddtrace<3.3.0
    def trace_agent_url():
        return ddtrace.tracer._agent_url

    def dogstatsd_url():
        return ddtrace.tracer._dogstatsd_url


class StartSpanArgs(BaseModel):
    name: str
    parent_id: Optional[int]
    service: Optional[str]
    type: Optional[str]
    resource: Optional[str]
    span_tags: List[Tuple[str, str]]


class StartSpanReturn(BaseModel):
    span_id: int
    trace_id: int


@app.get("/trace/crash")
def trace_crash() -> None:
    ctypes.string_at(0)


@app.post("/trace/span/start")
def trace_span_start(args: StartSpanArgs) -> StartSpanReturn:
    parent = spans.get(args.parent_id, ddcontexts.get(args.parent_id))
    span = ddtrace.tracer.start_span(
        args.name, service=args.service, span_type=args.type, resource=args.resource, child_of=parent, activate=True
    )
    # TODO: add tags to tracer.start_span
    for k, v in args.span_tags:
        span.set_tag(k, v)
    spans[span.span_id] = span
    # Access the active span from the tracer, this allows us to test tracer's context management
    active_ddspan[0] = ddtrace.tracer.current_span()
    return StartSpanReturn(span_id=span.span_id, trace_id=span.trace_id)


class SpanFinishArgs(BaseModel):
    span_id: int


class SpanFinishReturn(BaseModel):
    pass


class TraceConfigReturn(BaseModel):
    config: dict[str, Optional[str]]


@app.get("/trace/agent/ensure_agent_info")
def trace_ensure_agent_info():
    return {"ready": True}


@app.get("/trace/config")
def trace_config() -> TraceConfigReturn:
    return TraceConfigReturn(
        config={
            "dd_service": config.service,
            "dd_log_level": None,
            "dd_trace_effective_log_level": logging.getLevelName(
                logging.getLogger("ddtrace").getEffectiveLevel()
            ).lower(),
            "dd_trace_sample_rate": str(_global_sampling_rate()),
            "dd_trace_enabled": str(config._tracing_enabled).lower(),
            "dd_runtime_metrics_enabled": str(config._runtime_metrics_enabled).lower(),
            "otel_metrics_initialized": str(isinstance(get_meter_provider(), SdkMeterProvider)).lower(),
            "otel_exporter_otlp_traces_timeout_ms": otlp_trace_exporter_timeout(),
            "otel_exporter_otlp_metrics_timeout_ms": otlp_exporter_timeout(metric_readers(get_meter_provider())),
            "otel_exporter_otlp_logs_timeout_ms": otlp_exporter_timeout(
                getattr(
                    getattr(get_logger_provider(), "_multi_log_record_processor", None), "_log_record_processors", ()
                )
            ),
            **blrp_config(
                getattr(
                    getattr(get_logger_provider(), "_multi_log_record_processor", None), "_log_record_processors", ()
                )
            ),
            "dd_tags": ",".join(f"{k}:{v}" for k, v in config.tags.items()),
            "dd_trace_propagation_style": ",".join(config._propagation_style_extract),
            "dd_trace_debug": str(config._debug_mode).lower(),
            "dd_trace_otel_enabled": str(config._otel_enabled).lower(),
            "dd_trace_sample_ignore_parent": None,
            "dd_env": config.env,
            "dd_version": config.version,
            "dd_trace_rate_limit": str(config._trace_rate_limit),
            "dd_trace_agent_url": trace_agent_url(),
            "dd_dogstatsd_host": urlparse(dogstatsd_url()).hostname,
            "dd_dogstatsd_port": urlparse(dogstatsd_url()).port,
            "dd_logs_injection": str(config._logs_injection).lower(),
            "dd_profiling_enabled": str(profiling_config.enabled).lower(),
            "dd_data_streams_enabled": str(config._data_streams_enabled).lower(),
        }
    )


def otlp_trace_exporter_timeout() -> Optional[str]:
    try:
        from ddtrace.internal.settings._opentelemetry import otel_config
    except ImportError:
        return None

    # NativeWriter passes this resolved value to the native exporter in milliseconds.
    # Older SDKs may have the settings module without trace exporter configuration.
    exporter = getattr(otel_config, "exporter", None)
    timeout = getattr(exporter, "TRACES_TIMEOUT", None)
    return str(timeout) if isinstance(timeout, (int, float)) else None


def metric_readers(meter_provider: Any) -> Any:
    # Newer SDKs keep the readers on the provider, older ones in its SDK configuration.
    readers = getattr(meter_provider, "_metric_readers", None)
    if readers is None:
        readers = getattr(getattr(meter_provider, "_sdk_config", None), "metric_readers", ())
    return readers


def otlp_exporter_timeout(processors: Any) -> Optional[str]:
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


def blrp_config(processors: Any) -> Dict[str, str]:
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


@app.post("/trace/span/finish")
def trace_span_finish(args: SpanFinishArgs) -> SpanFinishReturn:
    span = spans[args.span_id]
    span.finish()
    active_ddspan[0] = span._parent
    return SpanFinishReturn()


class SpanSetMetaArgs(BaseModel):
    span_id: int
    key: str
    value: str


class SpanSetMetaReturn(BaseModel):
    pass


class SpanSetBaggageArgs(BaseModel):
    span_id: int
    key: str
    value: str


class SpanSetBaggageReturn(BaseModel):
    pass


class SpanGetBaggageArgs(BaseModel):
    span_id: int
    key: str


class SpanGetBaggageReturn(BaseModel):
    baggage: str


class SpanGetAllBaggageArgs(BaseModel):
    span_id: int


class SpanGetAllBaggageReturn(BaseModel):
    baggage: dict[str, str]


class SpanRemoveBaggageArgs(BaseModel):
    span_id: int
    key: str


class SpanRemoveBaggageReturn(BaseModel):
    pass


class SpanRemoveAllBaggageArgs(BaseModel):
    span_id: int


class SpanRemoveAllBaggageReturn(BaseModel):
    pass


@app.post("/trace/span/set_meta")
def trace_span_set_meta(args: SpanSetMetaArgs) -> SpanSetMetaReturn:
    span = spans[args.span_id]
    span.set_tag(args.key, args.value)
    return SpanSetMetaReturn()


class SpanSetResourceArgs(BaseModel):
    span_id: int
    resource: str


class SpanSetResourceReturn(BaseModel):
    pass


@app.post("/trace/span/set_resource")
def trace_span_set_resouce(args: SpanSetResourceArgs) -> SpanSetResourceReturn:
    span = spans[args.span_id]
    span.resource = args.resource
    return SpanSetResourceReturn()


@app.post("/trace/span/set_baggage")
def trace_set_baggage(args: SpanSetBaggageArgs) -> SpanSetBaggageReturn:
    span = spans[args.span_id]
    span.context.set_baggage_item(args.key, args.value)
    return SpanSetBaggageReturn()


@app.get("/trace/span/get_baggage")
def trace_get_baggage(args: SpanGetBaggageArgs) -> SpanGetBaggageReturn:
    span = spans[args.span_id]
    return SpanGetBaggageReturn(baggage=span.context.get_baggage_item(args.key))


@app.get("/trace/span/get_all_baggage")
def trace_get_all_baggage(args: SpanGetAllBaggageArgs) -> SpanGetAllBaggageReturn:
    span = spans[args.span_id]
    return SpanGetAllBaggageReturn(baggage=span.context.get_all_baggage_items())


@app.post("/trace/span/remove_baggage")
def trace_remove_baggage(args: SpanRemoveBaggageArgs) -> SpanRemoveBaggageReturn:
    span = spans[args.span_id]
    span.context.remove_baggage_item(args.key)
    return SpanRemoveBaggageReturn()


@app.post("/trace/span/remove_all_baggage")
def trace_remove_all_baggage(args: SpanRemoveAllBaggageArgs) -> SpanRemoveAllBaggageReturn:
    span = spans[args.span_id]
    span.context.remove_all_baggage_items()
    return SpanRemoveBaggageReturn()


class SpanSetMetricArgs(BaseModel):
    span_id: int
    key: str
    value: Union[int, float]


class SpanSetMetricReturn(BaseModel):
    pass


@app.post("/trace/span/set_metric")
def trace_span_set_metric(args: SpanSetMetricArgs) -> SpanSetMetricReturn:
    span = spans[args.span_id]
    span.set_metric(args.key, args.value)
    return SpanSetMetricReturn()


class SpanIDArgs(BaseModel):
    span_id: int


class EmptyReturn(BaseModel):
    pass


@app.post("/trace/span/manual_keep")
def trace_span_manual_keep(args: SpanIDArgs) -> EmptyReturn:
    span = spans[args.span_id]
    span.set_tag(MANUAL_KEEP_KEY)
    return EmptyReturn()


@app.post("/trace/span/manual_drop")
def trace_span_manual_drop(args: SpanIDArgs) -> EmptyReturn:
    span = spans[args.span_id]
    span.set_tag(MANUAL_DROP_KEY)
    return EmptyReturn()


class SpanInjectArgs(BaseModel):
    span_id: int


class SpanInjectReturn(BaseModel):
    http_headers: List[Tuple[str, str]]


@app.post("/trace/span/inject_headers")
def trace_span_inject_headers(args: SpanInjectArgs) -> SpanInjectReturn:
    span = spans[args.span_id]
    headers = {}
    # span was added as a kwarg for inject in ddtrace 2.8
    if (4, 0, 0) > get_ddtrace_version() >= (2, 8, 0):
        HTTPPropagator.inject(span.context, headers, span)
    else:
        HTTPPropagator.inject(span, headers)
    return SpanInjectReturn(http_headers=[(k, v) for k, v in headers.items()])


class SpanExtractArgs(BaseModel):
    http_headers: List[Tuple[str, str]]


class SpanExtractReturn(BaseModel):
    span_id: Optional[int]


@app.post("/trace/span/extract_headers")
def trace_span_extract_headers(args: SpanExtractArgs) -> SpanExtractReturn:
    headers = {k: v for k, v in args.http_headers}
    context = HTTPPropagator.extract(headers)
    if context:
        if context.span_id in ddcontexts:
            log.warning(
                "Duplicate span context detected. The following span context will be overwritten: %s",
                ddcontexts[context.span_id],
            )
        ddcontexts[context.span_id] = context
    return SpanExtractReturn(span_id=context.span_id)


class TraceSpansFlushArgs(BaseModel):
    pass


class TraceSpansFlushReturn(BaseModel):
    pass


@app.post("/trace/span/flush")
def trace_spans_flush(args: TraceSpansFlushArgs) -> TraceSpansFlushReturn:
    ddtrace.tracer.flush()
    spans.clear()
    ddcontexts.clear()
    return TraceSpansFlushReturn()


class TraceStatsFlushArgs(BaseModel):
    pass


class TraceStatsFlushReturn(BaseModel):
    pass


@app.post("/trace/stats/flush")
def trace_stats_flush(args: TraceStatsFlushArgs) -> TraceStatsFlushReturn:
    span_aggregator = getattr(ddtrace.tracer, "_span_aggregator", None)
    writer = getattr(span_aggregator, "writer", None)
    if writer is None:
        return TraceStatsFlushReturn()
    stats_enabled = (
        getattr(writer, "_compute_stats_enabled", False) and not getattr(writer, "_stats_opt_out", False)
    ) or getattr(writer, "_otlp_metrics_endpoint", None)
    if not stats_enabled:
        return TraceStatsFlushReturn()
    if hasattr(writer, "recreate"):
        span_aggregator.writer = writer.recreate()
    return TraceStatsFlushReturn()


class TraceRemoteConfigApplyArgs(BaseModel):
    pass  # Reserved for future per-config_id semantics; see contract doc.


class AppliedConfigEntry(BaseModel):
    config_id: str
    product: str


class TraceRemoteConfigApplyReturn(BaseModel):
    applied_configs: List[AppliedConfigEntry]


# Serialize overlapping /trace/remote-config/apply calls (sync handlers run in a
# threadpool). A timed-out drain keeps the lock until its worker thread exits.
_rc_apply_lock = threading.Lock()

# Currently-applied Remote Config set, keyed by config path.
_applied_configs: Dict[str, "AppliedConfigEntry"] = {}


@app.post("/trace/remote-config/apply")
def trace_remote_config_apply(
    args: TraceRemoteConfigApplyArgs,
) -> JSONResponse:
    """Synchronously drain pending Remote Config and return the applied set.

    Contract: docs/parametric/remote-config-apply-contract.md. The drain runs in
    a worker thread joined with a 10s deadline (504 on timeout).
    """
    # Imported lazily (matches /rc/start, /rc/stop) to avoid touching RC internals at module import time.
    from ddtrace.internal.remoteconfig.worker import remoteconfig_poller

    timeout_seconds = 10.0
    client = remoteconfig_poller._client

    # A prior drain timed out and still holds the lock.
    if not _rc_apply_lock.acquire(blocking=False):
        return JSONResponse(
            status_code=504,
            content={
                "error": "previous remote-config apply still in progress",
                "timeout_seconds": timeout_seconds,
            },
        )

    # Detect which Remote Config client API is in use. The libdatadog rewrite
    # replaced the pure-Python fetch/apply path (client.request() plus a
    # Python-side client._applied_configs cache) with a native client
    # (client.ensure_native().poll()) that owns the file set, so on the new
    # API we reconstruct the applied set ourselves. Support both so this server
    # works against tracer versions from before and after the rewrite.
    uses_native_rc = hasattr(client, "ensure_native")

    lock_ownership_transferred = False
    try:
        drain_error: List[BaseException] = []

        def _drain() -> None:
            try:
                if uses_native_rc:
                    native = client.ensure_native()
                    changes = native.poll(
                        list(client._enabled_products),
                        list(ddtrace.config._get_extra_services()),
                    )
                    client._dispatch_to_products(client._build_payloads(changes))
                    for change in changes:
                        if change.content is None:
                            _applied_configs.pop(change.path, None)
                        else:
                            _applied_configs[change.path] = AppliedConfigEntry(
                                config_id=change.config_id, product=str(change.product)
                            )
                else:
                    client.request()
                    client._global_subscriber.periodic()
            except BaseException as exc:  # noqa: BLE001
                drain_error.append(exc)

        worker = threading.Thread(target=_drain, name="rc-apply-drain", daemon=True)
        worker.start()
        worker.join(timeout=timeout_seconds)

        if worker.is_alive():
            # Drain didn't finish in time; a watcher releases the lock once the
            # worker exits, so follow-up calls get 504 instead of overlapping it.
            log.warning("rc-apply drain exceeded %.1fs; holding lock until worker exits", timeout_seconds)
            lock_ownership_transferred = True

            def _release_when_done(t: threading.Thread) -> None:
                t.join()
                _rc_apply_lock.release()

            threading.Thread(
                target=_release_when_done, args=(worker,), name="rc-apply-lock-releaser", daemon=True
            ).start()
            return JSONResponse(
                status_code=504,
                content={
                    "error": "timeout waiting for remote config to apply",
                    "timeout_seconds": timeout_seconds,
                },
            )

        if drain_error:
            # Report the failure rather than an optimistic 200 (the applied-config
            # set alone doesn't prove the product callbacks ran).
            log.warning("rc-apply drain raised: %r", drain_error[0])
            return JSONResponse(
                status_code=500,
                content={"error": f"remote config apply failed: {drain_error[0]!r}"},
            )

        if uses_native_rc:
            applied_configs = list(_applied_configs.values())
        else:
            # Old client: read the Python-side applied-config cache directly.
            applied_configs = [
                AppliedConfigEntry(config_id=metadata.id, product=metadata.product_name)
                for metadata in client._applied_configs.values()
            ]
        success = TraceRemoteConfigApplyReturn(applied_configs=applied_configs)
        # Pydantic v1 (fastapi==0.89.1): .dict(), not v2's .model_dump().
        return JSONResponse(status_code=200, content=success.dict())
    finally:
        if not lock_ownership_transferred:
            _rc_apply_lock.release()


class TraceSpanErrorArgs(BaseModel):
    span_id: int
    type: str
    message: str
    stack: str


class TraceSpanErrorReturn(BaseModel):
    pass


@app.post("/trace/span/error")
def trace_span_error(args: TraceSpanErrorArgs) -> TraceSpanErrorReturn:
    span = spans[args.span_id]
    span.set_tag(ERROR_MSG, args.message)
    span.set_tag(ERROR_TYPE, args.type)
    span.set_tag(ERROR_STACK, args.stack)
    span.error = 1
    return TraceSpanErrorReturn()


class TraceSpanAddLinksArgs(BaseModel):
    span_id: int
    parent_id: int
    attributes: dict


class TraceSpanAddEventsArgs(BaseModel):
    span_id: int
    name: str
    timestamp: int
    attributes: dict


class TraceSpanAddLinkReturn(BaseModel):
    pass


class TraceSpanAddEventReturn(BaseModel):
    pass


@app.post("/trace/span/add_link")
def trace_span_add_link(args: TraceSpanAddLinksArgs) -> TraceSpanAddLinkReturn:
    span = spans[args.span_id]
    if args.parent_id in spans:
        linked_context = spans[args.parent_id].context
    elif args.parent_id in ddcontexts:
        linked_context = ddcontexts[args.parent_id]
    else:
        raise ValueError(f"Parent span {args.parent_id} not found in {spans.keys()} or {ddcontexts.keys()}")
    span.link_span(linked_context, attributes=args.attributes)
    return TraceSpanAddLinkReturn()


@app.post("/trace/span/add_event")
def trace_span_add_event(args: TraceSpanAddEventsArgs) -> TraceSpanAddEventReturn:
    span = spans[args.span_id]
    span.add_event(args.name, args.attributes, args.timestamp)
    return TraceSpanAddEventReturn()


class TraceSpanCurrentReturn(BaseModel):
    span_id: int
    trace_id: int


@app.get("/trace/span/current")
def trace_span_current() -> TraceSpanCurrentReturn:
    span_id = 0
    trace_id = 0
    if active_ddspan[0]:
        span_id = active_ddspan[0].span_id
        trace_id = active_ddspan[0].trace_id
    return TraceSpanCurrentReturn(span_id=span_id, trace_id=trace_id)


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
def otel_start_span(args: OtelStartSpanArgs):
    otel_tracer = opentelemetry.trace.get_tracer(__name__)

    if args.parent_id in otel_extracted_contexts:
        parent_context = otel_extracted_contexts[args.parent_id]
    else:
        parent_context = set_span_in_context(otel_spans.get(args.parent_id))
    links = []
    for link in args.links:
        parent_id = link["parent_id"]
        span_context = otel_spans[parent_id].get_span_context()
        links.append(opentelemetry.trace.Link(span_context, link.get("attributes")))

    with otel_tracer.start_as_current_span(
        args.name,
        context=parent_context,
        kind=SpanKind(args.span_kind or 0),
        attributes=args.attributes,
        links=links,
        # parametric tests expect timestamps to be set in microseconds (required by go)
        # but the python implementation sets time nanoseconds.
        start_time=args.timestamp * 1e3 if args.timestamp else None,
        record_exception=True,
        set_status_on_exception=True,
        end_on_exit=False,
    ) as otel_span:
        # Store the active span for easy global access. This active span should be equal to the newly created span.
        active_otel_span[0] = opentelemetry.trace.get_current_span()
        active_ddspan[0] = ddtrace.tracer.current_span()
        for event in args.events:
            otel_span.add_event(event["name"], event.get("attributes"), event.get("timestamp"))

    ctx = otel_span.get_span_context()
    otel_spans[ctx.span_id] = otel_span
    otel_span_parent_contexts[ctx.span_id] = parent_context
    return OtelStartSpanReturn(span_id=ctx.span_id, trace_id=ctx.trace_id)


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


def _otel_propagate() -> Any:
    if otel_propagate_error is not None:
        raise RuntimeError(
            f"opentelemetry.propagate failed to import: {otel_propagate_error}"
        ) from otel_propagate_error
    return otel_propagate


@app.post("/trace/otel/extract_headers")
def otel_extract_headers(args: OtelExtractHeadersArgs) -> OtelExtractHeadersReturn:
    # Extracted into an empty context: the current one could hold an active span, mistaken for the extracted parent.
    context = _otel_propagate().extract(args.http_headers, context=OtelContext(), getter=_HeaderListGetter())
    span_context = opentelemetry.trace.get_current_span(context).get_span_context()
    if span_context.is_valid:
        handle = span_context.span_id
    elif get_all_otel_baggage(context):
        handle = next(otel_baggage_handles)
    else:
        return OtelExtractHeadersReturn(span_id=None)

    otel_extracted_contexts[handle] = context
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
    context = set_span_in_context(otel_spans[args.span_id], otel_span_parent_contexts.get(args.span_id))
    headers: List[Tuple[str, str]] = []
    _otel_propagate().inject(headers, context=context, setter=_HeaderListSetter())
    return OtelInjectHeadersReturn(http_headers=headers)


class OtelAddEventReturn(BaseModel):
    pass


class OtelAddEventArgs(BaseModel):
    span_id: int
    name: str
    timestamp: Optional[int] = None
    attributes: Optional[dict] = None


@app.post("/trace/otel/add_event")
def otel_add_event(args: OtelAddEventArgs) -> OtelAddEventReturn:
    span = otel_spans[args.span_id]
    span.add_event(args.name, args.attributes, args.timestamp)
    return OtelAddEventReturn()


class OtelSetBaggageArgs(BaseModel):
    span_id: int
    key: str
    value: str


class OtelSetBaggageReturn(BaseModel):
    value: str


@app.post("/trace/otel/otel_set_baggage")
def otel_set_baggage(args: OtelSetBaggageArgs) -> OtelSetBaggageReturn:
    # span = otel_spans[args.span_id]
    headers = {}
    context = set_baggage(args.key, args.value)
    value = get_baggage(args.key, context)
    return OtelSetBaggageReturn(value=value)


class OtelRecordExceptionReturn(BaseModel):
    pass


class OtelRecordExceptionArgs(BaseModel):
    span_id: int
    message: str
    attributes: dict


@app.post("/trace/otel/record_exception")
def otel_record_exception(args: OtelRecordExceptionArgs) -> OtelRecordExceptionReturn:
    span = otel_spans[args.span_id]
    span.record_exception(Exception(args.message), args.attributes)
    return OtelRecordExceptionReturn()


class OtelEndSpanArgs(BaseModel):
    id: int
    timestamp: Optional[int]


class OtelEndSpanReturn(BaseModel):
    pass


@app.post("/trace/otel/end_span")
def otel_end_span(args: OtelEndSpanArgs):
    span = otel_spans.get(args.id)
    st = args.timestamp
    if st is not None:
        # convert timestamp from microseconds to nanoseconds
        st = st * 1e3

    active_ddspan[0] = span._ddspan._parent
    active_otel_span[0] = otel_spans.get(active_ddspan[0].span_id) if active_ddspan[0] else None
    span.end(st)
    return OtelEndSpanReturn()


class OtelCurrentSpanReturn(BaseModel):
    span_id: int
    trace_id: int


@app.get("/trace/otel/current_span")
def otel_current_span():
    trace_id = 0
    span_id = 0
    if active_otel_span[0]:
        ctx = active_otel_span[0].get_span_context()
        trace_id = ctx.trace_id
        span_id = ctx.span_id
    return OtelCurrentSpanReturn(trace_id=trace_id, span_id=span_id)


class OtelFlushSpansArgs(BaseModel):
    seconds: int = 1


class OtelFlushSpansReturn(BaseModel):
    success: bool = 1


@app.post("/trace/otel/flush")
def otel_flush_spans(args: OtelFlushSpansArgs):
    ddtrace.tracer.flush()
    spans.clear()
    otel_spans.clear()
    otel_extracted_contexts.clear()
    otel_span_parent_contexts.clear()
    ddcontexts.clear()
    return OtelFlushSpansReturn(success=True)


class LogFlushArgs(BaseModel):
    seconds: int


class LogFlushReturn(BaseModel):
    success: bool
    message: str


@app.post("/log/otel/flush")
def otel_flush_logs(args: LogFlushArgs):
    """Get the current OpenTelemetry logs provider and flush all logs."""
    try:
        # Get the current logs provider
        logs_provider = get_logger_provider()
        message = str(type(logs_provider).__name__)
        # Force flush all logs
        logs_provider.force_flush(timeout_millis=args.seconds * 1000)
        return LogFlushReturn(success=True, message=message)
    except Exception as e:
        return LogFlushReturn(success=False, message=f"Error: {str(e)}")


class OtelIsRecordingArgs(BaseModel):
    span_id: int


class OtelIsRecordingReturn(BaseModel):
    is_recording: bool


@app.post("/trace/otel/is_recording")
def otel_is_recording(args: OtelIsRecordingArgs):
    span = otel_spans.get(args.span_id)
    return OtelIsRecordingReturn(is_recording=span.is_recording())


class OtelSpanContextArgs(BaseModel):
    span_id: int


class OtelSpanContextReturn(BaseModel):
    span_id: int
    trace_id: str
    trace_flags: str
    trace_state: str
    remote: bool


@app.post("/trace/otel/span_context")
def otel_span_context(args: OtelSpanContextArgs):
    span = otel_spans[args.span_id]
    ctx = span.get_span_context()
    # Some implementations of the opentelemetry-api expect SpanContext.trace_id and SpanContext.span_id
    # to be hex encoded strings (ex: go). So the system tests were defined with this implementation in mind.
    # However, this is not the case in python. SpanContext.trace_id and SpanContext.span_id are stored
    # as integers and are converted to hex when the trace is submitted to the collector.
    # https://github.com/open-telemetry/opentelemetry-python/blob/v1.17.0/opentelemetry-api/src/opentelemetry/trace/span.py#L424-L425
    return OtelSpanContextReturn(
        span_id=ctx.span_id,
        trace_id="{:032x}".format(ctx.trace_id),
        trace_flags="{:02x}".format(ctx.trace_flags),
        trace_state=ctx.trace_state.to_header(),
        remote=ctx.is_remote,
    )


class OtelSetStatusArgs(BaseModel):
    span_id: int
    code: str
    description: str


class OtelSetStatusReturn(BaseModel):
    pass


@app.post("/trace/otel/set_status")
def otel_set_status(args: OtelSetStatusArgs):
    span = otel_spans[args.span_id]
    status_code = getattr(StatusCode, args.code.upper())
    span.set_status(status_code, args.description)
    return OtelSetStatusReturn()


class OtelSetNameArgs(BaseModel):
    span_id: int
    name: str


class OtelSetNameReturn(BaseModel):
    pass


@app.post("/trace/otel/set_name")
def otel_set_name(args: OtelSetNameArgs):
    span = otel_spans[args.span_id]
    span.update_name(args.name)
    return OtelSetNameReturn()


class OtelSetAttributesArgs(BaseModel):
    span_id: int
    attributes: dict


class OtelSetAttributesReturn(BaseModel):
    pass


@app.post("/trace/otel/set_attributes")
def otel_set_attributes(args: OtelSetAttributesArgs):
    span = otel_spans[args.span_id]
    attributes = args.attributes
    span.set_attributes(attributes)
    return OtelSetAttributesReturn()


class OtelGetMeterArgs(BaseModel):
    name: str
    version: Optional[str]
    schema_url: Optional[str]
    attributes: Optional[dict] = None


class OtelGetMeterReturn(BaseModel):
    pass


@app.post("/metrics/otel/get_meter")
def otel_get_meter(args: OtelGetMeterArgs):
    if args.name not in otel_meters:
        otel_meters[args.name] = get_meter_provider().get_meter(
            name=args.name, version=args.version, schema_url=args.schema_url, attributes=args.attributes
        )
    return OtelGetMeterReturn()


class OtelCreateCounterArgs(BaseModel):
    meter_name: str
    name: str
    description: str
    unit: str


class OtelCreateCounterReturn(BaseModel):
    pass


@app.post("/metrics/otel/create_counter")
def otel_create_counter(args: OtelCreateCounterArgs):
    if args.meter_name not in otel_meters:
        raise ValueError(f"Meter name {args.meter_name} not found in registered meters {otel_meters.keys()}")

    meter = otel_meters[args.meter_name]
    counter = meter.create_counter(args.name, args.unit, args.description)

    instrument_key = create_instrument_key(args.meter_name, args.name, "counter", args.unit, args.description)
    otel_meter_instruments[instrument_key] = counter
    return OtelCreateCounterReturn()


class OtelCounterAddArgs(BaseModel):
    meter_name: str
    name: str
    unit: str
    description: str
    value: Union[int, float]  # int MUST come first to preserve integer types
    attributes: dict


class OtelCounterAddReturn(BaseModel):
    pass


@app.post("/metrics/otel/counter_add")
def otel_counter_add(args: OtelCounterAddArgs):
    if args.meter_name not in otel_meters:
        raise ValueError(f"Meter name {args.meter_name} not found in registered meters {otel_meters.keys()}")

    instrument_key = create_instrument_key(args.meter_name, args.name, "counter", args.unit, args.description)

    if instrument_key not in otel_meter_instruments:
        raise ValueError(
            f"Instrument with identifying fields Name={args.name},Kind=Counter,Unit={args.unit},Description={args.description} not found in registered instruments for Meter={args.meter_name}"
        )

    counter = otel_meter_instruments[instrument_key]
    counter.add(args.value, args.attributes)
    return OtelCounterAddReturn()


class OtelCreateUpDownCounterArgs(BaseModel):
    meter_name: str
    name: str
    description: str
    unit: str


class OtelCreateUpDownCounterReturn(BaseModel):
    pass


@app.post("/metrics/otel/create_updowncounter")
def otel_create_updowncounter(args: OtelCreateUpDownCounterArgs):
    if args.meter_name not in otel_meters:
        raise ValueError(f"Meter name {args.meter_name} not found in registered meters {otel_meters.keys()}")

    meter = otel_meters[args.meter_name]
    counter = meter.create_up_down_counter(args.name, args.unit, args.description)

    instrument_key = create_instrument_key(args.meter_name, args.name, "updowncounter", args.unit, args.description)
    otel_meter_instruments[instrument_key] = counter
    return OtelCreateUpDownCounterReturn()


class OtelUpDownCounterAddArgs(BaseModel):
    meter_name: str
    name: str
    unit: str
    description: str
    value: Union[int, float]
    attributes: dict


class OtelUpDownCounterAddReturn(BaseModel):
    pass


@app.post("/metrics/otel/updowncounter_add")
def otel_updowncounter_add(args: OtelUpDownCounterAddArgs):
    if args.meter_name not in otel_meters:
        raise ValueError(f"Meter name {args.meter_name} not found in registered meters {otel_meters.keys()}")

    instrument_key = create_instrument_key(args.meter_name, args.name, "updowncounter", args.unit, args.description)

    if instrument_key not in otel_meter_instruments:
        raise ValueError(
            f"Instrument with identifying fields Name={args.name},Kind=UpDownCounter,Unit={args.unit},Description={args.description} not found in registered instruments for Meter={args.meter_name}"
        )

    counter = otel_meter_instruments[instrument_key]
    counter.add(args.value, args.attributes)
    return OtelUpDownCounterAddReturn()


class OtelCreateGaugeArgs(BaseModel):
    meter_name: str
    name: str
    description: str
    unit: str


class OtelCreateGaugeReturn(BaseModel):
    pass


@app.post("/metrics/otel/create_gauge")
def otel_create_gauge(args: OtelCreateGaugeArgs):
    if args.meter_name not in otel_meters:
        raise ValueError(f"Meter name {args.meter_name} not found in registered meters {otel_meters.keys()}")

    meter = otel_meters[args.meter_name]
    gauge = meter.create_gauge(args.name, args.unit, args.description)

    instrument_key = create_instrument_key(args.meter_name, args.name, "gauge", args.unit, args.description)
    otel_meter_instruments[instrument_key] = gauge
    return OtelCreateGaugeReturn()


class OtelGaugeRecordArgs(BaseModel):
    meter_name: str
    name: str
    unit: str
    description: str
    value: Union[int, float]
    attributes: dict


class OtelGaugeRecordReturn(BaseModel):
    pass


@app.post("/metrics/otel/gauge_record")
def otel_gauge_record(args: OtelGaugeRecordArgs):
    if args.meter_name not in otel_meters:
        raise ValueError(f"Meter name {args.meter_name} not found in registered meters {otel_meters.keys()}")

    instrument_key = create_instrument_key(args.meter_name, args.name, "gauge", args.unit, args.description)

    if instrument_key not in otel_meter_instruments:
        raise ValueError(
            f"Instrument with identifying fields Name={args.name},Kind=Gauge,Unit={args.unit},Description={args.description} not found in registered instruments for Meter={args.meter_name}"
        )

    gauge = otel_meter_instruments[instrument_key]
    gauge.set(args.value, args.attributes)
    return OtelGaugeRecordReturn()


class OtelCreateHistogramArgs(BaseModel):
    meter_name: str
    name: str
    description: str
    unit: str


class OtelCreateHistogramReturn(BaseModel):
    pass


@app.post("/metrics/otel/create_histogram")
def otel_create_histogram(args: OtelCreateHistogramArgs):
    if args.meter_name not in otel_meters:
        raise ValueError(f"Meter name {args.meter_name} not found in registered meters {otel_meters.keys()}")

    meter = otel_meters[args.meter_name]
    histogram = meter.create_histogram(args.name, args.unit, args.description, explicit_bucket_boundaries_advisory=None)

    instrument_key = create_instrument_key(args.meter_name, args.name, "histogram", args.unit, args.description)
    otel_meter_instruments[instrument_key] = histogram
    return OtelCreateHistogramReturn()


class OtelHistogramRecordArgs(BaseModel):
    meter_name: str
    name: str
    unit: str
    description: str
    value: Union[int, float]
    attributes: dict


class OtelHistogramRecordReturn(BaseModel):
    pass


@app.post("/metrics/otel/histogram_record")
def otel_histogram_record(args: OtelHistogramRecordArgs):
    if args.meter_name not in otel_meters:
        raise ValueError(f"Meter name {args.meter_name} not found in registered meters {otel_meters.keys()}")

    instrument_key = create_instrument_key(args.meter_name, args.name, "histogram", args.unit, args.description)

    if instrument_key not in otel_meter_instruments:
        raise ValueError(
            f"Instrument with identifying fields Name={args.name},Kind=Histogram,Unit={args.unit},Description={args.description} not found in registered instruments for Meter={args.meter_name}"
        )

    histogram = otel_meter_instruments[instrument_key]
    histogram.record(args.value, args.attributes)
    return OtelHistogramRecordReturn()


class OtelCreateAsynchronousCounterArgs(BaseModel):
    meter_name: str
    name: str
    description: str
    unit: str
    value: Union[int, float]
    attributes: dict


class OtelCreateAsynchronousCounterReturn(BaseModel):
    pass


def create_constant_observable_counter_func(value: Union[int, float], attributes: dict):
    def observable_counter_func(options: CallbackOptions):
        yield Observation(value, attributes)

    return observable_counter_func


@app.post("/metrics/otel/create_asynchronous_counter")
def otel_create_asynchronous_counter(args: OtelCreateAsynchronousCounterArgs):
    if args.meter_name not in otel_meters:
        raise ValueError(f"Meter name {args.meter_name} not found in registered meters {otel_meters.keys()}")

    meter = otel_meters[args.meter_name]
    observable_counter = meter.create_observable_counter(
        args.name, [create_constant_observable_counter_func(args.value, args.attributes)], args.unit, args.description
    )

    instrument_key = create_instrument_key(
        args.meter_name, args.name, "observable_counter", args.unit, args.description
    )
    otel_meter_instruments[instrument_key] = observable_counter
    return OtelCreateAsynchronousCounterReturn()


class OtelCreateAsynchronousUpDownCounterArgs(BaseModel):
    meter_name: str
    name: str
    description: str
    unit: str
    value: Union[int, float]
    attributes: dict


class OtelCreateAsynchronousUpDownCounterReturn(BaseModel):
    pass


def create_constant_observable_updowncounter_func(value: Union[int, float], attributes: dict):
    def observable_updowncounter_func(options: CallbackOptions):
        yield Observation(value, attributes)

    return observable_updowncounter_func


@app.post("/metrics/otel/create_asynchronous_updowncounter")
def otel_create_asynchronous_updowncounter(args: OtelCreateAsynchronousUpDownCounterArgs):
    if args.meter_name not in otel_meters:
        raise ValueError(f"Meter name {args.meter_name} not found in registered meters {otel_meters.keys()}")

    meter = otel_meters[args.meter_name]
    observable_updowncounter = meter.create_observable_up_down_counter(
        args.name,
        [create_constant_observable_updowncounter_func(args.value, args.attributes)],
        args.unit,
        args.description,
    )

    instrument_key = create_instrument_key(
        args.meter_name, args.name, "observable_updowncounter", args.unit, args.description
    )
    otel_meter_instruments[instrument_key] = observable_updowncounter
    return OtelCreateAsynchronousUpDownCounterReturn()


class OtelCreateAsynchronousGaugeArgs(BaseModel):
    meter_name: str
    name: str
    description: str
    unit: str
    value: Union[int, float]
    attributes: dict


class OtelCreateAsynchronousGaugeReturn(BaseModel):
    pass


def create_constant_observable_gauge_func(value: Union[int, float], attributes: dict):
    def observable_gauge_func(options: CallbackOptions):
        yield Observation(value, attributes)

    return observable_gauge_func


@app.post("/metrics/otel/create_asynchronous_gauge")
def otel_create_asynchronous_gauge(args: OtelCreateAsynchronousGaugeArgs):
    if args.meter_name not in otel_meters:
        raise ValueError(f"Meter name {args.meter_name} not found in registered meters {otel_meters.keys()}")

    meter = otel_meters[args.meter_name]
    observable_gauge = meter.create_observable_gauge(
        args.name, [create_constant_observable_gauge_func(args.value, args.attributes)], args.unit, args.description
    )

    instrument_key = create_instrument_key(args.meter_name, args.name, "observable_gauge", args.unit, args.description)
    otel_meter_instruments[instrument_key] = observable_gauge
    return OtelCreateAsynchronousGaugeReturn()


class OtelMetricsForceFlushArgs(BaseModel):
    pass


class OtelMetricsForceFlushReturn(BaseModel):
    success: bool


@app.post("/metrics/otel/force_flush")
def otel_metrics_force_flush(args: OtelMetricsForceFlushArgs):
    meter_provider = get_meter_provider()

    # Since force_flush is not part of the public API, we check if the
    # meter provider has a force_flush method.
    # If OpenTelemetry metrics is disabled, the meter provider will be
    # a default _ProxyMeterProvider provided by the API which does not
    # have the method.
    if hasattr(meter_provider, "force_flush"):
        meter_provider.force_flush()

    return OtelMetricsForceFlushReturn(success=True)


class OtelMetricsShutdownArgs(BaseModel):
    seconds: int = 10


class OtelMetricsShutdownReturn(BaseModel):
    success: bool


@app.post("/metrics/otel/shutdown")
def otel_metrics_shutdown(args: OtelMetricsShutdownArgs):
    meter_provider = get_meter_provider()
    if not hasattr(meter_provider, "shutdown"):
        return OtelMetricsShutdownReturn(success=False)

    try:
        meter_provider.shutdown(timeout_millis=args.seconds * 1000)
        return OtelMetricsShutdownReturn(success=True)
    except Exception:
        return OtelMetricsShutdownReturn(success=False)


class LogCreateLoggerArgs(BaseModel):
    name: str
    level: str
    version: Optional[str] = None
    schema_url: Optional[str] = None
    attributes: Optional[dict] = None


class LogCreateLoggerReturn(BaseModel):
    success: bool


def _create_logger(name: str, level: str) -> logging.Logger:
    """Create and configure a logger with the specified name and level."""
    logger = logging.getLogger(name)
    log_level = getattr(logging, level.upper())
    logger.setLevel(log_level)
    logger_dict[name] = logger
    return logger


@app.post("/otel/logger/create")
def create_logger(args: LogCreateLoggerArgs) -> LogCreateLoggerReturn:
    """Create an OpenTelemetry logger with the specified name and level."""
    if args.name in logger_dict:
        return LogCreateLoggerReturn(success=False)
    _create_logger(args.name, args.level)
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
    """Write a log message using the specified logger."""
    if args.logger_name not in logger_dict:
        raise ValueError(f"Logger {args.logger_name} not found in registered loggers {list(logger_dict.keys())}")

    logger = logger_dict[args.logger_name]
    log_level = getattr(logging, args.level.upper())

    if args.span_id:
        span = spans.get(args.span_id, otel_spans.get(args.span_id))
        if not span:
            raise ValueError(f"Span not found for span_id: {args.span_id}")
        elif isinstance(span, OtelSpan):
            with opentelemetry.trace.use_span(span):
                logger.log(log_level, args.message)
        else:
            with ddtrace.tracer._activate_context(span.context):
                logger.log(log_level, args.message)
    else:
        logger.log(log_level, args.message)

    return LogGenerateReturn(success=True)


def get_ddtrace_version() -> Tuple[int, int, int]:
    return parse_version(getattr(ddtrace, "__version__", ""))


def _global_sampling_rate():
    for rule in ddtrace.tracer._sampler.rules:
        if (
            # Note: SamplingRule.NO_RULE was removed in ddtrace v3.12.0
            # but we keep it here for compatibility with older versions
            rule.service == getattr(SamplingRule, "NO_RULE", None)
            and rule.name == getattr(SamplingRule, "NO_RULE", None)
            and rule.resource == getattr(SamplingRule, "NO_RULE", None)
            and rule.tags == getattr(SamplingRule, "NO_RULE", {})
            and rule.provenance in ("default", None)
        ):
            return rule.sample_rate
    return 1.0


# OpenFeature endpoints
@app.post("/ffe", response_class=JSONResponse)
async def ffe(request: Request) -> JSONResponse:
    """OpenFeature evaluation endpoint."""
    if not openfeature_client:
        return JSONResponse({"error": "FFE provider not initialized"}, status_code=500)

    try:
        body = await request.json()
        flag = body.get("flag")
        variation_type = body.get("variationType")
        default_value = body.get("defaultValue")
        targeting_key = body.get("targetingKey")
        attributes = body.get("attributes", {})

        # Build context
        context = EvaluationContext(targeting_key=targeting_key, attributes=attributes)
        # Evaluate based on variation type
        if variation_type == "BOOLEAN":
            value = openfeature_client.get_boolean_value(flag, default_value, context)
        elif variation_type == "STRING":
            value = openfeature_client.get_string_value(flag, default_value, context)
        elif variation_type in ["INTEGER", "NUMERIC"]:
            value = openfeature_client.get_integer_value(flag, default_value, context)
        elif variation_type == "JSON":
            value = openfeature_client.get_object_value(flag, default_value, context)
        else:
            return JSONResponse({"error": f"Unknown variation type: {variation_type}"}, status_code=400)

        return JSONResponse({"value": value}, status_code=200)
    except Exception as e:
        log.error(f"[FFE] Error: {e}")
        return JSONResponse({"error": str(e)}, status_code=500)


@app.post("/ffe/start", response_class=JSONResponse)
async def ffe_start(request: Request) -> JSONResponse:
    """Initialize OpenFeature provider."""
    global openfeature_client
    try:
        from openfeature import api
        from ddtrace.openfeature import DataDogProvider

        try:
            body = await request.json()
        except Exception:
            body = {}
        provider_kwargs = {}
        if isinstance(body, dict) and "flag_selection" in body:
            selection = body["flag_selection"]
            if isinstance(selection, dict):
                selection = {("key_patterns" if k == "keyPatterns" else k): v for k, v in selection.items()}
            provider_kwargs["flag_selection"] = selection

        api.set_provider(DataDogProvider(**provider_kwargs))
        openfeature_client = api.get_client()
        return JSONResponse({}, status_code=200)
    except Exception as e:
        log.error(f"[FFE] Error starting provider: {e}")
        return JSONResponse({"error": str(e)}, status_code=500)


@app.post("/ffe/evaluate", response_class=JSONResponse)
async def ffe_evaluate(request: Request) -> JSONResponse:
    """Evaluate feature flag."""
    if not openfeature_client:
        return JSONResponse({"error": "FFE provider not initialized"}, status_code=500)

    try:
        body = await request.json()
        flag = body.get("flag")
        variation_type = body.get("variationType")
        default_value = body.get("defaultValue")
        targeting_key = body.get("targetingKey")
        attributes = body.get("attributes", {})
        # Build context
        context = EvaluationContext(targeting_key=targeting_key, attributes=attributes)

        # Evaluate based on variation type. The detailed variants are used so the
        # provider's reason and error code reach the test, which the
        # configuration-source contract asserts on (for example
        # PROVIDER_NOT_READY while no configuration has been delivered yet).
        value = default_value
        reason = "DEFAULT"
        error_code = None

        try:
            if variation_type == "BOOLEAN":
                details = openfeature_client.get_boolean_details(flag, default_value, context)
            elif variation_type == "STRING":
                details = openfeature_client.get_string_details(flag, default_value, context)
            elif variation_type == "INTEGER":
                details = openfeature_client.get_integer_details(flag, default_value, context)
            elif variation_type == "NUMERIC":
                details = openfeature_client.get_float_details(flag, default_value, context)
            elif variation_type == "JSON":
                details = openfeature_client.get_object_details(flag, default_value, context)
            else:
                details = None

            if details is not None:
                value = details.value
                reason = getattr(details.reason, "value", details.reason) or "DEFAULT"
                error_code = getattr(details.error_code, "value", details.error_code)
        except Exception:
            value = default_value
            reason = "ERROR"

        return JSONResponse(
            {
                "value": value,
                "reason": reason,
                "errorCode": error_code,
                "providerStatus": openfeature_client.get_provider_status().value,
            },
            status_code=200,
        )
    except Exception as e:
        log.error(f"[FFE] Error evaluating flag: {e}")
        return JSONResponse({"error": str(e)}, status_code=500)


@app.post("/rc/stop", response_class=JSONResponse)
async def rc_stop() -> JSONResponse:
    try:
        from ddtrace.internal.remoteconfig.worker import remoteconfig_poller

        remoteconfig_poller.stop()
        return JSONResponse({}, status_code=200)
    except Exception as e:
        return JSONResponse({"error": str(e)}, status_code=500)


@app.post("/rc/start", response_class=JSONResponse)
async def rc_start() -> JSONResponse:
    try:
        from ddtrace.internal.remoteconfig.worker import remoteconfig_poller

        remoteconfig_poller.enable()
        return JSONResponse({}, status_code=200)
    except Exception as e:
        return JSONResponse({"error": str(e)}, status_code=500)


app.include_router(llmobs_router)


# TODO: Remove all unused otel types and endpoints from parametric tests
# Defined in apm_test_client.proto but not implemented in library clients (_library_client.py)
# class OtelFlushTraceStatsArgs(BaseModel):
#     seconds: int = 1


# class OtelFlushTraceStatsReturn(BaseModel):
#     success: int = 1


# @app.post("/trace/otel/flush_stats")
# def otel_flush_stats(args: OtelFlushTraceStatsArgs):
#     return trace_stats_flush(args)


# class OtelForceFlushArgs(BaseModel):
#     seconds: int


# class OtelForceFlushReturn(BaseModel):
#     success: bool


# class OtelStopTracerArgs(BaseModel):
#     pass


# class OtelStopTracerReturn(BaseModel):
#     pass
