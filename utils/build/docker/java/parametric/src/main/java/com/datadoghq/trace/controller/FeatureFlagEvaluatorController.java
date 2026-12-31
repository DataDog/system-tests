package com.datadoghq.trace.controller;

import static org.springframework.http.MediaType.APPLICATION_JSON_VALUE;

import com.fasterxml.jackson.annotation.JsonAlias;
import datadog.trace.api.openfeature.Provider;
import dev.openfeature.sdk.Client;
import dev.openfeature.sdk.EvaluationContext;
import dev.openfeature.sdk.FeatureProvider;
import dev.openfeature.sdk.FlagEvaluationDetails;
import dev.openfeature.sdk.FlagEvaluationOptions;
import dev.openfeature.sdk.Hook;
import dev.openfeature.sdk.MutableContext;
import dev.openfeature.sdk.NoOpProvider;
import dev.openfeature.sdk.OpenFeatureAPI;
import dev.openfeature.sdk.ProviderState;
import dev.openfeature.sdk.Structure;
import dev.openfeature.sdk.Value;
import dev.openfeature.sdk.exceptions.OpenFeatureError;
import org.slf4j.Logger;
import org.slf4j.LoggerFactory;
import org.springframework.beans.factory.annotation.Autowired;
import org.springframework.context.annotation.Bean;
import org.springframework.context.annotation.Configuration;
import org.springframework.context.annotation.Lazy;
import org.springframework.http.ResponseEntity;
import org.springframework.web.bind.annotation.PostMapping;
import org.springframework.web.bind.annotation.RequestBody;
import org.springframework.web.bind.annotation.RequestMapping;
import org.springframework.web.bind.annotation.RestController;

import java.util.ArrayList;
import java.util.HashMap;
import java.util.List;
import java.util.Map;
import java.util.concurrent.TimeUnit;
import java.util.function.Consumer;

@RestController
@RequestMapping("/ffe")
public class FeatureFlagEvaluatorController {

    private static final Logger LOGGER = LoggerFactory.getLogger(FeatureFlagEvaluatorController.class);

    private static final boolean CAPTURE_HOOK_FEATURES =
            Boolean.parseBoolean(System.getenv("SYSTEM_TESTS_FFE_CAPTURE_HOOK_FEATURES"));
    private static final ThreadLocal<Object> HOOK_FEATURES = new ThreadLocal<>();
    private static volatile Object FLAG_SELECTION;

    // Reflection keeps the app building against dd-openfeature versions without FlagSelection.
    private static void applyFlagSelection(final Provider.Options options, final Object raw) {
        if (!(raw instanceof Map<?, ?> selection)) {
            return;
        }
        try {
            final Class<?> selectionClass = Class.forName("com.datadog.openfeature.FlagSelection");
            Object flagSelection = selectionClass.getConstructor().newInstance();
            if (selection.containsKey("tags")) {
                flagSelection = selectionClass.getMethod("tags", List.class).invoke(flagSelection, selection.get("tags"));
            }
            if (selection.containsKey("keyPatterns")) {
                flagSelection = selectionClass.getMethod("keyPatterns", List.class)
                        .invoke(flagSelection, selection.get("keyPatterns"));
            }
            options.getClass().getMethod("flagSelection", selectionClass).invoke(options, flagSelection);
        } catch (ReflectiveOperationException e) {
            throw new IllegalStateException("Flag selection tests require the FlagSelection provider option", e);
        }
    }

    private static void captureHookFeatures(Client client) {
        // Load the optional public API only for tests whose manifest requires it.
        // Older dd-openfeature versions must still build and run the baseline suite.
        try {
            Class<?> hookClass = Class.forName("com.datadog.openfeature.ExposureHook");
            Consumer<Object> callback = evaluation -> {
                try {
                    HOOK_FEATURES.set(evaluation.getClass().getMethod("getFeatures").invoke(evaluation));
                } catch (ReflectiveOperationException e) {
                    throw new IllegalStateException("Cannot capture ExposureHook features", e);
                }
            };
            client.addHooks((Hook<?>) hookClass.getConstructor(Consumer.class).newInstance(callback));
        } catch (ReflectiveOperationException e) {
            throw new IllegalStateException("Split-feature tests require the public ExposureHook API", e);
        }
    }

    // dd-openfeature reads no initialization-timeout variable, so the app maps the one other SDKs read.
    // Unset keeps the short timeout that existing tests rely on.
    private static long initTimeoutMillis() {
        final String configured = System.getenv("DD_EXPERIMENTAL_FLAGGING_PROVIDER_INITIALIZATION_TIMEOUT_MS");
        return configured == null || configured.isBlank() ? 100 : Long.parseLong(configured.trim());
    }

    @Configuration
    public static class FeatureFlagEvaluatorConfig {

        @Lazy
        @Bean
        public Client client() {
            final OpenFeatureAPI api = OpenFeatureAPI.getInstance();
            final boolean featureFlaggingConfigured =
                    System.getenv("DD_FEATURE_FLAGS_ENABLED") != null
                            || System.getenv("DD_FEATURE_FLAGS_CONFIGURATION_SOURCE") != null
                            || System.getenv("DD_FEATURE_FLAGS_CONFIGURATION_SOURCE_AGENTLESS_BASE_URL") != null
                            || Boolean.parseBoolean(System.getenv("DD_EXPERIMENTAL_FLAGGING_PROVIDER_ENABLED"));
            final FeatureProvider provider;
            if (featureFlaggingConfigured) {
                final Provider.Options options = new Provider.Options().initTimeout(initTimeoutMillis(), TimeUnit.MILLISECONDS);
                applyFlagSelection(options, FLAG_SELECTION);
                provider = new Provider(options);
            } else {
                provider = new NoOpProvider() {
                    @Override
                    public ProviderState getState() {
                        return ProviderState.READY;
                    }
                };
            }
            try {
                api.setProviderAndWait(provider);
            } catch (OpenFeatureError e) {
                // Keep the client for the failed provider; /ffe/start reports its state.
                LOGGER.warn("FFE provider initialization failed", e);
            }
            Client client = api.getClient();
            if (CAPTURE_HOOK_FEATURES) {
                captureHookFeatures(client);
            }
            return client;
        }
    }

    @Autowired
    @Lazy
    private Client client;

    @PostMapping(value = "/start")
    public ResponseEntity<Boolean> start(@RequestBody(required = false) final Map<String, Object> body) {
        // The client bean is lazy: record the selection before its first use builds the provider.
        if (body != null && body.containsKey("flag_selection")) {
            FLAG_SELECTION = body.get("flag_selection");
        }
        final ProviderState state = client.getProviderState();
        if (state == ProviderState.READY) {
            return ResponseEntity.ok(true);
        } else {
            return ResponseEntity.internalServerError().body(false);
        }
    }

    @PostMapping(value = "/evaluate", consumes = APPLICATION_JSON_VALUE, produces = APPLICATION_JSON_VALUE)
    public ResponseEntity<Map<String, Object>> evaluate(@RequestBody final EvaluateRequest request) {
        HOOK_FEATURES.remove();
        if (request.getIntegerBits() != 32 && request.getIntegerBits() != 64) {
            return ResponseEntity.badRequest().body(Map.of("error", "integerBits must be 32 or 64"));
        }
        Object value;
        String reason;
        String variant = null;
        String errorCode = null;
        Map<String, Object> flagMetadata = null;
        final EvaluationContext context = context(request);
        final List<Map<String, Object>> exposureRows = new ArrayList<>();
        final FlagEvaluationOptions options = request.isExposureHooks()
                ? ExposureHookSupport.options(exposureRows, request.isFailAfterHook())
                : FlagEvaluationOptions.EMPTY;
        try {
            final FlagEvaluationDetails<?> details = switch (request.getVariationType()) {
                case "BOOLEAN" ->
                        client.getBooleanDetails(request.getFlag(), (Boolean) request.getDefaultValue(), context, options);
                case "STRING" -> client.getStringDetails(request.getFlag(), (String) request.getDefaultValue(), context, options);
                case "INTEGER" -> {
                    final Number integerEval = (Number) request.getDefaultValue();
                    if (request.getIntegerBits() == 64) {
                        yield client.getLongDetails(request.getFlag(), integerEval.longValue(), context, options);
                    }
                    yield client.getIntegerDetails(request.getFlag(), integerEval.intValue(), context, options);
                }
                case "NUMERIC" -> {
                    final Number doubleEval = (Number) request.getDefaultValue();
                    yield client.getDoubleDetails(request.getFlag(), doubleEval.doubleValue(), context, options);
                }
                case "JSON" -> client.getObjectDetails(request.getFlag(), Value.objectToValue(request.getDefaultValue()), context, options);
                default -> null;
            };
            value = details == null ? request.getDefaultValue() : details.getValue();
            if (value instanceof Value) {
                value = context.convertValue((Value) value);
            }
            reason = details == null ? "DEFAULT" : details.getReason();
            variant = details == null ? null : details.getVariant();
            if (details != null && details.getErrorCode() != null) {
                errorCode = details.getErrorCode().name();
            }
            if (details != null && details.getFlagMetadata() != null) {
                flagMetadata = details.getFlagMetadata().asUnmodifiableMap();
            }
        } catch (Throwable e) {
            LOGGER.error("Error on resolution", e);
            value = request.getDefaultValue();
            reason = "ERROR";
        }
        final Map<String, Object> result = new HashMap<>();
        result.put("reason", reason);
        result.put("errorCode", errorCode);
        result.put("value", value);
        result.put("variant", variant);
        result.put("flagMetadata", flagMetadata);
        result.put("providerStatus", client.getProviderState().name());
        if (request.isExposureHooks()) {
            result.put("exposureHooks", exposureRows);
        }
        if (CAPTURE_HOOK_FEATURES) {
            result.put("hookFeatures", HOOK_FEATURES.get());
        }
        HOOK_FEATURES.remove();
        return ResponseEntity.ok(result);
    }

    private static EvaluationContext context(final EvaluateRequest request) {
        final MutableContext context = new MutableContext();
        context.setTargetingKey(request.getTargetingKey());
        request.attributes.forEach((key, value) -> {
            if (value instanceof Boolean) {
                context.add(key, (Boolean) value);
            } else if (value instanceof Integer) {
                context.add(key, (Integer) value);
            } else if (value instanceof Double) {
                context.add(key, (Double) value);
            } else if (value instanceof String) {
                context.add(key, (String) value);
            } else if (value instanceof Map) {
                context.add(key, Value.objectToValue(value).asStructure());
            } else if (value instanceof List) {
                context.add(key, Value.objectToValue(value).asList());
            } else {
                context.add(key, (Structure) null);
            }
        });
        return context;
    }

    public static class EvaluateRequest {
        private String flag;
        @JsonAlias("variation_type")
        private String variationType;
        @JsonAlias("default_value")
        private Object defaultValue;
        @JsonAlias("targeting_key")
        private String targetingKey;
        private Map<String, Object> attributes;
        private int integerBits = 32;
        private boolean exposureHooks;
        private boolean failAfterHook;

        public int getIntegerBits() {
            return integerBits;
        }

        public void setIntegerBits(int integerBits) {
            this.integerBits = integerBits;
        }

        public boolean isExposureHooks() {
            return exposureHooks;
        }

        public void setExposureHooks(boolean exposureHooks) {
            this.exposureHooks = exposureHooks;
        }

        public boolean isFailAfterHook() {
            return failAfterHook;
        }

        public void setFailAfterHook(boolean failAfterHook) {
            this.failAfterHook = failAfterHook;
        }

        public Map<String, Object> getAttributes() {
            return attributes;
        }

        public void setAttributes(Map<String, Object> attributes) {
            this.attributes = attributes;
        }

        public Object getDefaultValue() {
            return defaultValue;
        }

        public void setDefaultValue(Object defaultValue) {
            this.defaultValue = defaultValue;
        }

        public String getFlag() {
            return flag;
        }

        public void setFlag(String flag) {
            this.flag = flag;
        }

        public String getTargetingKey() {
            return targetingKey;
        }

        public void setTargetingKey(String targetingKey) {
            this.targetingKey = targetingKey;
        }

        public String getVariationType() {
            return variationType;
        }

        public void setVariationType(String variationType) {
            this.variationType = variationType;
        }
    }
}
