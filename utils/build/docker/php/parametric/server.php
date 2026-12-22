<?php

ini_set("datadog.trace.generate_root_span", "0");
ini_set("datadog.trace.revolt_enabled", "0");

require __DIR__ . "/vendor/autoload.php";

use Amp\ByteStream;
use Amp\Http\Server\DefaultErrorHandler;
use Amp\Http\Server\Request;
use Amp\Http\Server\RequestHandler;
use Amp\Http\Server\RequestHandler\ClosureRequestHandler;
use Amp\Http\Server\Response;
use Amp\Http\Server\Router;
use Amp\Http\Server\SocketHttpServer;
use Amp\Http\Server\Middleware;
use Amp\Log\ConsoleFormatter;
use Amp\Log\StreamHandler;
use DDTrace\Configuration;
use DDTrace\Tag;
use Monolog\Logger;
use Monolog\Processor\PsrLogMessageProcessor;
use OpenTelemetry\API\Globals;
use OpenTelemetry\API\Metrics\Noop\NoopMeterProvider;
use OpenTelemetry\API\Logs\LogRecord;
use OpenTelemetry\API\Logs\NoopLoggerProvider;
use OpenTelemetry\API\Logs\LoggerInterface as OtelLoggerInterface;
use OpenTelemetry\API\Logs\LoggerProviderInterface as OtelLoggerProviderInterface;
use OpenTelemetry\API\Trace\Propagation\TraceContextPropagator;
use OpenTelemetry\Contrib\Logs\Monolog\Handler as OtelMonologHandler;
use OpenTelemetry\API\Trace\Span;
use OpenTelemetry\API\Trace\SpanKind;
use OpenTelemetry\API\Trace\StatusCode;
use OpenTelemetry\Context\Context;
use OpenTelemetry\Context\ScopeInterface;
use OpenTelemetry\SDK\Trace as SDK;
use OpenTelemetry\SDK\Trace\TracerProvider;
use function Amp\trapSignal;

$logHandler = new StreamHandler(ByteStream\getStdout());
$logHandler->pushProcessor(new PsrLogMessageProcessor);
$logHandler->setFormatter(new ConsoleFormatter);
$logger = new Logger('server');
$logger->pushHandler($logHandler);

$server = SocketHttpServer::createForDirectAccess($logger);

$port = getenv('APM_TEST_CLIENT_SERVER_PORT');
$server->expose("0.0.0.0:" . $port);

$errorHandler = new DefaultErrorHandler;

function jsonResponse($array) {
    return new Response(headers: ['content-type' => 'application/json'], body: json_encode($array));
}

function arg($req, $arg) {
    static $buffer = new WeakMap;
    return ($buffer[$req] ??= json_decode($req->getBody()->buffer(), true))[$arg] ?? null;
}

function ffeNormalizeDefaultValue($defaultValue, $variationType) {
    switch (strtoupper((string)$variationType)) {
        case 'BOOLEAN':
            return is_bool($defaultValue) ? $defaultValue : (bool)$defaultValue;
        case 'STRING':
            return is_string($defaultValue) ? $defaultValue : (string)$defaultValue;
        case 'INTEGER':
            return is_int($defaultValue) ? $defaultValue : (int)$defaultValue;
        case 'NUMERIC':
        case 'FLOAT':
        case 'DOUBLE':
            return is_int($defaultValue) || is_float($defaultValue) ? $defaultValue : (float)$defaultValue;
        case 'JSON':
        case 'OBJECT':
            return is_array($defaultValue) ? $defaultValue : [];
        default:
            return $defaultValue;
    }
}

function ffeEvaluate($client, $flagKey, $variationType, $defaultValue, $targetingKey, array $attributes) {
    $context = [
        'targetingKey' => $targetingKey,
        'attributes' => $attributes,
    ];

    switch (strtoupper((string)$variationType)) {
        case 'BOOLEAN':
            return $client->getBooleanDetails($flagKey, $defaultValue, $context);
        case 'STRING':
            return $client->getStringDetails($flagKey, $defaultValue, $context);
        case 'INTEGER':
            return $client->getIntegerDetails($flagKey, $defaultValue, $context);
        case 'NUMERIC':
        case 'FLOAT':
        case 'DOUBLE':
            return $client->getFloatDetails($flagKey, $defaultValue, $context);
        case 'JSON':
        case 'OBJECT':
            return $client->getObjectDetails($flagKey, $defaultValue, $context);
        default:
            throw new InvalidArgumentException('Unsupported variationType: ' . (string)$variationType);
    }
}

function ffeDetailsPayload($details) {
    $value = $details->getValue();
    if (method_exists($details, 'getValueType') && $details->getValueType() === 'object') {
        $value = ffeJsonResponseValue($value);
    }

    $payload = [
        'value' => $value,
        'reason' => $details->getReason(),
        'variant' => $details->getVariant(),
        'errorCode' => $details->getErrorCode(),
        'errorMessage' => $details->getErrorMessage(),
        'flagMetadata' => (object) $details->getFlagMetadata(),
        'exposureData' => $details->getExposureData(),
        'providerState' => $details->getProviderState(),
    ];

    if (method_exists($details, 'getValueType')) {
        $payload['valueType'] = $details->getValueType();
    }

    return $payload;
}

function ffeOpenFeatureClient() {
    static $client;
    if ($client === null) {
        $api = \OpenFeature\OpenFeatureAPI::getInstance();
        $api->setProvider(new \DDTrace\OpenFeature\DataDogProvider());
        $client = $api->getClient('system-tests');
    }
    return $client;
}

function ffeOpenFeatureEvaluate($flagKey, $variationType, $defaultValue, $targetingKey, array $attributes, $failAfter) {
    $hooks = [];
    if ($failAfter) {
        $hooks[] = new class extends \OpenFeature\implementation\hooks\AbstractHook {
            public function supportsFlagValueType(string $flagValueType): bool {
                return true;
            }
            public function before(
                \OpenFeature\interfaces\hooks\HookContext $context,
                \OpenFeature\interfaces\hooks\HookHints $hints
            ): ?\OpenFeature\interfaces\flags\EvaluationContext {
                return null;
            }
            public function error(
                \OpenFeature\interfaces\hooks\HookContext $context,
                \Throwable $error,
                \OpenFeature\interfaces\hooks\HookHints $hints
            ): void {}
            public function finally(
                \OpenFeature\interfaces\hooks\HookContext $context,
                \OpenFeature\interfaces\hooks\HookHints $hints
            ): void {}
            public function after(
                \OpenFeature\interfaces\hooks\HookContext $context,
                \OpenFeature\interfaces\provider\ResolutionDetails $details,
                \OpenFeature\interfaces\hooks\HookHints $hints
            ): void {
                throw new \RuntimeException('application rejected the flag result');
            }
        };
    }
    $options = new \OpenFeature\implementation\flags\EvaluationOptions($hooks);
    $context = new \OpenFeature\implementation\flags\EvaluationContext(
        $targetingKey, new \OpenFeature\implementation\flags\Attributes($attributes)
    );
    $client = ffeOpenFeatureClient();
    $method = match ($variationType) {
        'BOOLEAN' => 'getBooleanDetails',
        'STRING' => 'getStringDetails',
        'INTEGER' => 'getIntegerDetails',
        'NUMERIC' => 'getFloatDetails',
        'JSON' => 'getObjectDetails',
        default => throw new InvalidArgumentException('Unsupported variationType: ' . $variationType),
    };
    $details = $client->$method($flagKey, $defaultValue, $context, $options);
    $value = $details->getValue();
    if ($variationType === 'JSON') {
        $value = ffeJsonResponseValue($value);
    }
    return [
        'value' => $value,
        'reason' => strtoupper($details->getReason() ?? 'DEFAULT'),
        'variant' => $details->getVariant(),
        'errorCode' => $details->getError()?->getResolutionErrorCode()->getValue(),
        'flagMetadata' => (object) $details->getMetadata(),
    ];
}

function ffeJsonResponseValue($value) {
    if (!is_array($value)) {
        return $value;
    }

    if ($value === []) {
        return new stdClass();
    }

    foreach ($value as $key => $nestedValue) {
        $value[$key] = ffeJsonResponseValue($nestedValue);
    }

    return $value;
}

// Source: https://magp.ie/2015/09/30/convert-large-integer-to-hexadecimal-without-php-math-extension/
function convertBase16ToBase10($numString)
{
    // convert a base 16 string to a base 10 string
    $fromBase = 16;
    $toBase = 10;
    $chars = "0123456789abcdefghijklmnopqrstuvwxyz";
    $toString = substr($chars, 0, $toBase);

    $length = strlen($numString);
    $result = '';
    for ($i = 0; $i < $length; $i++) {
        $number[$i] = strpos($chars, $numString[$i]);
    }
    do {
        $divide = 0;
        $newLen = 0;
        for ($i = 0; $i < $length; $i++) {
            $divide = $divide * $fromBase + $number[$i];
            if ($divide >= $toBase) {
                $number[$newLen++] = (int)($divide / $toBase);
                $divide = $divide % $toBase;
            } elseif ($newLen > 0) {
                $number[$newLen++] = 0;
            }
        }
        $length = $newLen;
        $result = $toString[$divide] . $result;
    } while ($newLen != 0);

    return $result;
}

function remappedSpanKind($spanKind) {
    switch ($spanKind) {
        case 0: // SK_INTERNAL
            return SpanKind::KIND_INTERNAL;
        case 1: // SK_SERVER
            return SpanKind::KIND_SERVER;
        case 2: // SK_CLIENT
            return SpanKind::KIND_CLIENT;
        case 3: // SK_PRODUCER
            return SpanKind::KIND_PRODUCER;
        case 4: // SK_CONSUMER
            return SpanKind::KIND_CONSUMER;
        default:
            return null;
    }
}

/** @var \DDTrace\SpanData $closed_spans */
$closed_spans = $spans = [];
/** @var Span[] $otelSpans */
$otelSpans = [];
/** @var ScopeInterface[] $scopes */
$scopes = [];
/** @var ?\DDTrace\SpanData $span */
$activeSpan = null;
/** @var array[] $spansDistributedTracingHeaders */
$spansDistributedTracingHeaders = [];
/** @var Logger[] $loggerDict */
$loggerDict = [];
/** @var \OpenTelemetry\API\Metrics\MeterInterface[] $otelMeters */
$otelMeters = [];
/** @var \OpenTelemetry\API\Metrics\CounterInterface[] $otelCounters */
$otelCounters = [];
/** @var array<string, object> $otelMetricInstruments */
$otelMetricInstruments = [];
// Observations reported by asynchronous instrument callbacks, keyed by instrument key.
$otelAsynchronousObservations = [];
// Composer bootstraps the SDK with OTEL_PHP_AUTOLOAD_ENABLED. The SDK owns
// provider selection and shutdown; the app always uses the configured provider.
$sdkMeterProvider = Globals::meterProvider();
/** @var ?\DDTrace\FeatureFlags\Client $ffeClient */
$ffeClient = null;

// Use the provider selected by SDK autoconfiguration, including OTEL_LOGS_EXPORTER.
$sdkLoggerProvider = NoopLoggerProvider::getInstance();
if (\dd_trace_env_config('DD_LOGS_OTEL_ENABLED')) {
    $sdkLoggerProvider = Globals::loggerProvider();
}

$router = new Router($server, $logger, $errorHandler);
$router->addRoute('POST', '/metrics/otel/get_meter', new ClosureRequestHandler(function (Request $req) use (&$otelMeters, $sdkMeterProvider) {
    $name = arg($req, 'name');
    if (!isset($otelMeters[$name])) {
        $otelMeters[$name] = $sdkMeterProvider->getMeter(
            $name,
            arg($req, 'version'),
            arg($req, 'schema_url'),
            arg($req, 'attributes') ?? []
        );
    }
    return jsonResponse(new stdClass());
}));
$router->addRoute('POST', '/metrics/otel/create_counter', new ClosureRequestHandler(function (Request $req) use (&$otelMeters, &$otelCounters) {
    $meterName = arg($req, 'meter_name');
    if (!isset($otelMeters[$meterName])) {
        return new Response(status: 400, headers: ['content-type' => 'application/json'], body: json_encode([
            'success' => false, 'message' => 'Unknown meter: ' . $meterName,
        ]));
    }
    $name = arg($req, 'name');
    $unit = arg($req, 'unit');
    $description = arg($req, 'description');
    $key = json_encode([$meterName, $name, $unit, $description]);
    $otelCounters[$key] = $otelMeters[$meterName]->createCounter($name, $unit, $description);
    return jsonResponse(new stdClass());
}));
$router->addRoute('POST', '/metrics/otel/counter_add', new ClosureRequestHandler(function (Request $req) use (&$otelCounters) {
    $key = json_encode([arg($req, 'meter_name'), arg($req, 'name'), arg($req, 'unit'), arg($req, 'description')]);
    if (!isset($otelCounters[$key])) {
        return new Response(status: 400, headers: ['content-type' => 'application/json'], body: json_encode([
            'success' => false, 'message' => 'Unknown counter: ' . $key,
        ]));
    }
    $otelCounters[$key]->add(arg($req, 'value'), arg($req, 'attributes') ?? []);
    return jsonResponse(new stdClass());
}));
// Keep instrument handles alive for recording and asynchronous collection.
foreach ([
    'updowncounter' => ['createUpDownCounter', 'add'],
    'gauge' => ['createGauge', 'record'],
    'histogram' => ['createHistogram', 'record'],
] as $kind => [$createMethod, $recordMethod]) {
    $router->addRoute('POST', '/metrics/otel/create_' . $kind, new ClosureRequestHandler(function (Request $req) use (&$otelMeters, &$otelMetricInstruments, $kind, $createMethod) {
        $meterName = arg($req, 'meter_name');
        if (!isset($otelMeters[$meterName])) {
            return new Response(status: 400, headers: ['content-type' => 'application/json'], body: json_encode([
                'success' => false, 'message' => 'Unknown meter: ' . $meterName,
            ]));
        }
        $name = arg($req, 'name');
        $unit = arg($req, 'unit');
        $description = arg($req, 'description');
        $key = json_encode([$meterName, $kind, $name, $unit, $description]);
        $otelMetricInstruments[$key] = $otelMeters[$meterName]->$createMethod($name, $unit, $description);
        return jsonResponse(new stdClass());
    }));
    $router->addRoute('POST', '/metrics/otel/' . $kind . '_' . $recordMethod, new ClosureRequestHandler(function (Request $req) use (&$otelMetricInstruments, $kind, $recordMethod) {
        $key = json_encode([arg($req, 'meter_name'), $kind, arg($req, 'name'), arg($req, 'unit'), arg($req, 'description')]);
        if (!isset($otelMetricInstruments[$key])) {
            return new Response(status: 400, headers: ['content-type' => 'application/json'], body: json_encode([
                'success' => false, 'message' => 'Unknown instrument: ' . $key,
            ]));
        }
        $otelMetricInstruments[$key]->$recordMethod(arg($req, 'value'), arg($req, 'attributes') ?? []);
        return jsonResponse(new stdClass());
    }));
}
foreach ([
    'counter' => 'createObservableCounter',
    'updowncounter' => 'createObservableUpDownCounter',
    'gauge' => 'createObservableGauge',
] as $kind => $createMethod) {
    $router->addRoute('POST', '/metrics/otel/create_asynchronous_' . $kind, new ClosureRequestHandler(function (Request $req) use (&$otelMeters, &$otelMetricInstruments, &$otelAsynchronousObservations, $kind, $createMethod) {
        $meterName = arg($req, 'meter_name');
        if (!isset($otelMeters[$meterName])) {
            return new Response(status: 400, headers: ['content-type' => 'application/json'], body: json_encode([
                'success' => false, 'message' => 'Unknown meter: ' . $meterName,
            ]));
        }
        $name = arg($req, 'name');
        $unit = arg($req, 'unit');
        $description = arg($req, 'description');
        $key = json_encode([$meterName, 'asynchronous_' . $kind, $name, $unit, $description]);
        $otelAsynchronousObservations[$key] = [['value' => arg($req, 'value'), 'attributes' => arg($req, 'attributes') ?? []]];
        // The callback reports the observations currently stored for this instrument.
        $callback = function (\OpenTelemetry\API\Metrics\ObserverInterface $observer) use (&$otelAsynchronousObservations, $key): void {
            foreach ($otelAsynchronousObservations[$key] ?? [] as $observation) {
                $observer->observe($observation['value'], $observation['attributes'] ?? []);
            }
        };
        $otelMetricInstruments[$key] = $otelMeters[$meterName]->$createMethod($name, $unit, $description, [], $callback);
        return jsonResponse(new stdClass());
    }));
}
$router->addRoute('POST', '/metrics/otel/set_asynchronous_observations', new ClosureRequestHandler(function (Request $req) use (&$otelAsynchronousObservations) {
    $key = json_encode([arg($req, 'meter_name'), 'asynchronous_' . arg($req, 'kind'), arg($req, 'name'), arg($req, 'unit'), arg($req, 'description')]);
    $otelAsynchronousObservations[$key] = arg($req, 'observations') ?? [];
    return jsonResponse(new stdClass());
}));
$router->addRoute('POST', '/metrics/otel/force_flush', new ClosureRequestHandler(function () use ($sdkMeterProvider) {
    // The API no-op provider has no buffered metrics or flush method.
    if ($sdkMeterProvider instanceof NoopMeterProvider) {
        return jsonResponse(['success' => true]);
    }
    return jsonResponse(['success' => $sdkMeterProvider->forceFlush()]);
}));
$router->addRoute('POST', '/metrics/otel/shutdown', new ClosureRequestHandler(function () use ($sdkMeterProvider) {
    if (!method_exists($sdkMeterProvider, 'shutdown')) {
        return jsonResponse(['success' => false]);
    }
    try {
        return jsonResponse(['success' => $sdkMeterProvider->shutdown()]);
    } catch (\Throwable $e) {
        return jsonResponse(['success' => false]);
    }
}));
$router->addRoute('POST', '/ffe/start', new ClosureRequestHandler(function (Request $req) use (&$ffeClient) {
    if (!class_exists('\\DDTrace\\FeatureFlags\\Client')) {
        return new Response(status: 500, headers: ['content-type' => 'application/json'], body: json_encode([
            'success' => false,
            'message' => 'DDTrace\\FeatureFlags\\Client is not available',
        ]));
    }

    $configuration = arg($req, 'configuration');
    if ($configuration !== null) {
        if (!function_exists('\\DDTrace\\Testing\\ffe_load_config')) {
            return new Response(status: 500, headers: ['content-type' => 'application/json'], body: json_encode([
                'success' => false,
                'message' => 'DDTrace\\Testing\\ffe_load_config is not available',
            ]));
        }

        $configurationJson = json_encode($configuration);
        if (!is_string($configurationJson) || !\DDTrace\Testing\ffe_load_config($configurationJson)) {
            return new Response(status: 500, headers: ['content-type' => 'application/json'], body: json_encode([
                'success' => false,
                'message' => 'Failed to load FFE test configuration',
            ]));
        }
    }

    if ($configuration === null
        && getenv('DD_FEATURE_FLAGS_CONFIGURATION_SOURCE') === 'remote_config'
        && function_exists('dd_trace_internal_fn')) {
        // Apply delivered Remote Config while this CLI server is waiting on I/O.
        \dd_trace_internal_fn('await_ffe_config');
    }

    $ffeClient = new \DDTrace\FeatureFlags\Client();
    if (getenv('SYSTEM_TESTS_FFE_OPENFEATURE') === 'true') {
        ffeOpenFeatureClient();
    }

    return jsonResponse(['success' => true]);
}));
$router->addRoute('POST', '/ffe/evaluate', new ClosureRequestHandler(function (Request $req) use (&$ffeClient) {
    if ($ffeClient === null) {
        $ffeClient = new \DDTrace\FeatureFlags\Client();
    }

    $variationType = arg($req, 'variationType');
    $defaultValue = ffeNormalizeDefaultValue(arg($req, 'defaultValue'), $variationType);
    $targetingKey = arg($req, 'targetingKey');
    if ($targetingKey !== null) {
        $targetingKey = (string)$targetingKey;
    }
    $attributes = arg($req, 'attributes') ?? [];
    if (!is_array($attributes)) {
        $attributes = [];
    }

    try {
        if (getenv('SYSTEM_TESTS_FFE_OPENFEATURE') === 'true') {
            return jsonResponse(ffeOpenFeatureEvaluate(
                arg($req, 'flag'), $variationType, $defaultValue, $targetingKey, $attributes,
                arg($req, 'failAfterHook') === true
            ));
        }
        if (arg($req, 'failAfterHook')) {
            throw new LogicException('After hook tests require SYSTEM_TESTS_FFE_OPENFEATURE=true');
        }
        $details = ffeEvaluate(
            $ffeClient,
            arg($req, 'flag'),
            $variationType,
            $defaultValue,
            $targetingKey,
            $attributes
        );

        return jsonResponse(ffeDetailsPayload($details));
    } catch (Throwable $e) {
        return jsonResponse([
            'value' => $defaultValue,
            'reason' => 'ERROR',
            'variant' => null,
            'errorCode' => 'GENERAL',
            'errorMessage' => $e->getMessage(),
        ]);
    } finally {
        // This CLI server has one PHP request lifetime for all HTTP evaluations.
        // Hand off queued telemetry after each evaluation request, in both modes.
        if (function_exists('\\DDTrace\\Testing\\flush_ffe_exposures')) {
            \DDTrace\Testing\flush_ffe_exposures();
        }
        if (function_exists('\\DDTrace\\Internal\\flush_ffe_evaluation_metrics')) {
            \DDTrace\Internal\flush_ffe_evaluation_metrics();
        }
    }
}));
$router->addRoute('POST', '/trace/span/start', new ClosureRequestHandler(function (Request $req) use (&$spans, &$activeSpan, &$spansDistributedTracingHeaders) {
    if ($parent = arg($req, 'parent_id')) {
        if (isset($spans[$parent])) {
            \DDTrace\switch_stack($spans[$parent]);
            \DDTrace\create_stack();
            $span = \DDTrace\start_span();
        } elseif (isset($spansDistributedTracingHeaders[$parent])) {
            $span = \DDTrace\start_trace_span();
            $distributedTracingHeaders = $spansDistributedTracingHeaders[$parent];
            \DDTrace\consume_distributed_tracing_headers($distributedTracingHeaders);
        } else {
            $span = \DDTrace\start_trace_span();
        }
    } else {
        $span = \DDTrace\start_trace_span();
    }
    $span->name = arg($req, 'name');
    $service = arg($req, 'service');
    $span->service = !is_null($service) && $service !== '' ? $service : $span->service;
    $span->type = arg($req, 'type');
    $span->resource = arg($req, 'resource');

    if ($tags = arg($req, 'span_tags')) {
        foreach ($tags as $tag) { // [ 0 => [tag, value], 1 => [tag, value], ... ]
            list($key, $value) = $tag;
            $span->meta[$key] = $value;
        }
    }

    if (\dd_trace_env_config("DD_TRACE_ENABLED")) {
        $spanId = $span->id;
    } else {
        // Workaround for error "Typed property DDTrace\SpanData::$id must not be accessed before initialization"
        // when tracing is disabled. In this case, the tracer creates only a "dummy" span without an "id".
        $spanId = 42;
    }

    $spans[$spanId] = $span;
    $activeSpan = $span;
    return jsonResponse([
        "span_id" => $spanId,
        "trace_id" => \DDTrace\trace_id(),
    ]);
}));
$router->addRoute('POST', '/trace/span/inject_headers', new ClosureRequestHandler(function (Request $req) use (&$spans) {
    $span = $spans[arg($req, 'span_id')];
    \DDTrace\switch_stack($span);
    $headers = \DDTrace\generate_distributed_tracing_headers();
    return jsonResponse(["http_headers" => array_map(null, array_keys($headers), $headers)]);
}));
$router->addRoute('POST', '/trace/span/extract_headers', new ClosureRequestHandler(function (Request $req) use (&$spans, &$spansDistributedTracingHeaders) {
    $headers = arg($req, 'http_headers');
    # Hack: Create a span from the extracted headers to retrieve the parent_id in the distrivuted tracing headers
    # Avoid finishing this span to prevent it from being sent to the agent. This endpoint should only be used to extract headers.
    $span = \DDTrace\start_span();
    $headers = array_merge(...array_map(fn($h) => [strtolower($h[0]) => $h[1]], $headers));
    $callback = function ($headername) use ($headers) {
        return $headers[$headername] ?? null;
    };
    \DDTrace\consume_distributed_tracing_headers($callback);
    $spanID = $span->parentId ?? null;
    if (!$spanID && !empty($span->baggage)) {
        // Baggage-only extraction has no remote parent ID. Keep an app context
        // handle so start can replay the extracted headers through the SDK.
        $spanID = $span->id;
    }
    $spansDistributedTracingHeaders[$spanID] = $headers;
    return jsonResponse(["span_id" => $spanID]);
}));
$router->addRoute('POST', '/trace/span/set_resource', new ClosureRequestHandler(function (Request $req) use (&$spans) {
    $span = $spans[arg($req, 'span_id')];
    $span->resource = arg($req, 'resource');
    return jsonResponse([]);
}));
$router->addRoute('POST', '/trace/span/set_meta', new ClosureRequestHandler(function (Request $req) use (&$spans) {
    $span = $spans[arg($req, 'span_id')];
    if (is_null(arg($req, 'value'))) {
        unset($span->meta[arg($req, 'key')]);
    } else {
        $span->meta[arg($req, 'key')] = arg($req, 'value');
    }
    return jsonResponse([]);
}));
$router->addRoute('POST', '/trace/span/set_metric', new ClosureRequestHandler(function (Request $req) use (&$spans) {
    $span = $spans[arg($req, 'span_id')];
    if (is_null(arg($req, 'value'))) {
        unset($span->metrics[arg($req, 'key')]);
    } else {
        $span->metrics[arg($req, 'key')] = arg($req, 'value');
    }
    return jsonResponse([]);
}));
$router->addRoute('POST', '/trace/span/manual_keep', new ClosureRequestHandler(function (Request $req) use (&$spans) {
    $span = $spans[arg($req, 'span_id')];
    $span->meta[Tag::MANUAL_KEEP] = true;
    return jsonResponse([]);
}));
$router->addRoute('POST', '/trace/span/manual_drop', new ClosureRequestHandler(function (Request $req) use (&$spans) {
    $span = $spans[arg($req, 'span_id')];
    $span->meta[Tag::MANUAL_DROP] = true;
    return jsonResponse([]);
}));
$router->addRoute('POST', '/trace/span/error', new ClosureRequestHandler(function (Request $req) use (&$spans) {
    $span = $spans[arg($req, 'span_id')];
    $span->meta['error.msg'] = arg($req, 'message');
    $span->meta['error.type'] = arg($req, 'type');
    $span->meta['error.stack'] = arg($req, 'stack');
    return jsonResponse([]);
}));
$router->addRoute('POST', '/trace/span/add_event', new ClosureRequestHandler(function (Request $req) use (&$spans, &$closed_spans) {
    $span = $spans[arg($req, 'span_id')];
    $name = arg($req, 'name');
    $attributes = arg($req, 'attributes');
    $timestamp = arg($req, 'timestamp');

    $event = new \DDTrace\SpanEvent($name, $attributes, $timestamp * 1000);
    $span->events[] = $event;

    return jsonResponse([]);
}));
$router->addRoute('POST', '/trace/span/add_link', new ClosureRequestHandler(function (Request $req) use (&$spans, &$closed_spans) {
    $span = $spans[arg($req, 'span_id')];
    $parent_id = arg($req, 'parent_id');
    $link = ($spans[$parent_id] ?? $closed_spans[$parent_id])->getLink();
    $link->attributes = ($link->attributes ?? []) + (arg($req, "attributes") ?? []);
    $span->links[] = $link;
    return jsonResponse([]);
}));
$router->addRoute('POST', '/trace/span/finish', new ClosureRequestHandler(function (Request $req) use (&$spans, &$closed_spans, &$activeSpan, &$spansDistributedTracingHeaders) {
    $span_id = arg($req, 'span_id');

    if (!isset($spans[$span_id])) {
        return jsonResponse([]);
    }

    $span = $spans[$span_id];
    \DDTrace\switch_stack($span);
    $spansDistributedTracingHeaders[$span_id] = \DDTrace\generate_distributed_tracing_headers();
    \DDTrace\close_span();
    $closed_spans[$span_id] = $span;
    unset($spans[$span_id]);

    $activeSpan = $span->parent ?? end($spans) ?? null;

    return jsonResponse([]);
}));
$router->addRoute('POST', '/trace/span/flush', new ClosureRequestHandler(function () use (&$spans) {
    dd_trace_synchronous_flush(1000); # flush spans with a timeout of 1s
    return jsonResponse([]);
}));
$router->addRoute('POST', '/trace/stats/flush', new ClosureRequestHandler(function () use (&$spans) {
    # NOP: php doesn't expose an API to flush trace stats
    return jsonResponse([]);
}));
$router->addRoute('GET', '/trace/agent/ensure_agent_info', new ClosureRequestHandler(function () {
    $ready = dd_trace_internal_fn('await_agent_info');
    return jsonResponse(['ready' => $ready]);
}));
$router->addRoute('GET', '/trace/span/current', new ClosureRequestHandler(function () use (&$spans, &$activeSpan) {
    $span = $activeSpan;

    if ($span instanceof \DDTrace\RootSpanData) {
        $payload = [
            "span_id" => $span->id,
            "trace_id" => $span->traceId,
        ];
    } elseif ($span instanceof \DDTrace\SpanData) {
        $rootSpan = $span;
        while ($rootSpan && !$rootSpan instanceof \DDTrace\RootSpanData && $rootSpan->parent) {
            $rootSpan = $rootSpan->parent;
        }
        $payload = [
            "span_id" => $span->id,
            "trace_id" => $rootSpan->traceId,
        ];
    } else {
        $payload = [];
    }

    return jsonResponse($payload);
}));
$router->addRoute('POST', '/trace/otel/start_span', new ClosureRequestHandler(function (Request $req) use (&$spans, &$otelSpans, &$scopes, &$activeSpan) {
    $name = arg($req, 'name');
    $timestamp = arg($req, 'timestamp');
    $spanKind = arg($req, 'span_kind');
    $parentId = arg($req, 'parent_id');
    $attributes = arg($req, 'attributes');

    $tracer = (new TracerProvider())->getTracer('OpenTelemetry.PHPTestTracer');

    $spanBuilder = $tracer->spanBuilder($name);
    if ($parentId) {
        if (isset($otelSpans[$parentId])) {
            $parentSpan = $otelSpans[$parentId];
        } elseif (isset($spans[$parentId])) {
            $parentSpan = $spans[$parentId];

            // Reconcile the stack
            \DDTrace\switch_stack($parentSpan);
            $parentSpan = Span::getCurrent();
            $otelSpans[$parentId] = $parentSpan;
        } else {
            return jsonResponse([]);
        }

        /** @var ?Span $parentSpan */
        $contextWithParentSpan = $parentSpan->storeInContext(OpenTelemetry\Context\Context::getRoot());
        $spanBuilder->setParent($contextWithParentSpan);
    }

    $spanKind = remappedSpanKind($spanKind);
    if ($spanKind !==  null) {
        $spanBuilder->setSpanKind($spanKind);
    }

    if ($timestamp) {
        $spanBuilder->setStartTimestamp($timestamp * 1000); // ms -> ns
    }

    $links = [];
    if ($span_links = arg($req, 'links')) {
        foreach ($span_links as $span_link) {
            $span_link_attributes = isset($span_link["attributes"]) ? $span_link["attributes"] : [];
            $span_link_parent_id = $span_link["parent_id"];
            $span_context = $otelSpans[$span_link_parent_id]->getContext();
            $spanBuilder->addLink($span_context, $span_link_attributes);
        }
    }

    if ($attributes) {
        $spanBuilder->setAttributes($attributes);
    }

    /** @var SDK\Span $span */
    $span = $spanBuilder->startSpan();
    $spanId = convertBase16ToBase10($span->getContext()->getSpanId());
    $traceId = convertBase16ToBase10($span->getContext()->getTraceId());
    $scopes[$spanId] = $span->activate();
    $otelSpans[$spanId] = $span;
    $spans[$spanId] = $span->getDDSpan();
    $activeSpan = $span->getDDSpan();

    return jsonResponse([
        'span_id' => $spanId,
        'trace_id' => $traceId
    ]);
}));
$router->addRoute('POST', '/trace/otel/end_span', new ClosureRequestHandler(function (Request $req) use (&$spans, &$otelSpans, &$closed_spans, &$scopes, &$activeSpan) {
    $spanId = arg($req, 'id');
    $timestamp = arg($req, 'timestamp');

    /** @var ?Span $span */
    $span = $otelSpans[$spanId];
    if ($span) {
        $scope = $scopes[$spanId];
        $scope?->detach();
        $span->end($timestamp ? $timestamp * 1000 : null);
        $ddSpan = $span->getDDSpan();
        unset($spans[$spanId]);
        $activeSpan = $ddSpan->parent ?? end($spans) ?? null;
        $closed_spans[$spanId] = $ddSpan;
    }

    return jsonResponse([]);
}));
$router->addRoute('POST', '/trace/otel/set_attributes', new ClosureRequestHandler(function (Request $req) use (&$otelSpans) {
    $spanId = arg($req, 'span_id');
    $attributes = arg($req, 'attributes');

    /** @var ?Span $span */
    $span = $otelSpans[$spanId];
    if ($span) {
        $span->setAttributes($attributes);
    }

    return jsonResponse([]);
}));
$router->addRoute('POST', '/trace/otel/set_name', new ClosureRequestHandler(function (Request $req) use (&$otelSpans) {
    $spanId = arg($req, 'span_id');
    $name = arg($req, 'name');

    /** @var ?Span $span */
    $span = $otelSpans[$spanId];
    if ($span) {
        $span->updateName($name);
    }

    return jsonResponse([]);
}));
$router->addRoute('POST', '/trace/otel/set_status', new ClosureRequestHandler(function (Request $req) use (&$otelSpans) {
    $spanId = arg($req, 'span_id');
    $code = arg($req, 'code');
    $description = arg($req, 'description');

    switch ($code) {
        case 'UNSET':
            $code = StatusCode::STATUS_UNSET;
            break;
        case 'OK':
            $code = StatusCode::STATUS_OK;
            break;
        case 'ERROR':
            $code = StatusCode::STATUS_ERROR;
            break;
    }

    /** @var ?Span $span */
    $span = $otelSpans[$spanId];
    $span?->setStatus($code, $description);

    return jsonResponse([]);
}));
$router->addRoute('POST', '/trace/otel/flush', new ClosureRequestHandler(function (Request $req) {
    $timeout = (arg($req, 'seconds') ?: 0.1) * 1000; # convert timeout to ms
    dd_trace_synchronous_flush($timeout);
    return jsonResponse([
        'success' => true
    ]);
}));
$router->addRoute('POST', '/trace/otel/is_recording', new ClosureRequestHandler(function (Request $req) use (&$otelSpans) {
    $spanId = arg($req, 'span_id');

    /** @var ?Span $span */
    $span = $otelSpans[$spanId];
    if ($span) {
        return jsonResponse([
            'is_recording' => $span->isRecording()
        ]);
    }

    return jsonResponse([]);
}));
$router->addRoute('POST', '/trace/otel/span_context', new ClosureRequestHandler(function (Request $req) use (&$otelSpans) {
    $spanId = arg($req, 'span_id');

    /** @var ?SDK\Span $span */
    $span = $otelSpans[$spanId];
    if ($span) {
        $spanContext = $span->getContext();

        return jsonResponse([
            'trace_id' => $spanContext->getTraceId(),
            'span_id' => convertBase16ToBase10($spanContext->getSpanId()),
            'trace_flags' => $spanContext->getTraceFlags() ? '01' : '00',
            'trace_state' => (string) $spanContext->getTraceState(), // Implements __toString()
            'remote' => $spanContext->isRemote()
        ]);
    }

    return jsonResponse([]);
}));
$router->addRoute('GET', '/trace/otel/current_span', new ClosureRequestHandler(function (Request $req) use (&$otelSpans, &$spans, &$activeSpan) {
    \DDTrace\switch_stack($activeSpan);
    $span = Span::getCurrent();
    $otelSpanId = $span->getContext()->getSpanId();
    $otelTraceId = $span->getContext()->getTraceId();
    $spanId = convertBase16ToBase10($otelSpanId);
    $traceId = convertBase16ToBase10($otelTraceId);

    if ($otelSpanId !== \OpenTelemetry\API\Trace\SpanContextValidator::INVALID_SPAN && $otelTraceId !== \OpenTelemetry\API\Trace\SpanContextValidator::INVALID_TRACE) {
        $otelSpans[$spanId] = $span;
    }

    return jsonResponse([
        'span_id' => (string)$spanId,
        'trace_id' => (string)$traceId,
    ]);
}));
$router->addRoute('POST', '/trace/otel/add_event', new ClosureRequestHandler(function (Request $req) use (&$otelSpans) {
    $spanId = arg($req, 'span_id');
    $name = arg($req, 'name');
    $attributes = arg($req, 'attributes');
    $timestamp = arg($req, 'timestamp');

    /** @var ?SDK\Span $span */
    $span = $otelSpans[$spanId];

    if ($span) {
        $span->addEvent($name, $attributes ?? [], (int)($timestamp * 1000));
    }

    return jsonResponse([]);
}));
$router->addRoute('POST', '/trace/otel/record_exception', new ClosureRequestHandler(function (Request $req) use (&$otelSpans) {
    $spanId = arg($req, 'span_id');
    $message = arg($req, 'message');
    $attributes = arg($req, 'attributes');

    /** @var ?SDK\Span $span */
    $span = $otelSpans[$spanId];

    if ($span) {
        $span->recordException(new \Exception($message), $attributes ?? []);
    }

    return jsonResponse([]);
}));
$router->addRoute('POST', '/otel/logger/create', new ClosureRequestHandler(function (Request $req) use (&$loggerDict, &$sdkLoggerProvider) {
    $name = arg($req, 'name');

    if (isset($loggerDict[$name])) {
        return jsonResponse(['success' => false]);
    }

    $version = arg($req, 'version');
    $schemaUrl = arg($req, 'schema_url');
    $attributes = arg($req, 'attributes') ?? [];

    // Route through Monolog + OTel handler so the LogsIntegration (PSR-3 hook)
    // runs and we exercise the actual log-injection mutex behavior. The handler
    // calls $provider->getLogger($monologChannel) without the scope params from
    // create_logger, so we wrap the SDK provider to inject them when asked.
    $scopedProvider = new class($sdkLoggerProvider, $version, $schemaUrl, $attributes) implements OtelLoggerProviderInterface {
        public function __construct(
            private OtelLoggerProviderInterface $inner,
            private ?string $version,
            private ?string $schemaUrl,
            private iterable $attributes,
        ) {}
        public function getLogger(string $name, ?string $version = null, ?string $schemaUrl = null, iterable $attributes = []): OtelLoggerInterface {
            return $this->inner->getLogger($name, $this->version, $this->schemaUrl, $this->attributes);
        }
    };

    // Use a subclass of the OTel Monolog handler so the LogsIntegration
    // instanceof check still matches, but override write() to emit with OTel-
    // canonical severity_text values ("WARN"/"FATAL") instead of Monolog's
    // "WARNING"/"CRITICAL"/etc — LogRecord::with() doesn't let us mutate
    // level_name (it's derived from the Level enum), so re-implementing the
    // small write() body is the cleanest path.
    $handler = new class($scopedProvider, Logger::DEBUG) extends OtelMonologHandler {
        public function __construct(private OtelLoggerProviderInterface $provider, $level) {
            parent::__construct($provider, $level);
        }
        protected function write($record): void {
            static $severity = [
                'DEBUG'     => [5,  'DEBUG'],
                'INFO'      => [9,  'INFO'],
                'NOTICE'    => [10, 'INFO'],
                'WARNING'   => [13, 'WARN'],
                'ERROR'     => [17, 'ERROR'],
                'CRITICAL'  => [21, 'FATAL'],
                'ALERT'     => [22, 'FATAL'],
                'EMERGENCY' => [23, 'FATAL'],
            ];
            [$number, $text] = $severity[$record['level_name']] ?? [9, 'INFO'];
            $logRecord = (new LogRecord())
                ->setTimestamp((int) $record['datetime']->format('Uu') * 1000)
                ->setSeverityNumber($number)
                ->setSeverityText($text)
                ->setBody($record['message']);
            $this->provider->getLogger($record['channel'])->emit($logRecord);
        }
    };

    $monologLogger = new Logger($name);
    $monologLogger->pushHandler($handler);
    $loggerDict[$name] = $monologLogger;

    return jsonResponse(['success' => true]);
}));
$router->addRoute('POST', '/otel/logger/write', new ClosureRequestHandler(function (Request $req) use (&$loggerDict, &$otelSpans, &$spans) {
    $loggerName = arg($req, 'logger_name');
    $level = arg($req, 'level');
    $message = arg($req, 'message');
    $spanId = arg($req, 'span_id');

    if (!isset($loggerDict[$loggerName])) {
        return jsonResponse(['success' => false]);
    }

    // Map the test client's level string to a PSR-3 level. The OTel Monolog
    // handler then maps PSR-3 -> OTel SeverityNumber.
    $psr3Map = [
        'TRACE' => 'debug',
        'DEBUG' => 'debug',
        'INFO'  => 'info',
        'WARN'  => 'warning',
        'ERROR' => 'error',
        'FATAL' => 'critical',
    ];
    $psr3Level = $psr3Map[strtoupper((string)$level)] ?? 'info';

    $scope = null;
    if ($spanId !== null) {
        if (isset($otelSpans[$spanId])) {
            $scope = $otelSpans[$spanId]->activate();
        } elseif (isset($spans[$spanId])) {
            \DDTrace\switch_stack($spans[$spanId]);
        }
    }
    try {
        $loggerDict[$loggerName]->log($psr3Level, $message);
    } finally {
        if ($scope !== null) {
            $scope->detach();
        }
    }

    return jsonResponse(['success' => true]);
}));
$router->addRoute('POST', '/log/otel/flush', new ClosureRequestHandler(function (Request $req) use (&$sdkLoggerProvider) {
    try {
        // The API no-op provider has no buffered logs or flush method.
        if ($sdkLoggerProvider instanceof NoopLoggerProvider) {
            return jsonResponse(['success' => true, 'message' => get_class($sdkLoggerProvider)]);
        }
        return jsonResponse(['success' => $sdkLoggerProvider->forceFlush(), 'message' => get_class($sdkLoggerProvider)]);
    } catch (\Throwable $e) {
        return jsonResponse(['success' => false, 'message' => 'Error: ' . $e->getMessage()]);
    }
}));
$router->addRoute('POST', '/trace/diagnostics/log_level', new ClosureRequestHandler(function (Request $req) {
    // Exercise real SDK diagnostics without changing its logger configuration.
    // The invalid start time emits WARN; updating an unfinished span emits ERROR.
    try {
        \DDTrace\start_span([]);
    } catch (\TypeError $error) {
        // The SDK logs the invalid argument before PHP reports its type error.
    }

    $previousStack = \DDTrace\active_stack();
    $span = \DDTrace\start_trace_span();
    try {
        \DDTrace\update_span_duration($span);
    } finally {
        \DDTrace\close_span();
        \DDTrace\switch_stack($previousStack);
    }

    return jsonResponse(['success' => true]);
}));

function readOtelProperty(?object $instance, string $name): mixed
{
    if ($instance === null) {
        return null;
    }
    $reflection = new ReflectionObject($instance);
    if (!$reflection->hasProperty($name)) {
        return null;
    }
    $property = $reflection->getProperty($name);
    return $property->isInitialized($instance) ? $property->getValue($instance) : null;
}

function otlpExporterTimeout(iterable $processors): ?string
{
    $timeouts = [];
    foreach ($processors as $processor) {
        $children = readOtelProperty($processor, 'processors');
        if ($children !== null) {
            $timeout = otlpExporterTimeout($children);
            if ($timeout !== null) {
                $timeouts[] = $timeout;
            }
            continue;
        }
        $exporter = readOtelProperty($processor, 'exporter');
        if (!$exporter instanceof \OpenTelemetry\Contrib\Otlp\LogsExporter &&
            !$exporter instanceof \OpenTelemetry\Contrib\Otlp\MetricExporter) {
            continue;
        }
        $client = readOtelProperty(readOtelProperty($exporter, 'transport'), 'client');
        $timeout = null;
        if ($client instanceof \GuzzleHttp\Client) {
            $timeout = $client->getConfig('timeout');
        } elseif ($client instanceof \Symfony\Component\HttpClient\Psr18Client) {
            $options = readOtelProperty(readOtelProperty($client, 'client'), 'defaultOptions');
            $timeout = $options['max_duration'] ?? null;
        }
        if (is_int($timeout) || is_float($timeout)) {
            $timeouts[] = (string) (int) ($timeout * 1000);
        }
    }
    return count($timeouts) === 1 ? $timeouts[0] : null;
}

function batchLogRecordProcessors(iterable $processors): array
{
    $batchProcessors = [];
    foreach ($processors as $processor) {
        $children = readOtelProperty($processor, 'processors');
        if ($children !== null) {
            $batchProcessors = array_merge($batchProcessors, batchLogRecordProcessors($children));
        } elseif ($processor instanceof \OpenTelemetry\SDK\Logs\Processor\BatchLogRecordProcessor) {
            $batchProcessors[] = $processor;
        }
    }
    return $batchProcessors;
}

function blrpEffectiveConfig(?object $processor): array
{
    $batchProcessors = batchLogRecordProcessors([$processor]);
    if (count($batchProcessors) !== 1) {
        return [];
    }
    $batchProcessor = $batchProcessors[0];
    return [
        'otel_blrp_schedule_delay_ms' => (string) intdiv(readOtelProperty($batchProcessor, 'scheduledDelayNanos'), 1_000_000),
        // The processor validates the export timeout but does not store it, so
        // report the value its factory resolved and passed to the constructor.
        'otel_blrp_export_timeout_ms' => (string) \OpenTelemetry\SDK\Common\Configuration\Configuration::getInt(
            \OpenTelemetry\SDK\Common\Configuration\Variables::OTEL_BLRP_EXPORT_TIMEOUT
        ),
        'otel_blrp_max_queue_size' => (string) readOtelProperty($batchProcessor, 'maxQueueSize'),
        'otel_blrp_max_export_batch_size' => (string) readOtelProperty($batchProcessor, 'maxExportBatchSize'),
    ];
}

$router->addRoute('GET', '/trace/config', new ClosureRequestHandler(function (Request $req) use ($sdkMeterProvider, $sdkLoggerProvider) {

    $tags_array = \dd_trace_env_config("DD_TAGS");
    $propagation_array = \dd_trace_env_config("DD_TRACE_PROPAGATION_STYLE");

    $config_tags = [];
    $config_propagation = "";

    if (!empty($tags_array)) {
        $callback = fn(string $k, string $v): string => "$k:$v";
        $config_tags = array_map($callback, array_keys($tags_array), array_values($tags_array));
    }

    if (!empty($propagation_array)) {
        $config_propagation = implode(",", array_keys($propagation_array));
    }

    $config = array(
        'otel_exporter_otlp_metrics_timeout_ms' => otlpExporterTimeout(readOtelProperty($sdkMeterProvider, 'metricReaders') ?? []),
        'otel_exporter_otlp_logs_timeout_ms' => otlpExporterTimeout(
            [readOtelProperty(readOtelProperty($sdkLoggerProvider, 'loggerSharedState'), 'processor')]
        ),
        'dd_service' => trim(var_export(\dd_trace_env_config("DD_SERVICE"), true), "'"),
        'dd_env' => trim(var_export(\dd_trace_env_config("DD_ENV"), true), "'"),
        'dd_version' => trim(var_export(\dd_trace_env_config("DD_VERSION"), true), "'"),
        'dd_trace_sample_rate' => var_export(\dd_trace_env_config("DD_TRACE_SAMPLE_RATE"), true),
        'dd_trace_enabled' => var_export(\dd_trace_env_config("DD_TRACE_ENABLED"), true),
        'dd_runtime_metrics_enabled' => 'false', // PHP doesn't implement DD_RUNTIME_METRICS_ENABLED
        'dd_tags' => $config_tags,
        'dd_trace_propagation_style' => $config_propagation,
        'dd_trace_debug' => var_export(\dd_trace_env_config("DD_TRACE_DEBUG"), true),
        'dd_trace_otel_enabled' => var_export(\dd_trace_env_config("DD_TRACE_OTEL_ENABLED"), true),
        'dd_log_level' => trim(var_export(\dd_trace_env_config("DD_TRACE_LOG_LEVEL"), true), "'"),
        'dd_trace_agent_url' => trim(var_export(\dd_trace_env_config("DD_TRACE_AGENT_URL"), true), "'"),
        'dd_trace_rate_limit' => var_export(\dd_trace_env_config("DD_TRACE_RATE_LIMIT"), true),
        'dd_dogstatsd_port' => trim(var_export(\dd_trace_env_config("DD_DOGSTATSD_PORT"), true), "'"),
        'dd_dogstatsd_host' => trim(var_export(\dd_trace_env_config("DD_DOGSTATSD_HOST"), true), "'"),
        'dd_profiling_enabled' => strtolower(trim(ini_get("datadog.profiling.enabled"), "'")),
        'dd_data_streams_enabled' => 'false', // PHP doesn't implement DD_DATA_STREAMS_ENABLED
        'dd_logs_injection' => strtolower(trim(ini_get("datadog.logs_injection"), "'")),
    ) + blrpEffectiveConfig(readOtelProperty(readOtelProperty($sdkLoggerProvider, 'loggerSharedState'), 'processor'));
    return jsonResponse(array(
        'config' => $config
    ));

}));
$router->addRoute('GET', '/trace/crash', new ClosureRequestHandler(function (Request $req) use (&$otelSpans) {
    posix_kill(posix_getpid(), 11);

    return jsonResponse([]);
}));

$middleware = new class implements Middleware {
    public function handleRequest(Request $request, RequestHandler $next): Response {
        $response = $next->handleRequest($request);
        dd_trace_internal_fn("finalize_telemetry");
        return $response;
    }
};
$stackedHandler = Middleware\stackMiddleware($router, $middleware);

$server->start($stackedHandler, $errorHandler);

$signal = trapSignal([SIGINT, SIGTERM]);
$logger->info("Caught signal $signal, stopping server");

$server->stop();
