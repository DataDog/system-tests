package com.datadoghq.system_tests.springboot;

import com.datadoghq.system_tests.springboot.aws.KinesisConnector;
import com.datadoghq.system_tests.springboot.aws.SnsConnector;
import com.datadoghq.system_tests.springboot.aws.SqsConnector;
import com.datadoghq.system_tests.springboot.Carrier;
import com.datadoghq.system_tests.springboot.data_streams.DSMContextCarrier;
import com.datadoghq.system_tests.springboot.grpc.WebLogInterface;
import com.datadoghq.system_tests.springboot.grpc.SynchronousWebLogGrpc;
import com.datadoghq.system_tests.springboot.kafka.KafkaConnector;
import com.datadoghq.system_tests.springboot.rabbitmq.RabbitmqConnector;
import com.datadoghq.system_tests.springboot.rabbitmq.RabbitmqConnectorForDirectExchange;
import com.datadoghq.system_tests.springboot.rabbitmq.RabbitmqConnectorForFanoutExchange;
import com.datadoghq.system_tests.springboot.rabbitmq.RabbitmqConnectorForTopicExchange;
import com.datadoghq.system_tests.iast.utils.Utils;
import com.fasterxml.jackson.core.type.TypeReference;
import com.fasterxml.jackson.databind.JsonNode;
import com.fasterxml.jackson.databind.ObjectMapper;
import com.fasterxml.jackson.databind.node.ObjectNode;
import com.fasterxml.jackson.dataformat.xml.annotation.JacksonXmlProperty;
import com.fasterxml.jackson.dataformat.xml.annotation.JacksonXmlRootElement;
import com.fasterxml.jackson.dataformat.xml.annotation.JacksonXmlText;
import com.google.protobuf.DescriptorProtos;
import com.mongodb.MongoClient;
import com.mongodb.client.MongoCollection;
import datadog.appsec.api.blocking.Blocking;
import datadog.appsec.api.login.EventTrackerV2;
import datadog.trace.api.EventTracker;
import datadog.trace.api.Trace;
import datadog.trace.api.experimental.*;
import datadog.trace.api.interceptor.MutableSpan;


import java.io.ByteArrayInputStream;
import java.io.ByteArrayOutputStream;
import java.math.BigInteger;
import java.nio.charset.StandardCharsets;
import org.springframework.boot.autoconfigure.r2dbc.R2dbcAutoConfiguration;
import org.springframework.web.server.ResponseStatusException;


import io.opentelemetry.api.baggage.Baggage;
import io.opentelemetry.api.baggage.BaggageBuilder;
import io.opentelemetry.api.GlobalOpenTelemetry;
import io.opentelemetry.api.common.Attributes;
import io.opentelemetry.api.common.AttributesBuilder;
import io.opentelemetry.api.trace.SpanContext;
import io.opentelemetry.api.trace.SpanBuilder;
import io.opentelemetry.api.trace.SpanKind;
import io.opentelemetry.api.trace.Tracer;
import io.opentelemetry.context.propagation.ContextPropagators;
import io.opentelemetry.context.propagation.TextMapGetter;
import io.opentelemetry.context.propagation.TextMapPropagator;
import io.opentelemetry.context.propagation.TextMapSetter;
import io.opentelemetry.context.Scope;
import io.opentelemetry.context.Context;
import io.opentracing.Span;
import io.opentracing.util.GlobalTracer;
import ognl.Ognl;
import ognl.OgnlException;
import org.bson.Document;
import org.springframework.beans.factory.annotation.Autowired;
import org.springframework.boot.SpringApplication;
import org.springframework.boot.autoconfigure.EnableAutoConfiguration;
import org.springframework.boot.context.event.ApplicationReadyEvent;
import org.springframework.context.ApplicationContext;
import org.springframework.context.annotation.Bean;
import org.springframework.context.annotation.ComponentScan;
import org.springframework.context.event.EventListener;
import org.springframework.http.HttpStatus;
import org.springframework.http.MediaType;
import org.springframework.http.ResponseEntity;
import org.springframework.util.MultiValueMap;
import org.springframework.web.bind.annotation.GetMapping;
import org.springframework.web.bind.annotation.PathVariable;
import org.springframework.web.bind.annotation.PostMapping;
import org.springframework.web.bind.annotation.RequestBody;
import org.springframework.web.bind.annotation.RequestHeader;
import org.springframework.web.bind.annotation.RequestMapping;
import org.springframework.web.bind.annotation.RequestMethod;
import org.springframework.web.bind.annotation.RequestParam;
import org.springframework.web.bind.annotation.RestController;
import org.springframework.boot.autoconfigure.condition.ConditionalOnProperty;

import okhttp3.OkHttpClient;
import okhttp3.Request;
import okhttp3.Response;
import okhttp3.Headers;

import javax.servlet.http.HttpServletRequest;
import javax.servlet.http.HttpServletResponse;
import javax.servlet.http.HttpSession;
import javax.servlet.http.Part;
import java.io.BufferedReader;
import java.io.IOException;
import java.io.InputStream;
import java.io.InputStreamReader;
import java.io.File;
import java.io.FileNotFoundException;
import java.io.FileWriter;
import java.time.Instant;
import java.util.Base64;
import java.util.Collections;
import java.util.Scanner;
import java.util.LinkedHashMap;

import org.springframework.web.servlet.view.RedirectView;

import java.net.HttpURLConnection;
import java.net.MalformedURLException;
import java.net.URL;
import test.TestConnection;
import java.sql.Connection;
import java.sql.DriverManager;
import java.sql.ResultSet;
import java.sql.SQLException;
import java.sql.Statement;
import java.util.Properties;
import java.util.Arrays;
import java.util.List;
import java.util.concurrent.Callable;
import java.util.concurrent.CompletableFuture;
import java.util.concurrent.ExecutorService;
import java.util.concurrent.Executors;
import java.util.concurrent.Future;
import java.util.concurrent.TimeUnit;
import java.util.stream.Collectors;
import java.util.HashMap;
import java.util.Map;
import java.util.Map.Entry;
import java.util.Set;

import datadog.trace.api.DDTags;
import io.opentracing.Span;
import io.opentracing.util.GlobalTracer;

import com.datadoghq.system_tests.iast.utils.CryptoExamples;
import proto_message.Message;

import static com.mongodb.client.model.Filters.eq;
import static datadog.appsec.api.user.User.setUser;
import static io.opentelemetry.api.trace.SpanKind.INTERNAL;
import static io.opentelemetry.api.trace.StatusCode.ERROR;
import static java.time.temporal.ChronoUnit.SECONDS;
import static java.util.Collections.emptyMap;

@RestController
@EnableAutoConfiguration(exclude = R2dbcAutoConfiguration.class)
@ComponentScan(basePackages = {"com.datadoghq.system_tests.springboot"})
public class App {

    private final CryptoExamples cryptoExamples = new CryptoExamples();

    @Autowired
    private ApplicationContext applicationContext;

    CassandraConnector cassandra;
    MongoClient mongoClient;
    int PRODUCE_CONSUME_THREAD_TIMEOUT = 5000;

    @RequestMapping("/")
    ResponseEntity<String> home() {
        // open liberty set this header to en-US by default, it breaks the APPSEC-BLOCKING scenario
        // if a java engineer knows how to remove this?
        // waiting for that, just set a random value
        return ResponseEntity.ok()
            .contentType(MediaType.TEXT_PLAIN)
            .header("Content-Language", "not-set")
            .contentLength(13)
            .body("Hello world!\n");
    }

    @RequestMapping("/healthcheck")
    Map<String, Object> healtchcheck() {

        String version;
        ClassLoader cl = ClassLoader.getSystemClassLoader();

        try (final BufferedReader reader =
            new BufferedReader(
                new InputStreamReader(
                    cl.getResourceAsStream("dd-java-agent.version"), StandardCharsets.ISO_8859_1))) {
            String line = reader.readLine();
            if (line == null) {
                throw new ResponseStatusException(HttpStatus.INTERNAL_SERVER_ERROR, "Can't get version");
            }
            version = line;
        } catch (Exception e) {
            throw new ResponseStatusException(HttpStatus.INTERNAL_SERVER_ERROR, "Can't get version");
        }

        Map<String, String> library = new HashMap<>();
        library.put("name", "java");
        library.put("version", version);

        Map<String, Object> response = new HashMap<>();
        response.put("status", "ok");
        response.put("library", library);

        return response;
    }

    @GetMapping(value = "/headers", produces = "text/plain")
    String headers(HttpServletResponse response) {
        response.setHeader("content-language", "en-US");
        return "012345678901234567890123456789012345678901";
    }

    @GetMapping("/customResponseHeaders")
    String customResponseHeaders(HttpServletResponse response) {
        response.setHeader("Content-Language", "en-US");
        response.setHeader("X-Test-Header-1", "value1");
        response.setHeader("X-Test-Header-2", "value2");
        response.setHeader("X-Test-Header-3", "value3");
        response.setHeader("X-Test-Header-4", "value4");
        response.setHeader("X-Test-Header-5", "value5");
        return "Response with custom headers";
    }

    @GetMapping("/authorization_related_headers")
    String authResponseHeaders(HttpServletResponse response) {
        response.setHeader("Authorization", "value1");
        response.setHeader("Proxy-Authorization", "value2");
        response.setHeader("WWW-Authenticate", "value3");
        response.setHeader("Proxy-Authenticate", "value4");
        response.setHeader("Authentication-Info", "value5");
        response.setHeader("Proxy-Authentication-Info", "value6");
        response.setHeader("Cookie", "value7");
        response.setHeader("Set-Cookie", "value8");
        response.setHeader("content-type", "text/plain");
        return "Response with authorization-related headers";
    }


    @GetMapping("/exceedResponseHeaders")
    String exceedResponseHeaders(HttpServletResponse response) {
        for (int i = 1; i <= 50; i++) {
            response.setHeader("X-Test-Header-" + i, "value" + i);
        }
        response.setHeader("content-language", "en-US");
        return "Response with more than 50 headers";
    }

    @RequestMapping(value = "/tag_value/{tag_value}/{status_code}", method = {RequestMethod.GET, RequestMethod.OPTIONS}, headers = "accept=*")
    ResponseEntity<?> tagValue(@PathVariable final String tag_value, @PathVariable final int status_code, @RequestParam(value = "X-option", required = false) String xOption) {
        return handleTagValue(tag_value, status_code, xOption, null);
    }

    @PostMapping(value = "/tag_value/{tag_value}/{status_code}", consumes = MediaType.APPLICATION_FORM_URLENCODED_VALUE)
    ResponseEntity<?> tagValueWithUrlencodedBody(@PathVariable final String tag_value, @PathVariable final int status_code, @RequestParam(value = "X-option", required = false) String xOption, @RequestParam MultiValueMap<String, String> form) {
        ObjectNode body = null;
        if (form != null) {
            body = new ObjectMapper().valueToTree(form);
        }
        return handleTagValue(tag_value, status_code, xOption, body);
    }

    @PostMapping(value = "/tag_value/{tag_value}/{status_code}", consumes = MediaType.APPLICATION_JSON_VALUE)
    ResponseEntity<?> tagValueWithJsonBody(@PathVariable final String tag_value, @PathVariable final int status_code, @RequestParam(value = "X-option", required = false) String xOption, @RequestBody Map<String, Object> json) {
        ObjectNode body = null;
        if (json != null) {
            body = new ObjectMapper().valueToTree(json);
        }
        return handleTagValue(tag_value, status_code, xOption, body);
    }

    private ResponseEntity<?> handleTagValue(final String value, final int status, final String xOption, final JsonNode body) {
        setRootSpanTag("appsec.events.system_tests_appsec_event.value", value);
        ResponseEntity.BodyBuilder response = ResponseEntity.status(status);
        if (xOption != null) {
            response = response.header("X-option", xOption);
        }
        if (value.startsWith("payload_in_response_body")) {
            JsonNode responseBody = new ObjectMapper().createObjectNode().set("payload", body);
            return response.contentType(MediaType.APPLICATION_JSON).body(responseBody);
        } else {
            return response.contentType(MediaType.TEXT_PLAIN).body("Value tagged");
        }
    }

    @GetMapping("/api_security/sampling/{i}")
    ResponseEntity<String> apiSecuritySamplingWithStatus(@PathVariable final int i) {
        return ResponseEntity.status(i).body("Hello!\n");
    }

    @GetMapping("/api_security_sampling/{i}")
    ResponseEntity<String> apiSecuritySampling(@PathVariable final int i) {
        return ResponseEntity.status(200).body("OK!\n");
    }

    @RequestMapping("/waf/**")
    String waf() {
        return "Hello World!";
    }

    @RequestMapping("/waf/{param}")
    String wafWithParams(@PathVariable("param") String param) {
        return "Hello World!";
    }

    @PostMapping(value = "/waf",
            consumes = MediaType.APPLICATION_FORM_URLENCODED_VALUE)
    String postWafUrlencoded(@RequestParam MultiValueMap<String, String> body) {
        return body.toString();
    }

    @PostMapping(value = "/waf",
            consumes = MediaType.APPLICATION_JSON_VALUE)
    String postWafJson(@RequestBody Object body) {
        return body.toString();
    }

    @PostMapping(value = "/waf", consumes = MediaType.APPLICATION_XML_VALUE)
    String postWafXml(@RequestBody XmlObject object) {
        return object.toString();
    }

    @PostMapping(value = "/waf", consumes = MediaType.MULTIPART_FORM_DATA_VALUE)
    ResponseEntity<String> postWafMultipart(HttpServletRequest request) throws Exception {
        StringBuilder sb = new StringBuilder();
        for (Part part : request.getParts()) {
            sb.append(new String(part.getInputStream().readAllBytes()));
        }
        return ResponseEntity.ok(sb.toString());
    }

    @GetMapping(value = "/session/new")
    ResponseEntity<String> newSession(final HttpServletRequest request) {
        final HttpSession session = request.getSession(true);
        return ResponseEntity.ok(session.getId());
    }

    @GetMapping(value = "/session/user")
    ResponseEntity<String> userSession(@RequestParam("sdk_user") final String sdkUser, final HttpServletRequest request) {
        EventTracker tracker = datadog.trace.api.GlobalTracer.getEventTracker();
        tracker.trackLoginSuccessEvent(sdkUser, emptyMap());
        return ResponseEntity.ok(request.getRequestedSessionId());
    }

    @RequestMapping("/status")
    ResponseEntity<String> status(@RequestParam Integer code) {
        return new ResponseEntity<>(HttpStatus.valueOf(code));
    }

    @GetMapping("/spawn_child")
    ResponseEntity<String> spawnChild(
            @RequestParam(required = false) Integer sleep,
            @RequestParam(required = false) String crash,
            @RequestParam(required = false) String fork) {
        if (sleep == null || sleep < 0) {
            return ResponseEntity.badRequest().body("sleep required");
        }
        if (crash == null || (!crash.equalsIgnoreCase("true") && !crash.equalsIgnoreCase("false"))) {
            return ResponseEntity.badRequest().body("crash required (boolean)");
        }
        if (fork == null || (!fork.equalsIgnoreCase("true") && !fork.equalsIgnoreCase("false"))) {
            return ResponseEntity.badRequest().body("fork required (boolean)");
        }
        if (fork.equalsIgnoreCase("true")) {
            return ResponseEntity.badRequest().body("fork not supported");
        }
        try {
            ProcessBuilder pb = new ProcessBuilder(
                    "java", "-Xmx128m",
                    "-javaagent:/app/dd-java-agent.jar",
                    "-jar", "/app/app.jar");
            pb.environment().put("DD_SYSTEM_TEST_CHILD_SLEEP", String.valueOf(sleep));
            pb.environment().put("DD_SYSTEM_TEST_CHILD_CRASH", crash.toLowerCase());
            pb.inheritIO();
            Process p = pb.start();
            // Do not block on the child's full lifetime: a JVM child (agent init + sleep)
            // can exceed the test client timeout. Return promptly; the child emits its own
            // telemetry independently and the test validates it asynchronously.
            return ResponseEntity.ok("Spawned child process " + p.pid());
        } catch (Exception e) {
            return ResponseEntity.status(HttpStatus.INTERNAL_SERVER_ERROR).body("Failed: " + e.getMessage());
        }
    }

    @RequestMapping("/stats-unique")
    ResponseEntity<String> statsUnique(@RequestParam(defaultValue = "200") Integer code) {
        return new ResponseEntity<>(HttpStatus.valueOf(code));
    }

    private static final Map<String, String> METADATA = createMetadata();
    private static final Map<String, String> createMetadata() {
        HashMap<String, String> h = new HashMap<>();
        h.put("metadata0", "value0");
        h.put("metadata1", "value1");
        return h;
    }

    @GetMapping("/users")
    String users(@RequestParam String user) {
        final Span span = GlobalTracer.get().activeSpan();
        if ((span instanceof MutableSpan)) {
            MutableSpan localRootSpan = ((MutableSpan) span).getLocalRootSpan();
            localRootSpan.setTag("usr.id", user);
        }
        Blocking
                .forUser(user)
                .blockIfMatch();
        return "Hello " + user;
    }

    @GetMapping("/security/thread_context_sharing")
    ResponseEntity<Map<String, String>> threadContextSharing(@RequestParam String path) throws IOException {
        final Span span = GlobalTracer.get().activeSpan();
        if (span == null) {
            return ResponseEntity.status(500).build();
        }

        try (FileWriter writer = new FileWriter(path)) {
            writer.write("system-tests thread context sharing");
        }

        // The OpenTracing SpanContext only exposes the low-order 64 bits of the trace id;
        // datadog.trace.api.GlobalTracer surfaces the full 128-bit trace id, as hex, while its
        // span id is already decimal.
        final String traceIdHex = datadog.trace.api.GlobalTracer.get().getTraceId();
        final String spanId = datadog.trace.api.GlobalTracer.get().getSpanId();

        final Map<String, String> body = new HashMap<>();
        body.put("trace_id", new BigInteger(traceIdHex, 16).toString());
        body.put("span_id", spanId);
        return ResponseEntity.ok(body);
    }

    @GetMapping("/identify")
    public String identify() {
        final Map<String, String> metadata = new HashMap<>();
        metadata.put("email", "usr.email");
        metadata.put("name", "usr.name");
        metadata.put("session_id", "usr.session_id");
        metadata.put("role", "usr.role");
        metadata.put("scope", "usr.scope");
        setUser("usr.id", metadata);
        return "OK";
    }

    @GetMapping("/user_login_success_event")
    public String userLoginSuccess(
            @RequestParam(value = "event_user_id", defaultValue = "system_tests_user") String userId) {
        datadog.trace.api.GlobalTracer.getEventTracker()
                .trackLoginSuccessEvent(userId, METADATA);

        return "ok";
    }

    @GetMapping("/user_login_failure_event")
    public String userLoginFailure(
            @RequestParam(value = "event_user_id", defaultValue = "system_tests_user") String userId,
            @RequestParam(value = "event_user_exists", defaultValue = "true") boolean eventUserExists) {
        datadog.trace.api.GlobalTracer.getEventTracker()
                .trackLoginFailureEvent(userId, eventUserExists, METADATA);

        return "ok";
    }

    @GetMapping("/custom_event")
    public String customEvent(
            @RequestParam(value = "event_name", defaultValue = "system_tests_event") String eventName) {
        datadog.trace.api.GlobalTracer.getEventTracker()
                .trackCustomEvent(eventName, METADATA);

        return "ok";
    }

    @SuppressWarnings("unchecked")
    @PostMapping("/user_login_success_event_v2")
    public String userLoginSuccessV2(@RequestBody final Map<String, Object> body) {
        final String login = body.getOrDefault("login", "system_tests_login").toString();
        final String userId = body.getOrDefault("user_id", "system_tests_user_id").toString();
        final Map<String, String> metadata = (Map<String, String>) body.getOrDefault("metadata", emptyMap());
        EventTrackerV2.trackUserLoginSuccess(login, userId, metadata);
        return "ok";
    }

    @SuppressWarnings("unchecked")
    @PostMapping("/user_login_failure_event_v2")
    public String userLoginFailureV2(@RequestBody final Map<String, Object> body) {
        final String login = body.getOrDefault("login", "system_tests_login").toString();
        final boolean exists = Boolean.parseBoolean(body.getOrDefault("exists", "true").toString());
        final Map<String, String> metadata = (Map<String, String>) body.getOrDefault("metadata", emptyMap());
        EventTrackerV2.trackUserLoginFailure(login, exists, metadata);
        return "ok";
    }

    @JacksonXmlRootElement
    public static class XmlObject {
        public XmlObject() {}
        public XmlObject(String value) { this.value = value; }

        @JacksonXmlText
        public String value;

        @JacksonXmlProperty
        public String attack;

        @Override
        public String toString() {
            final StringBuilder sb = new StringBuilder("AElement{");
            sb.append("value='").append(value).append('\'');
            sb.append(", attack='").append(attack).append('\'');
            sb.append('}');
            return sb.toString();
        }
    }

    @RequestMapping("/sample_rate_route/{i}")
    String sample_route(@PathVariable("i") String i) {
        return "OK";
    }

    @RequestMapping("/params/{str}")
    String params_route(@PathVariable("str") String str) {
        return "OK";
    }

    @RequestMapping("/trace/sql")
    String traceSQL() {
        // NOTE: see README.md for setting up the docker image to quickly test this

        String url = "jdbc:postgresql://postgres_db/sportsdb?user=postgres&password=postgres";
        try (Connection pgConn = DriverManager.getConnection(url)) {

            Statement st = pgConn.createStatement();
            ResultSet rs = st.executeQuery("SELECT * FROM display_names LIMIT 10");
            while (rs.next())
            {
                System.out.print("Column 2 returned ");
                System.out.println(rs.getString(2));
            }
            rs.close();
            st.close();
        } catch (SQLException e) {
            e.printStackTrace(System.err);
            return "pgsql exception :(";
        }

        return "hi SQL";
    }

    @RequestMapping("/trace/http")
    String traceHTTP() {
        try {
            URL server = new URL("http://example.com");
            HttpURLConnection connection = (HttpURLConnection)server.openConnection();
            connection.connect();
            System.out.println("Response code:" + connection.getResponseCode());
        } catch (Exception e) {
            e.printStackTrace(System.err);
            return "ssrf exception :(";
        }
        return "hi HTTP";
    }

    @RequestMapping("/trace/cassandra")
    String traceCassandra() {
        cassandra.getSession().execute("SELECT * FROM \"table\" WHERE id = 1").all();

        return "hi Cassandra";
    }

    @RequestMapping("/trace/mongo")
    String traceMongo() {
        MongoCollection<Document> collection = mongoClient.getDatabase("mydb").getCollection("test");
        Document doc = collection.find(eq("id", 3)).first();
        if (doc != null) {
            return "hi Mongo, " + doc.get("subject").toString();
        }
        return "hi Mongo";
    }

    @RequestMapping("/kafka/produce")
    ResponseEntity<String> kafkaProduce(
        @RequestParam(required = true) String topic,
        @RequestParam(required = false) String headers
    ) {
        KafkaConnector kafka = new KafkaConnector(topic);
        try {
            Map<String, String> customHeaders = null;
            if (headers != null && !headers.isEmpty()) {
                customHeaders = new ObjectMapper().readValue(headers, new TypeReference<Map<String, String>>() {});
            }
            kafka.produceMessageWithoutNewThread("DistributedTracing from Java", customHeaders);
        } catch (Exception e) {
            System.out.println("[kafka] Failed to start producing message...");
            e.printStackTrace();
            return new ResponseEntity<>("failed to start producing messages", HttpStatus.BAD_REQUEST);
        }
        return new ResponseEntity<>("produce ok", HttpStatus.OK);
    }

    @RequestMapping("/kafka/consume")
    ResponseEntity<?> kafkaConsume(
        @RequestParam(required = true) String topic,
        @RequestParam(required = false) Integer timeout,
        @RequestParam(required = false, name = "downstream_url") String downstreamUrl
    ) {
        KafkaConnector kafka = new KafkaConnector(topic);
        if (timeout == null) {
            timeout = Integer.MAX_VALUE;
        } else {
            // convert from seconds to ms
            timeout *= 1000;
        }
        try {
            Map<String, Object> result = kafka.consumeMessageWithDetails(timeout, downstreamUrl);
            if (result != null) {
                return ResponseEntity.ok(result);
            }
            return new ResponseEntity<>("consume timed out", HttpStatus.BAD_REQUEST);
        } catch (Exception e) {
            System.out.println("[kafka] Failed to start consuming message...");
            e.printStackTrace();
            return new ResponseEntity<>("failed to start consuming messages", HttpStatus.BAD_REQUEST);
        }
    }

    @RequestMapping("/sqs/produce")
    ResponseEntity<String> sqsProduce(
        @RequestParam(required = true) String queue,
        @RequestParam(required = true) String message
    ) {
        String systemTestsAwsUrl = System.getenv("SYSTEM_TESTS_AWS_URL");

        SqsConnector sqs = new SqsConnector(queue, systemTestsAwsUrl);
        try {
            sqs.produceMessageWithoutNewThread(message);
        } catch (Exception e) {
            System.out.println("[SQS] Failed to start producing message...");
            e.printStackTrace();
            return new ResponseEntity<>("failed to start producing messages", HttpStatus.BAD_REQUEST);
        }
        return new ResponseEntity<>("produce ok", HttpStatus.OK);
    }

    @RequestMapping("/sqs/consume")
    ResponseEntity<String> sqsConsume(
        @RequestParam(required = true) String queue,
        @RequestParam(required = false) Integer timeout,
        @RequestParam(required = true) String message
    ) {
        String systemTestsAwsUrl = System.getenv("SYSTEM_TESTS_AWS_URL");

        SqsConnector sqs = new SqsConnector(queue, systemTestsAwsUrl);
        if (timeout == null) timeout = 60;
        boolean consumed = false;
        try {
            consumed = sqs.consumeMessageWithoutNewThread("SQS", message);
            return consumed ? new ResponseEntity<>("consume ok", HttpStatus.OK) : new ResponseEntity<>("consume timed out", HttpStatus.BAD_REQUEST);
        } catch (Exception e) {
            System.out.println("[SQS] Failed to start consuming message...");
            e.printStackTrace();
            return new ResponseEntity<>("failed to start consuming messages", HttpStatus.BAD_REQUEST);
        }
    }

    @RequestMapping("/sns/produce")
    ResponseEntity<String> snsProduce(
        @RequestParam(required = true) String queue,
        @RequestParam(required = true) String topic,
        @RequestParam(required = true) String message
    ) {
        String systemTestsAwsUrl = System.getenv("SYSTEM_TESTS_AWS_URL");

        SnsConnector sns = new SnsConnector(topic);
        SqsConnector sqs = new SqsConnector(queue, systemTestsAwsUrl);
        try {
            sns.produceMessageWithoutNewThread(message, sqs);
        } catch (Exception e) {
            System.out.println("[SNS->SQS] Failed to start producing message...");
            e.printStackTrace();
            return new ResponseEntity<>("[SNS->SQS] failed to start producing messages", HttpStatus.BAD_REQUEST);
        }
        return new ResponseEntity<>("produce ok", HttpStatus.OK);
    }

    @RequestMapping("/sns/consume")
    ResponseEntity<String> snsConsume(
        @RequestParam(required = true) String queue,
        @RequestParam(required = false) Integer timeout,
        @RequestParam(required = true) String message
    ) {
        String systemTestsAwsUrl = System.getenv("SYSTEM_TESTS_AWS_URL");

        SqsConnector sqs = new SqsConnector(queue, systemTestsAwsUrl);
        if (timeout == null) timeout = 60;
        boolean consumed = false;
        try {
            consumed = sqs.consumeMessageWithoutNewThread("SNS->SQS", message);
            return consumed ? new ResponseEntity<>("consume ok", HttpStatus.OK) : new ResponseEntity<>("consume timed out", HttpStatus.BAD_REQUEST);
        } catch (Exception e) {
            System.out.println("[SNS->SQS] Failed to start consuming message...");
            e.printStackTrace();
            return new ResponseEntity<>("[SNS->SQS] failed to start consuming messages", HttpStatus.BAD_REQUEST);
        }
    }

    @RequestMapping("/kinesis/produce")
    ResponseEntity<String> kinesisProduce(
        @RequestParam(required = true) String stream,
        @RequestParam(required = true) String message
    ) {
        KinesisConnector kinesis = new KinesisConnector(stream);
        try {
            kinesis.produceMessageWithoutNewThread(message);
        } catch (Exception e) {
            System.out.println("[Kinesis] Failed to start producing message...");
            e.printStackTrace();
            return new ResponseEntity<>("[Kinesis] failed to start producing messages", HttpStatus.BAD_REQUEST);
        }
        return new ResponseEntity<>("produce ok", HttpStatus.OK);
    }

    @RequestMapping("/kinesis/consume")
    ResponseEntity<String> kinesisConsume(
        @RequestParam(required = true) String stream,
        @RequestParam(required = false) Integer timeout,
        @RequestParam(required = true) String message
    ) {
        KinesisConnector kinesis = new KinesisConnector(stream);
        if (timeout == null) timeout = 60;
        boolean consumed = false;
        try {
            consumed = kinesis.consumeMessageWithoutNewThread(timeout, message);
            return consumed ? new ResponseEntity<>("consume ok", HttpStatus.OK) : new ResponseEntity<>("consume timed out", HttpStatus.BAD_REQUEST);
        } catch (Exception e) {
            System.out.println("[Kinesis] Failed to start consuming message...");
            e.printStackTrace();
            return new ResponseEntity<>("[Kinesis] failed to start consuming messages", HttpStatus.BAD_REQUEST);
        }
    }

    @RequestMapping("/rabbitmq/produce")
    ResponseEntity<String> rabbitmqProduce(
        @RequestParam(required = true) String queue,
        @RequestParam(required = true) String exchange,
        @RequestParam(required = false) String headers
    ) {
        RabbitmqConnector rabbitmq = new RabbitmqConnector();
        try {
            Map<String, String> customHeaders = null;
            if (headers != null && !headers.isEmpty()) {
                customHeaders = new ObjectMapper().readValue(headers, new TypeReference<Map<String, String>>() {});
            }
            rabbitmq.produceMessageWithQueue("RabbitMQ Context Propagation Test from Java", queue, exchange, customHeaders);
        } catch (Exception e) {
            System.out.println("[RabbitMQ] Failed to start producing message...");
            e.printStackTrace();
            return new ResponseEntity<>("failed to start producing messages", HttpStatus.BAD_REQUEST);
        }
        return new ResponseEntity<>("produce ok", HttpStatus.OK);
    }

    @RequestMapping("/rabbitmq/consume")
    ResponseEntity<?> rabbitmqConsume(
        @RequestParam(required = true) String queue,
        @RequestParam(required = true) String exchange,
        @RequestParam(required = false) Integer timeout,
        @RequestParam(required = false, name = "downstream_url") String downstreamUrl
    ) {
        RabbitmqConnector rabbitmq = new RabbitmqConnector();
        if (timeout == null) timeout = 60;
        try {
            Map<String, Object> result = rabbitmq.consumeMessageWithDetails(queue, exchange, timeout, downstreamUrl);
            return ResponseEntity.ok(result);
        } catch (Exception e) {
            System.out.println("[RabbitMQ] Failed to start consuming message...");
            e.printStackTrace();
            return new ResponseEntity<>("failed to start consuming messages", HttpStatus.BAD_REQUEST);
        }
    }

    @RequestMapping("/dsm")
    String publishToKafka(
        @RequestParam(required = true, name = "integration") String integration,
        @RequestParam(required = false, name = "topic") String topic,
        @RequestParam(required = false, name = "queue") String queue,
        @RequestParam(required = false, name = "stream") String stream,
        @RequestParam(required = false, name = "routing_key") String routing_key,
        @RequestParam(required = false, name = "exchange") String exchange,
        @RequestParam(required = false, name = "group") String group,
        @RequestParam(required = false, name = "message") String message
    ) {
        if ("kafka".equals(integration)) {
            KafkaConnector kafka = new KafkaConnector(queue);
            try {
                Thread produceThread = kafka.startProducingMessage("hello world!");
                produceThread.join(this.PRODUCE_CONSUME_THREAD_TIMEOUT);
            } catch (Exception e) {
                System.out.println("[kafka] Failed to start producing message...");
                e.printStackTrace();
                return "failed to start producing message";
            }
            try {
                Thread consumeThread = kafka.startConsumingMessages("");
                consumeThread.join(this.PRODUCE_CONSUME_THREAD_TIMEOUT);
            } catch (Exception e) {
                System.out.println("[kafka] Failed to start consuming message...");
                e.printStackTrace();
                return "failed to start consuming message";
            }
        } else if ("rabbitmq".equals(integration)) {
            RabbitmqConnectorForDirectExchange rabbitmq = new RabbitmqConnectorForDirectExchange(queue, exchange, routing_key);
            try {
                Thread produceThread = rabbitmq.startProducingMessages();
                produceThread.join(this.PRODUCE_CONSUME_THREAD_TIMEOUT);
            } catch (Exception e) {
                System.out.println("[rabbitmq] Failed to start producing message...");
                e.printStackTrace();
                return "failed to start producing message";
            }
            try {
                Thread consumeThread = rabbitmq.startConsumingMessages();
                consumeThread.join(this.PRODUCE_CONSUME_THREAD_TIMEOUT);
            } catch (Exception e) {
                System.out.println("[rabbitmq] Failed to start consuming message...");
                e.printStackTrace();
                return "failed to start consuming message";
            }
        } else if ("rabbitmq_topic_exchange".equals(integration)) {
            RabbitmqConnectorForTopicExchange rabbitmq = new RabbitmqConnectorForTopicExchange();
            try {
                Thread produceThread = rabbitmq.startProducingMessages();
                produceThread.join(this.PRODUCE_CONSUME_THREAD_TIMEOUT);
            } catch (Exception e) {
                System.out.println("[rabbitmq_topic] Failed to start producing message...");
                e.printStackTrace();
                return "failed to start producing message";
            }
            try {
                Thread consumeThread = rabbitmq.startConsumingMessages();
                consumeThread.join(this.PRODUCE_CONSUME_THREAD_TIMEOUT);
            } catch (Exception e) {
                System.out.println("[rabbitmq_topic] Failed to start consuming message...");
                e.printStackTrace();
                return "failed to start consuming message";
            }
        } else if ("rabbitmq_fanout_exchange".equals(integration)) {
            RabbitmqConnectorForFanoutExchange rabbitmq = new RabbitmqConnectorForFanoutExchange();
            try {
                Thread produceThread = rabbitmq.startProducingMessages();
                produceThread.join(this.PRODUCE_CONSUME_THREAD_TIMEOUT);
            } catch (Exception e) {
                System.out.println("[rabbitmq_fanout] Failed to start producing message...");
                e.printStackTrace();
                return "failed to start producing message";
            }
            try {
                Thread consumeThread = rabbitmq.startConsumingMessages();
                consumeThread.join(this.PRODUCE_CONSUME_THREAD_TIMEOUT);
            } catch (Exception e) {
                System.out.println("[rabbitmq_fanout] Failed to start consuming message...");
                e.printStackTrace();
                return "failed to start consuming message";
            }
        } else if ("sqs".equals(integration)) {
            String systemTestsAwsUrl = System.getenv("SYSTEM_TESTS_AWS_URL");

            SqsConnector sqs = new SqsConnector(queue, systemTestsAwsUrl);
            try {
                Thread produceThread = sqs.startProducingMessage(message);
                produceThread.join(this.PRODUCE_CONSUME_THREAD_TIMEOUT);
            } catch (Exception e) {
                System.out.println("[SQS] Failed to start producing message...");
                e.printStackTrace();
                return "[SQS] failed to start producing message";
            }
            try {
                Thread consumeThread = sqs.startConsumingMessages("SQS", message);
                consumeThread.join(this.PRODUCE_CONSUME_THREAD_TIMEOUT);
            } catch (Exception e) {
                System.out.println("[SQS] Failed to start consuming message...");
                e.printStackTrace();
                return "[SQS] failed to start consuming message";
            }
        } else if ("sns".equals(integration)) {
            String systemTestsAwsUrl = System.getenv("SYSTEM_TESTS_AWS_URL");

            SnsConnector sns = new SnsConnector(topic);
            SqsConnector sqs = new SqsConnector(queue, systemTestsAwsUrl);
            try {
                Thread produceThread = sns.startProducingMessage(message, sqs);
                produceThread.join(this.PRODUCE_CONSUME_THREAD_TIMEOUT);
            } catch (Exception e) {
                System.out.println("[SNS->SQS] Failed to start producing message...");
                e.printStackTrace();
                return "[SNS->SQS] failed to start producing message";
            }
            try {
                Thread consumeThread = sqs.startConsumingMessages("SNS->SQS", message);
                consumeThread.join(this.PRODUCE_CONSUME_THREAD_TIMEOUT);
            } catch (Exception e) {
                System.out.println("[SNS->SQS] Failed to start consuming message...");
                e.printStackTrace();
                return "[SNS->SQS] failed to start consuming message";
            }
        } else if ("kinesis".equals(integration)) {
            KinesisConnector kinesis = new KinesisConnector(stream);
            try {
                kinesis.produceMessageWithoutNewThread(message);
            } catch (Exception e) {
                System.out.println("[Kinesis] Failed to start producing message...");
                e.printStackTrace();
                return "[Kinesis] failed to start producing message";
            }
            try {
                kinesis.consumeMessageWithoutNewThread(60, message);
            } catch (Exception e) {
                System.out.println("[Kinesis] Failed to start consuming message...");
                e.printStackTrace();
                return "[Kinesis] failed to start consuming message";
            }
        } else {
            return "unknown integration: " + integration;
        }
        return "ok";
    }

    @RequestMapping("/inferred-proxy/span-creation")
    ResponseEntity<String> inferredProxySpanCheck(
        @RequestParam(required = false, name = "status_code") String statusCodeParam,
        final HttpServletRequest request
    ) {
        // Default status code
        int statusCode = 200;

        if (statusCodeParam != null && !statusCodeParam.isEmpty()) {
            try {
                statusCode = Integer.parseInt(statusCodeParam);
            } catch (NumberFormatException e) {
                statusCode = 400; // Bad request if parsing fails
            }
        }

        // Log request headers
        System.out.println("Received an API Gateway request:");
        java.util.Enumeration<String> headerNames = request.getHeaderNames();
        while (headerNames.hasMoreElements()) {
            String header = headerNames.nextElement();
            System.out.println(header + ": " + request.getHeader(header));
        }

        return ResponseEntity.status(statusCode).body("ok");
    }

    @RequestMapping("/dsm/inject")
    String dsmInject(
        @RequestParam(required = true, name = "integration") String integration,
        @RequestParam(required = true, name = "topic") String topic
    ) throws com.fasterxml.jackson.core.JsonProcessingException {
        Span span = GlobalTracer.get().buildSpan("kafka.produce").ignoreActiveSpan().start();
        GlobalTracer.get().activateSpan(span);

        Map<String, Object> headers = new HashMap<String, Object>();
        Carrier headersAdapter = new Carrier(headers);

        DataStreamsCheckpointer.get().setProduceCheckpoint(integration, topic, headersAdapter);

        // Convert headers map to JSON string
        ObjectMapper mapper = new ObjectMapper();
        String jsonString = mapper.writeValueAsString(headers);

        span.finish();

        return jsonString;
    }

    @RequestMapping("/dsm/extract")
    String dsmExtract(
        @RequestParam(required = true, name = "integration") String integration,
        @RequestParam(required = true, name = "topic") String topic,
        @RequestParam(required = true, name = "ctx") String ctx
    ) throws com.fasterxml.jackson.core.JsonProcessingException {
        Span span = GlobalTracer.get().buildSpan("kafka.consume").ignoreActiveSpan().start();
        GlobalTracer.get().activateSpan(span);

        ObjectMapper mapper = new ObjectMapper();
        Map<String, Object> headers = mapper.readValue(ctx, new TypeReference<Map<String, Object>>(){});
        Carrier headersAdapter = new Carrier(headers);

        DataStreamsCheckpointer.get().setConsumeCheckpoint(integration, topic, headersAdapter);

        span.finish();

        return "ok";
    }

    @RequestMapping("/dsm/manual/produce")
    String dsmManualCheckpointProduce(
        @RequestParam(required = true, name = "type") String type,
        @RequestParam(required = true, name = "target") String target,
        HttpServletResponse response
    ) {
        DSMContextCarrier headers = new DSMContextCarrier();

        DataStreamsCheckpointer dsmCheckpointer = DataStreamsCheckpointer.get();

        dsmCheckpointer.setProduceCheckpoint(type, target, headers);

        System.out.println("[DSM Manual Produce] After completion: " + headers.getData());

        // Add headers that include DSM pathway context to response headers
        for (Map.Entry<String, Object> entry : headers.entries()) {
            response.addHeader(entry.getKey(), entry.getValue().toString());
        }
        return "ok";
    }

    @RequestMapping("/dsm/manual/produce_with_thread")
    String dsmManualCheckpointProduceWithThread(
        @RequestParam(required = true, name = "type") String type,
        @RequestParam(required = true, name = "target") String target,
        HttpServletResponse response
    ) throws java.lang.InterruptedException, java.util.concurrent.ExecutionException {
        class DsmProduce implements Callable<Map<String, Object>> {
            @Override
            public Map<String, Object> call() {
                DSMContextCarrier headers = new DSMContextCarrier();
                DataStreamsCheckpointer dsmCheckpointer = DataStreamsCheckpointer.get();

                System.out.println("[DSM Manual Produce with Thread] Before setProduceCheckpoint: " + headers.getData());

                dsmCheckpointer.setProduceCheckpoint(type, target, headers);

                System.out.println("[DSM Manual Produce with Thread] After setProduceCheckpoint: " + headers.getData());

                return headers.getData();
            }
        }

        ExecutorService executor = Executors.newFixedThreadPool(1);
        Future<Map<String, Object>> dsmProduceFuture = executor.submit(new DsmProduce());
        Map<String, Object> injectedHeaders = dsmProduceFuture.get();

        System.out.println("[DSM Manual Produce with Thread] After thread completion: " + injectedHeaders);

        // Add headers that include DSM pathway context to response headers
        for (Map.Entry<String, Object> entry : injectedHeaders.entrySet()) {
            response.addHeader(entry.getKey(), entry.getValue().toString());
        }

        return "ok";
    }

    @RequestMapping("/dsm/manual/consume")
    String dsmManualCheckpointConsume(
        @RequestParam(required = true, name = "type") String type,
        @RequestParam(required = true, name = "source") String source,
        @RequestHeader(name = "_datadog", required = true) String datadogHeader
    ) throws com.fasterxml.jackson.core.JsonProcessingException {
        System.out.println("[DSM Manual Consume] consumed headers: " + datadogHeader);

        ObjectMapper mapper = new ObjectMapper();
        Map<String, Object> headersMap = mapper.readValue(datadogHeader, new TypeReference<Map<String, Object>>(){});
        DSMContextCarrier headersAdapter = new DSMContextCarrier(headersMap);

        DataStreamsCheckpointer.get().setConsumeCheckpoint(type, source, headersAdapter);

        return "ok";
    }

    @RequestMapping("/dsm/manual/consume_with_thread")
    String dsmManualCheckpointConsumeWithThread(
        @RequestParam(required = true, name = "type") String type,
        @RequestParam(required = true, name = "source") String source,
        @RequestHeader(name = "_datadog", required = true) String datadogHeader
    ) throws java.lang.InterruptedException, java.util.concurrent.ExecutionException {
        final String finalHeaders = datadogHeader;

        class DsmConsume implements Callable<String> {
            @Override
            public String call() throws com.fasterxml.jackson.core.JsonProcessingException {
                System.out.println("[DSM Manual Consume within Thread] consumed headers: " + finalHeaders);

                ObjectMapper mapper = new ObjectMapper();
                Map<String, Object> headersMap = mapper.readValue(finalHeaders, new TypeReference<Map<String, Object>>(){});
                DSMContextCarrier headersAdapter = new DSMContextCarrier(headersMap);

                DataStreamsCheckpointer dsmCheckpointer = DataStreamsCheckpointer.get();
                dsmCheckpointer.setConsumeCheckpoint(type, source, headersAdapter);

                return "ok";
            }
        }

        ExecutorService executor = Executors.newFixedThreadPool(1);
        Future<String> dsmConsumeFuture = executor.submit(new DsmConsume());
        String status = dsmConsumeFuture.get();

        return status;
    }

    @RequestMapping("/trace/ognl")
    String traceOGNL() {
        List<String> list = Arrays.asList("Have you ever thought about jumping off an airplane?",
                "Flying like a bird made of cloth who just left a perfectly working airplane");
        try {
            Object expr = Ognl.parseExpression("[1]");
            String value = (String) Ognl.getValue(expr, list);
            return "hi OGNL, " + value;
        } catch (OgnlException e) {
            e.printStackTrace();
        }

        return "hi OGNL";
    }

    @RequestMapping("/trace/manual_keep_drop")
    ResponseEntity<?> traceManualKeepDrop(@RequestParam String decision) throws Exception {
        if (!"keep".equals(decision) && !"drop".equals(decision)) {
            return ResponseEntity.badRequest().body("decision must be keep or drop");
        }

        final Span span = GlobalTracer.get().activeSpan();
        if (span != null) {
            span.setTag("keep".equals(decision) ? DDTags.MANUAL_KEEP : DDTags.MANUAL_DROP, true);
        }

        // Call downstream so that tests can assert on the sampling decision that gets propagated
        return ResponseEntity.ok(make_distant_call("http://localhost:7777/", "GET"));
    }

    @RequestMapping("/make_distant_call")
    DistantCallResponse make_distant_call(
            @RequestParam String url,
            @RequestParam(defaultValue = "GET") String method) throws Exception {
        HashMap<String, String> request_headers = new HashMap<>();

        OkHttpClient client = new OkHttpClient.Builder()
        .addNetworkInterceptor(chain -> { // Save request headers
            Request request = chain.request();
            Response response = chain.proceed(request);
            Headers finalHeaders = request.headers();
            for (String name : finalHeaders.names()) {
                request_headers.put(name, finalHeaders.get(name));
            }

            return response;
        })
        .build();

        okhttp3.RequestBody requestBody = ("GET".equals(method) || "HEAD".equals(method))
                ? null
                : okhttp3.RequestBody.create(null, new byte[0]);
        Request request = new Request.Builder()
                .url(url)
                .method(method, requestBody)
                .build();

        Response response = client.newCall(request).execute();

        // Save response headers and status code
        int status_code = response.code();
        HashMap<String, String> response_headers = new HashMap<String, String>();
        Headers headers = response.headers();
        for (String name : headers.names()) {
            response_headers.put(name, headers.get(name));
        }

        DistantCallResponse result = new DistantCallResponse();
        result.url = url;
        result.status_code = status_code;
        result.request_headers = request_headers;
        result.response_headers = response_headers;

        return result;
    }

    @RequestMapping("/createextraservice")
    public String createextraservice(@RequestParam String serviceName) {
        final Span span = GlobalTracer.get().activeSpan();
        if (span != null) {
            span.setTag("service", serviceName);
        }
        return "OK";
    }

    public static final class DistantCallResponse {
        public String url;
        public int status_code;
        public HashMap<String, String> request_headers;
        public HashMap<String, String> response_headers;
    }

    @RequestMapping("/experimental/redirect")
    RedirectView traceRedirect(@RequestParam(required = false, name="url") String redirect) {
        if (redirect == null) {
            return new RedirectView("https://datadoghq.com");
        }
        return new RedirectView("https://" + redirect);
    }

    @RequestMapping("/e2e_otel_span")
    String e2eOtelSpan(@RequestHeader(name = "User-Agent") String userAgent,
                       @RequestParam(name="parentName") String parentName,
                       @RequestParam(name="childName") String childName,
                       @RequestParam(required = false, name="shouldIndex") int shouldIndex) {
        // Get an OpenTelemetry tracer
        Tracer tracer = GlobalOpenTelemetry.getTracer("system-tests");
        // Aggregate common attributes
        AttributesBuilder commonAttributesBuilder = Attributes.builder()
                .put("http.useragent", userAgent);
        if (shouldIndex == 1) {
            commonAttributesBuilder.put("_dd.filter.kept", 1);
            commonAttributesBuilder.put("_dd.filter.id", "system_tests_e2e");
        }
        Attributes commonAttributes = commonAttributesBuilder.build();
        // Create parent span according test requirements
        SpanBuilder parentSpanBuilder = tracer.spanBuilder(parentName)
                .setNoParent()
                .setAllAttributes(commonAttributes)
                .setAttribute("attributes", "values");
        io.opentelemetry.api.trace.Span parentSpan = parentSpanBuilder.startSpan();
        parentSpan.setStatus(ERROR, "testing_end_span_options");

        try (Scope scope = parentSpan.makeCurrent()) {
            // Create child span according test requirements
            Instant now = Instant.now();
            Instant oneSecLater = now.plus(1, SECONDS);

            io.opentelemetry.api.trace.Span childSpan = tracer.spanBuilder(childName)
                    .setStartTimestamp(now)
                    .setAllAttributes(commonAttributes)
                    .setSpanKind(INTERNAL)
                    .startSpan();

            childSpan.end(oneSecLater);
        }
        parentSpan.end();

        return "OK";
    }

    @RequestMapping("/e2e_single_span")
    String e2eSingleSpan(@RequestHeader(required = true, name = "User-Agent") String userAgent,
                         @RequestParam(required = true, name="parentName") String parentName,
                         @RequestParam(required = true, name="childName") String childName,
                         @RequestParam(required = false, name="shouldIndex") int shouldIndex) {
        // We want the parentSpan to be a true root-span (parentId==0).
        Span parentSpan = GlobalTracer.get().buildSpan(parentName).ignoreActiveSpan().withTag("http.useragent", userAgent).start();
        Span childSpan = GlobalTracer.get().buildSpan(childName).withTag("http.useragent", userAgent).asChildOf(parentSpan).start();

        if (shouldIndex == 1) {
            // Simulate a retention filter (see https://github.com/DataDog/system-tests/pull/898).
            parentSpan.setTag("_dd.filter.kept", 1);
            parentSpan.setTag("_dd.filter.id", "system_tests_e2e");
            childSpan.setTag("_dd.filter.kept", 1);
            childSpan.setTag("_dd.filter.id", "system_tests_e2e");
        }

        long nowMicros = System.currentTimeMillis() * 1000;
        long tenSecMicros = 10_000_000;
        childSpan.finish(nowMicros + tenSecMicros);
        parentSpan.finish(nowMicros + 2*tenSecMicros);

        return "OK";
    }

    @PostMapping(value = "/shell_execution", consumes = MediaType.APPLICATION_JSON_VALUE)
    ResponseEntity<String> shellExecution(@RequestBody final JsonNode request) throws IOException, InterruptedException {
        // args can be a string or array. Just do some custom mapping here to avoid object mapping mambo.
        if (request.get("options") != null && request.get("options").get("shell") != null && request.get("options").get("shell").asBoolean()) {
            throw new RuntimeException("Actual shell execution is not supported");
        }
        final String commandArg = request.get("command").asText();
        final String[] args;
        if (request.get("args").isTextual()) {
            args = request.get("args").asText().split("\\s+");
        } else if (request.get("args").isArray()) {
            final JsonNode argsNode = request.get("args");
            args = new String[argsNode.size()];
            for (int i = 0; i < argsNode.size(); i++) {
                args[i] = argsNode.get(i).asText();
            }
        } else {
            throw new RuntimeException("Invalid args type");
        }

        final String[] command = new String[args.length + 1];
        command[0] = commandArg;
        System.arraycopy(args, 0, command, 1, args.length);
        final Process p = new ProcessBuilder(command).start();
        p.waitFor(10, TimeUnit.SECONDS);
        final int exitCode = p.exitValue();
        return new ResponseEntity<>("OK: " + exitCode, HttpStatus.OK);
    }

    @EventListener(ApplicationReadyEvent.class)
    @Trace
    public void init() {
        new AppReadyHandler(this).start();
    }

    @RequestMapping("/load_dependency")
    public String loadDep() throws ClassNotFoundException {
        Class<?> klass = this.getClass().getClassLoader().loadClass("org.apache.http.client.HttpClient");
        return "Loaded Dependency\n".concat(klass.toString());
    }

    @RequestMapping("/read_file")
    public ResponseEntity<String> readFile(@RequestParam String file) {
        String content;
        try {
            content = new Scanner(new File(file)).useDelimiter("\\Z").next();
        }
        catch (FileNotFoundException ex) {
            return new ResponseEntity<>(HttpStatus.BAD_REQUEST);
        }

        return new ResponseEntity<>(content, HttpStatus.OK);
    }

    @RequestMapping("/db")
    String db_sql_integrations(@RequestParam(required = true, name="service") String service,
                         @RequestParam(required = true, name="operation") String operation)
  {
        System.out.println("DB service [" + service + "], operation: [" + operation + "]");
        com.datadoghq.system_tests.springboot.integrations.db.DBFactory dbFactory = new com.datadoghq.system_tests.springboot.integrations.db.DBFactory();

        com.datadoghq.system_tests.springboot.integrations.db.ICRUDOperation crudOperation = dbFactory.getDBOperator(service);

        switch (operation) {
           case "init":
                crudOperation.createSampleData();
                break;
            case "select":
                crudOperation.select();
                break;
            case "select_error":
                crudOperation.selectError();
                break;
            case "insert":
                crudOperation.insert();
                break;
            case "delete":
                crudOperation.delete();
                break;
            case "update":
                crudOperation.update();
                break;
            case "procedure":
                crudOperation.callProcedure();
                break;
            default:
                throw new UnsupportedOperationException("Operation " + operation + " not allowed");
        }

        return "OK";
    }

    @RequestMapping("/dbm")
    String dbm(@RequestParam String integration) throws Exception {
        String sql = "mssql".equals(integration) ? "SELECT @@version" : "SELECT version()";
        try (Connection con = getTracedJdbcConnection(integration)) {
            con.createStatement().execute(sql);
        }
        return "OK";
    }

    private Connection getTracedJdbcConnection(String integration) throws Exception {
        switch (integration) {
            case "postgresql":
                Class.forName("org.postgresql.Driver");
                return DriverManager.getConnection(
                        "jdbc:postgresql://postgres:5433/system_tests_dbname",
                        "system_tests_user", "system_tests");
            case "mysql":
                Class.forName("com.mysql.jdbc.Driver");
                return DriverManager.getConnection(
                        "jdbc:mysql://mysqldb:3306/mysql_dbname",
                        "mysqldb", "mysqldb");
            case "mssql":
                Class.forName("com.microsoft.sqlserver.jdbc.SQLServerDriver");
                return DriverManager.getConnection(
                        "jdbc:sqlserver://mssql:1433;DatabaseName=master;trustServerCertificate=true;encrypt=true",
                        "SA", "yourStrong(!)Password");
            default:
                throw new UnsupportedOperationException("Unknown integration: " + integration);
        }
    }

    @RequestMapping("/stub_dbm")
    String stub_dbm(@RequestParam String integration,
                    @RequestParam(defaultValue = "execute") String operation) throws Exception {
        try (TestConnection testCon = new TestConnection(getRawJdbcConnection(integration))) {
            testCon.createStatement().execute("SELECT version()");
            Map<String, String> result = new HashMap<>();
            result.put("status", "ok");
            result.put("dbm_comment", testCon.getLastSql());
            return new ObjectMapper().writeValueAsString(result);
        }
    }

    private Connection getRawJdbcConnection(String integration) throws Exception {
        switch (integration) {
            case "postgresql": {
                Properties p = new Properties();
                p.setProperty("user", "system_tests_user");
                p.setProperty("password", "system_tests");
                return new org.postgresql.Driver()
                        .connect("jdbc:postgresql://postgres:5433/system_tests_dbname", p);
            }
            case "mysql": {
                Properties p = new Properties();
                p.setProperty("user", "mysqldb");
                p.setProperty("password", "mysqldb");
                return new com.mysql.jdbc.Driver()
                        .connect("jdbc:mysql://mysqldb:3306/mysql_dbname", p);
            }
            case "mssql": {
                Properties p = new Properties();
                p.setProperty("user", "SA");
                p.setProperty("password", "yourStrong(!)Password");
                return DriverManager.getConnection(
                        "jdbc:sqlserver://mssql:1433;DatabaseName=master", p);
            }
            default:
                throw new UnsupportedOperationException("Unknown integration: " + integration);
        }
    }

    @RequestMapping("/otel_drop_in")
    public String otelDropInSpan() {
        // exercise OpenTelemetry's R2DBC support on Java
        db_sql_integrations("reactive_postgresql", "init");
        db_sql_integrations("reactive_postgresql", "select");
        return "OK";
    }

    @RequestMapping("/otel_drop_in_default_propagator_extract")
    public String otelDropInDefaultPropagatorExtract(@RequestHeader Map<String, String> headers) throws com.fasterxml.jackson.core.JsonProcessingException {
        ContextPropagators propagators = GlobalOpenTelemetry.getPropagators();
        TextMapPropagator textMapPropagator = propagators.getTextMapPropagator();

        Context extractedContext = textMapPropagator.extract(Context.current(), headers, new TextMapGetter<Map<String, String>>() {
            @Override
            public Iterable<String> keys(Map<String, String> map) {
            return map.keySet();
            }

            @Override
            public String get(Map<String, String> map, String key) {
                return map.get(key);
            }
        });

        io.opentelemetry.api.trace.SpanContext spanContext = io.opentelemetry.api.trace.Span.fromContext(extractedContext).getSpanContext();
        Long ddTraceId = Long.parseLong(spanContext.getTraceId().substring(16), 16);
        Long ddSpanId = Long.parseLong(spanContext.getSpanId(), 16);

        Map<String, Object> map = new HashMap<>();
        map.put("trace_id", ddTraceId);
        map.put("span_id", ddSpanId);
        map.put("tracestate", spanContext.getTraceState().asMap().toString());
        map.put("baggage", Baggage.fromContext(extractedContext).asMap().toString());

        // Convert headers map to JSON string
        ObjectMapper mapper = new ObjectMapper();
        String jsonString = mapper.writeValueAsString(map);

        return jsonString;
    }

    @RequestMapping("/otel_drop_in_extract_and_make_distant_call")
    DistantCallResponse otelDropInExtractAndMakeDistantCall(
            @RequestHeader Map<String, String> headers,
            @RequestParam String url) throws Exception {

        ContextPropagators propagators = GlobalOpenTelemetry.getPropagators();
        TextMapPropagator textMapPropagator = propagators.getTextMapPropagator();

        Context extractedContext = textMapPropagator.extract(Context.current(), headers, new TextMapGetter<Map<String, String>>() {
            @Override
            public Iterable<String> keys(Map<String, String> map) { return map.keySet(); }

            @Override
            public String get(Map<String, String> map, String key) { return map.get(key); }
        });

        Tracer tracer = GlobalOpenTelemetry.getTracer("system-tests");
        io.opentelemetry.api.trace.Span span = tracer.spanBuilder("otel_extract_distant_call")
                .setParent(extractedContext)
                .setSpanKind(SpanKind.SERVER)
                .startSpan();

        HashMap<String, String> request_headers = new HashMap<>();
        DistantCallResponse result = new DistantCallResponse();
        try (Scope scope = span.makeCurrent()) {
            OkHttpClient client = new OkHttpClient.Builder()
                .addNetworkInterceptor(chain -> {
                    Request req = chain.request();
                    Response res = chain.proceed(req);
                    for (String name : req.headers().names()) {
                        request_headers.put(name, req.headers().get(name));
                    }
                    return res;
                })
                .build();

            Request request = new Request.Builder().url(url).get().build();
            Response response = client.newCall(request).execute();

            int status_code = response.code();
            HashMap<String, String> response_headers = new HashMap<>();
            for (String name : response.headers().names()) {
                response_headers.put(name, response.headers().get(name));
            }

            result.url = url;
            result.status_code = status_code;
            result.request_headers = request_headers;
            result.response_headers = response_headers;
        } finally {
            span.end();
        }
        return result;
    }

    @RequestMapping("/otel_drop_in_default_propagator_inject")
    public String otelDropInDefaultPropagatorInject() throws com.fasterxml.jackson.core.JsonProcessingException {
        ContextPropagators propagators = GlobalOpenTelemetry.getPropagators();
        TextMapPropagator textMapPropagator = propagators.getTextMapPropagator();

        Map<String, String> map = new HashMap<>();
        textMapPropagator.inject(Context.current(), map, new TextMapSetter<Map<String, String>>() {
            @Override
            public void set(Map<String, String> map, String key, String value) {
                map.put(key, value);
            }
        });

        // Convert headers map to JSON string
        ObjectMapper mapper = new ObjectMapper();
        String jsonString = mapper.writeValueAsString(map);

        return jsonString;
    }

    @RequestMapping("/otel_drop_in_baggage_api_otel")
    DistantCallResponse otelDropInBaggageApiOTel(@RequestParam String url, @RequestParam String baggage_remove, @RequestParam String baggage_set) throws Exception {
        // Insert baggage operations here
        BaggageBuilder baggageBuilder = Baggage.current().toBuilder();

        // for each
        if (baggage_remove != null) {
            for (String key : baggage_remove.split(",")) {
                baggageBuilder = baggageBuilder.remove(key.trim());
            }
        }

        if (baggage_set != null) {
            for (String key : baggage_set.split(",")) {
                String[] keyValue = key.split("=");
                baggageBuilder =baggageBuilder.put(keyValue[0].trim(), keyValue[1].trim());
            }
        }

        Baggage newBaggage = baggageBuilder.build();
        try (Scope scope = newBaggage.makeCurrent()) {
            HashMap<String, String> request_headers = new HashMap<>();

            OkHttpClient client = new OkHttpClient.Builder()
            .addNetworkInterceptor(chain -> { // Save request headers
                Request request = chain.request();
                Response response = chain.proceed(request);
                Headers finalHeaders = request.headers();
                for (String name : finalHeaders.names()) {
                    request_headers.put(name, finalHeaders.get(name));
                }

                return response;
            })
            .build();

            Request request = new Request.Builder()
                    .url(url)
                    .get()
                    .build();

            Response response = client.newCall(request).execute();

            // Save response headers and status code
            int status_code = response.code();
            HashMap<String, String> response_headers = new HashMap<String, String>();
            Headers headers = response.headers();
            for (String name : headers.names()) {
                response_headers.put(name, headers.get(name));
            }

            DistantCallResponse result = new DistantCallResponse();
            result.url = url;
            result.status_code = status_code;
            result.request_headers = request_headers;
            result.response_headers = response_headers;

            return result;
        }
    }

    @GetMapping(value = "/requestdownstream")
    public String requestdownstream(HttpServletResponse response) throws IOException {
        String url = "http://localhost:7777/returnheaders";
        return Utils.sendGetRequest(url);
    }

    @GetMapping(value = "/vulnerablerequestdownstream")
    public String vulnerableRequestdownstream(HttpServletResponse response) throws IOException {
        cryptoExamples.insecureMd5Hashing("password");
        String url = "http://localhost:7777/returnheaders";
        return Utils.sendGetRequest(url);
    }

    @GetMapping(value = "/returnheaders", produces = MediaType.APPLICATION_JSON_VALUE)
    public ResponseEntity<Map<String, String>> returnheaders(@RequestHeader Map<String, String> headers) {
        return ResponseEntity.ok(headers);
    }

    @GetMapping(value = "/grpc/call", produces = MediaType.APPLICATION_JSON_VALUE)
    public ResponseEntity<String> grpcCall(
        @RequestParam(value = "target", required = false) String target,
        @RequestParam(value = "downstream_url", required = false) String downstreamUrl
    ) throws IOException {
        SynchronousWebLogGrpc grpcClient = applicationContext.getBeanProvider(SynchronousWebLogGrpc.class).getIfAvailable();
        if (grpcClient == null) {
            return ResponseEntity.status(HttpStatus.NOT_IMPLEMENTED).body("{\"error\":\"gRPC client bean not available\"}");
        }
        Map<String, Object> payload = new LinkedHashMap<>();
        payload.put("action", "context_propagation");
        if (downstreamUrl != null && !downstreamUrl.isEmpty()) {
            payload.put("downstream_url", downstreamUrl);
        }
        ObjectMapper mapper = new ObjectMapper();
        String response = grpcClient.unary(target, mapper.writeValueAsString(payload));
        return ResponseEntity.ok().contentType(MediaType.APPLICATION_JSON).body(response);
    }

    @GetMapping(value = "/set_cookie")
    public ResponseEntity<String> setCookie(@RequestParam String name, @RequestParam String value) {
        return ResponseEntity.ok().header("Set-Cookie", name + "=" + value).body("Cookie set");
    }

    @GetMapping("/protobuf/serialize")
    public ResponseEntity<String> protobufSerialize() {
        // the content of the message does not really matter since it's the schema that is observed.
        Message.AddressBook msg = Message.AddressBook.newBuilder()
                .setCentral(Message.PhoneNumber.newBuilder()
                        .setNumber("0123")
                        .setType(Message.PhoneType.WORK))
                .build();
        ByteArrayOutputStream stream = new ByteArrayOutputStream();
        try {
            msg.writeTo(stream);
        } catch (IOException e) {
            return ResponseEntity.internalServerError().body(e.toString());
        }

        return ResponseEntity.ok(Base64.getEncoder().encodeToString(stream.toByteArray()));
    }

    @GetMapping("/protobuf/deserialize")
    public ResponseEntity<String> protobufDeserialize(@RequestParam("msg") final String b64Message) {
        try {
            byte[] rawBytes = Base64.getDecoder().decode(b64Message);
            Message.AddressBook.parseFrom(rawBytes);
        } catch (Exception e) {
            return ResponseEntity.badRequest().body(e.toString());
        }
        return ResponseEntity.ok("ok");
    }

    @GetMapping("/resource_renaming/{*path}")
    public String resourceRenaming(@PathVariable(required = false) String path) {
        return "ok";
    }

    @Bean
    @ConditionalOnProperty(
        value="spring.native",
        havingValue = "false",
        matchIfMissing = true)
    SynchronousWebLogGrpc synchronousGreeter(WebLogInterface localInterface) {
        return new SynchronousWebLogGrpc(localInterface.getPort());
   }

    @Bean
    @ConditionalOnProperty(
        value="spring.native",
        havingValue = "false",
        matchIfMissing = true)
    WebLogInterface localInterface() throws IOException {
        return new WebLogInterface();
    }

    private void setRootSpanTag(final String key, final String value) {
        final Span span = GlobalTracer.get().activeSpan();
        if (span instanceof MutableSpan) {
            final MutableSpan rootSpan = ((MutableSpan) span).getLocalRootSpan();
            if (rootSpan != null) {
                rootSpan.setTag(key, value);
            }
        }
    }

    public static void main(String[] args) {
        SpringApplication.run(App.class, args);
    }

}
