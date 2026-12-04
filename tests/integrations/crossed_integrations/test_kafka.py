import json

from utils import context_propagation as cp, interfaces, scenarios, weblog, features, logger, HttpResponse
from utils.buddies import java_buddy, _Weblog as Weblog
from utils.dd_types import DataDogLibrarySpan


class _BaseKafka:
    """Test kafka compatibility with inputted datadog tracer"""

    buddy: Weblog
    WEBLOG_TO_BUDDY_TOPIC: str
    BUDDY_TO_WEBLOG_TOPIC: str
    buddy_interface: interfaces.LibraryInterfaceValidator

    @classmethod
    def get_span(
        cls, interface: interfaces.LibraryInterfaceValidator, span_kind: str, topic: str
    ) -> DataDogLibrarySpan | None:
        logger.debug(f"Trying to find traces with span kind: {span_kind} and topic: {topic} in {interface}")

        for data, trace in interface.get_traces():
            for span in trace:
                if not span.get("meta"):
                    continue

                if span_kind != span["meta"].get("span.kind"):
                    continue

                if topic != cls.get_topic(span):
                    continue

                logger.debug(f"span found in {data['log_filename']}:\n{json.dumps(span.raw_span, indent=2)}")
                return span

        logger.debug("No span found")
        return None

    @staticmethod
    def get_topic(span: DataDogLibrarySpan) -> str | None:
        """Extracts the topic from a span by trying various fields"""
        topic = span["meta"].get("kafka.topic")  # this is in python
        if topic is None:
            if "Topic" in span["resource"]:
                # in go and java, the topic is the last "word" of the resource name
                topic = span["resource"].split(" ")[-1]

        if topic is None:
            logger.error(f"could not extract topic from this span:\n{span}")
        return topic

    def setup_produce(self):
        """Send request A to weblog : this request will produce a kafka message
        send request B to library buddy, this request will consume kafka message
        """
        self.production_response = weblog.get(
            "/kafka/produce", params={"topic": self.WEBLOG_TO_BUDDY_TOPIC}, timeout=60
        )

        self.consume_response = self.buddy.get(
            "/kafka/consume", params={"topic": self.WEBLOG_TO_BUDDY_TOPIC, "timeout": 60}, timeout=61
        )

    def test_produce(self):
        """Check that a message produced to kafka is correctly ingested by a Datadog python tracer"""

        assert self.production_response.status_code == 200
        assert self.consume_response.status_code == 200

        # The weblog is the producer, the buddy is the consumer
        self.validate_kafka_spans(
            producer_interface=interfaces.library,
            consumer_interface=self.buddy_interface,
            topic=self.WEBLOG_TO_BUDDY_TOPIC,
        )

    def test_produce_trace_equality(self):
        """This test relies on the setup for produce, it currently cannot be run on its own"""
        producer_span = self.get_span(interfaces.library, span_kind="producer", topic=self.WEBLOG_TO_BUDDY_TOPIC)
        consumer_span = self.get_span(self.buddy_interface, span_kind="consumer", topic=self.WEBLOG_TO_BUDDY_TOPIC)

        # Both producer and consumer spans should be part of the same trace
        # Different tracers can handle the exact propagation differently, so for now, this test avoids
        # asserting on direct parent/child relationships
        assert producer_span is not None
        assert consumer_span is not None
        assert producer_span.trace_id_equals(consumer_span["trace_id"])

    def setup_consume(self):
        """Send request A to library buddy : this request will produce a kafka message
        send request B to weblog, this request will consume kafka message

        request A: GET /library_buddy/produce_kafka_message
        request B: GET /weblog/consume_kafka_message
        """
        self.production_response = self.buddy.get(
            "/kafka/produce", params={"topic": self.BUDDY_TO_WEBLOG_TOPIC}, timeout=60
        )

        self.consume_response = weblog.get(
            "/kafka/consume", params={"topic": self.BUDDY_TO_WEBLOG_TOPIC, "timeout": 60}, timeout=61
        )

    def test_consume(self):
        """Check that a message by an app instrumented by a Datadog python tracer is correctly ingested"""

        assert self.production_response.status_code == 200
        assert self.consume_response.status_code == 200

        # The buddy is the producer, the weblog is the consumer
        self.validate_kafka_spans(
            producer_interface=self.buddy_interface,
            consumer_interface=interfaces.library,
            topic=self.BUDDY_TO_WEBLOG_TOPIC,
        )

    def test_consume_trace_equality(self):
        """This test relies on the setup for consume, it currently cannot be run on its own"""
        producer_span = self.get_span(self.buddy_interface, span_kind="producer", topic=self.BUDDY_TO_WEBLOG_TOPIC)
        consumer_span = self.get_span(interfaces.library, span_kind="consumer", topic=self.BUDDY_TO_WEBLOG_TOPIC)

        # Both producer and consumer spans should be part of the same trace
        # Different tracers can handle the exact propagation differently, so for now, this test avoids
        # asserting on direct parent/child relationships
        assert producer_span is not None
        assert consumer_span is not None
        assert producer_span.trace_id_equals(consumer_span["trace_id"])

    def validate_kafka_spans(
        self,
        producer_interface: interfaces.LibraryInterfaceValidator,
        consumer_interface: interfaces.LibraryInterfaceValidator,
        topic: str,
    ):
        """Validates production/consumption of kafka message.
        It works the same for both test_produce and test_consume
        """

        # Check that the producer did not created any consumer span
        assert self.get_span(producer_interface, span_kind="consumer", topic=topic) is None

        # Check that the consumer did not created any producer span
        assert self.get_span(consumer_interface, span_kind="producer", topic=topic) is None

        producer_span = self.get_span(producer_interface, span_kind="producer", topic=topic)
        consumer_span = self.get_span(consumer_interface, span_kind="consumer", topic=topic)
        # check that both consumer and producer spans exists
        assert producer_span is not None
        assert consumer_span is not None

        consumed = consumer_span["meta"].get("kafka.received_message")
        if consumed is not None:  # available only for python spans
            assert consumed == "True"

        # Assert that the consumer span is not the root
        assert "parent_id" in consumer_span, "parent_id is missing in consumer span"

        # returns both span for any custom check
        return producer_span, consumer_span


@scenarios.crossed_tracing_libraries
@features.kafkaspan_creationcontext_propagation_with_dd_trace
class Test_Kafka(_BaseKafka):
    buddy_interface = interfaces.java_buddy
    buddy = java_buddy
    WEBLOG_TO_BUDDY_TOPIC = "Test_Kafka_weblog_to_buddy"
    BUDDY_TO_WEBLOG_TOPIC = "Test_Kafka_buddy_to_weblog"

    def test_produce_trace_equality(self):
        super().test_produce_trace_equality()

    def test_consume_trace_equality(self):
        super().test_consume_trace_equality()


@scenarios.crossed_tracing_libraries
@features.kafkaspan_creationcontext_propagation_with_dd_trace
class Test_Kafka_Context_Propagation:
    """Verify full context propagation across HTTP -> Kafka (produce) and Kafka -> HTTP (consume)."""

    PRODUCE_TOPIC = "Test_Kafka_Context_Propagation_produce"
    CONSUME_TOPIC = "Test_Kafka_Context_Propagation_consume"

    _produce_cache: tuple[str, HttpResponse, HttpResponse] | None = None
    _consume_cache: tuple[str, HttpResponse, HttpResponse] | None = None

    def _ensure_produce_setup(self):
        if Test_Kafka_Context_Propagation._produce_cache is None:
            seed = "kafka-produce"
            case = cp.make_propagation_case(seed)
            prod_resp = weblog.get(
                "/kafka/produce",
                params={"topic": self.PRODUCE_TOPIC},
                headers=case.w3c_headers(),
                timeout=60,
            )
            cons_resp = weblog.get(
                "/kafka/consume",
                params={"topic": self.PRODUCE_TOPIC, "timeout": 60},
                timeout=61,
            )
            Test_Kafka_Context_Propagation._produce_cache = (seed, prod_resp, cons_resp)
        self.seed, self.production_response, self.consume_response = Test_Kafka_Context_Propagation._produce_cache

    def _ensure_consume_setup(self):
        if Test_Kafka_Context_Propagation._consume_cache is None:
            seed = "kafka-consume"
            case = cp.make_propagation_case(seed)
            wire_headers = case.w3c_headers()
            prod_resp = weblog.get(
                "/kafka/produce",
                params={"topic": self.CONSUME_TOPIC, "headers": json.dumps(wire_headers)},
                headers=wire_headers,
                timeout=60,
            )
            cons_resp = weblog.get(
                "/kafka/consume",
                params={
                    "topic": self.CONSUME_TOPIC,
                    "timeout": 60,
                    "downstream_url": "http://localhost:7777/returnheaders",
                },
                timeout=61,
            )
            Test_Kafka_Context_Propagation._consume_cache = (seed, prod_resp, cons_resp)
        self.seed, self.production_response, self.consume_response = Test_Kafka_Context_Propagation._consume_cache

    def _consumed_payload(self) -> dict:
        assert self.production_response.status_code == 200, self.production_response.text
        assert self.consume_response.status_code == 200, self.consume_response.text
        return json.loads(self.consume_response.text)

    def _wire_headers(self) -> dict[str, list[str]]:
        return cp.normalize_headers(self._consumed_payload().get("headers"))

    def _downstream_headers(self) -> dict[str, list[str]]:
        payload = self._consumed_payload()
        downstream = payload.get("downstream_headers")
        assert downstream is not None, f"Consumer did not return downstream_headers: {payload}"
        return cp.normalize_headers(downstream)

    def setup_produce_traceparent(self):
        self._ensure_produce_setup()

    def test_produce_traceparent(self):
        cp.assert_traceparent(self._wire_headers(), cp.make_propagation_case(self.seed))

    def setup_produce_tracestate(self):
        self._ensure_produce_setup()

    def test_produce_tracestate(self):
        cp.assert_tracestate_vendor(self._wire_headers(), cp.make_propagation_case(self.seed))

    def setup_produce_baggage(self):
        self._ensure_produce_setup()

    def test_produce_baggage(self):
        cp.assert_baggage(self._wire_headers(), cp.make_propagation_case(self.seed))

    def setup_produce_ot_baggage(self):
        self._ensure_produce_setup()

    def test_produce_ot_baggage(self):
        cp.assert_ot_baggage(self._wire_headers(), cp.make_propagation_case(self.seed))

    def setup_produce_datadog_headers(self):
        self._ensure_produce_setup()

    def test_produce_datadog_headers(self):
        cp.assert_datadog_headers(self._wire_headers(), cp.make_propagation_case(self.seed))

    def setup_produce_canary_not_leaked(self):
        self._ensure_produce_setup()

    def test_produce_canary_not_leaked(self):
        case = cp.make_propagation_case(self.seed)
        wire_headers = self._wire_headers()
        cp.assert_traceparent(wire_headers, case)
        cp.assert_canary_not_leaked(wire_headers, case)

    def setup_consume_traceparent(self):
        self._ensure_consume_setup()

    def test_consume_traceparent(self):
        case = cp.make_propagation_case(self.seed)
        cp.assert_traceparent(self._wire_headers(), case, require_new_span_id=False)
        cp.assert_traceparent(self._downstream_headers(), case)

    def setup_consume_tracestate(self):
        self._ensure_consume_setup()

    def test_consume_tracestate(self):
        case = cp.make_propagation_case(self.seed)
        cp.assert_tracestate_vendor(self._wire_headers(), case)
        cp.assert_tracestate_vendor(self._downstream_headers(), case)

    def setup_consume_baggage(self):
        self._ensure_consume_setup()

    def test_consume_baggage(self):
        case = cp.make_propagation_case(self.seed)
        cp.assert_baggage(self._wire_headers(), case)
        cp.assert_baggage(self._downstream_headers(), case)

    def setup_consume_ot_baggage(self):
        self._ensure_consume_setup()

    def test_consume_ot_baggage(self):
        case = cp.make_propagation_case(self.seed)
        cp.assert_ot_baggage(self._wire_headers(), case)
        cp.assert_ot_baggage(self._downstream_headers(), case)

    def setup_consume_datadog_headers(self):
        self._ensure_consume_setup()

    def test_consume_datadog_headers(self):
        case = cp.make_propagation_case(self.seed)
        cp.assert_traceparent(self._wire_headers(), case, require_new_span_id=False)
        cp.assert_datadog_headers(self._downstream_headers(), case)

    def setup_consume_canary_not_leaked(self):
        self._ensure_consume_setup()

    def test_consume_canary_not_leaked(self):
        case = cp.make_propagation_case(self.seed)
        assert case.canary_header in self._wire_headers(), "Precondition: canary must be present on wire message"
        downstream_headers = self._downstream_headers()
        cp.assert_traceparent(downstream_headers, case)
        cp.assert_canary_not_leaked(downstream_headers, case)
