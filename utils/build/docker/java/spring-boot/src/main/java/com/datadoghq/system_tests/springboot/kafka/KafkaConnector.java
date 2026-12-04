package com.datadoghq.system_tests.springboot.kafka;

import com.datadoghq.system_tests.iast.utils.Utils;
import com.fasterxml.jackson.core.type.TypeReference;
import com.fasterxml.jackson.databind.ObjectMapper;
import org.apache.kafka.clients.producer.ProducerConfig;
import org.apache.kafka.clients.producer.ProducerRecord;
import org.apache.kafka.common.header.Header;
import org.apache.kafka.common.header.internals.RecordHeader;
import org.apache.kafka.common.serialization.StringSerializer;
import org.springframework.kafka.core.DefaultKafkaProducerFactory;
import org.springframework.kafka.core.KafkaTemplate;
import org.springframework.kafka.core.ProducerFactory;
import org.apache.kafka.clients.consumer.KafkaConsumer;
import org.apache.kafka.clients.consumer.ConsumerRecord;
import org.apache.kafka.clients.consumer.ConsumerRecords;

import javax.annotation.Nonnull;
import java.nio.charset.StandardCharsets;
import java.time.Duration;
import java.util.Collections;
import java.util.HashMap;
import java.util.Map;
import java.util.Properties;
import java.util.function.Consumer;

public class KafkaConnector {
    public static final String BOOTSTRAP_SERVERS = "kafka:9092";
    public static final String CONSUMER_GROUP = "testgroup1";
    public static final String DEFAULT_TOPIC = "dsm-system-tests-queue";
    public final String topic;

    public KafkaConnector(){
        this(DEFAULT_TOPIC);
    }

    public KafkaConnector(String topic){
        this.topic = topic;
    }

    private static KafkaTemplate<String, String> createKafkaTemplateForProducer() {
        Map<String, Object> props = new HashMap<>();
        props.put(ProducerConfig.BOOTSTRAP_SERVERS_CONFIG, BOOTSTRAP_SERVERS);
        props.put(ProducerConfig.KEY_SERIALIZER_CLASS_CONFIG, StringSerializer.class);
        props.put(ProducerConfig.VALUE_SERIALIZER_CLASS_CONFIG, StringSerializer.class);
        ProducerFactory<String, String> producerFactory = new DefaultKafkaProducerFactory<>(props);
        return new KafkaTemplate<String, String>(producerFactory);
    }

    private static KafkaConsumer<String, String> createKafkaConsumer(String topic) {
        Properties props = new Properties();
        props.setProperty("bootstrap.servers", BOOTSTRAP_SERVERS);
        props.setProperty("group.id", CONSUMER_GROUP.concat(topic));
        props.setProperty("enable.auto.commit", "true");
        props.setProperty("auto.commit.interval.ms", "1000");
        props.setProperty("key.deserializer", "org.apache.kafka.common.serialization.StringDeserializer");
        props.setProperty("value.deserializer", "org.apache.kafka.common.serialization.StringDeserializer");
        props.setProperty("auto.offset.reset", "earliest");
        return new KafkaConsumer<String, String>(props);
    }

    public Thread startProducingMessage(String message) throws Exception {
        Thread thread = new Thread("KafkaProduce") {
            public void run() {
                KafkaTemplate<String, String> kafkaTemplate = createKafkaTemplateForProducer();
                System.out.printf("Publishing message: %s%n", message);
                kafkaTemplate.send(topic, message);
            }
        };
        thread.start();

        return thread;
    }

    // Ideally we should be able to use @Component and @KafkaListener to auto consume messages, but I wasn't able
    // to get it to work. Can look into this as a follow up.
    public Thread startConsumingMessages(String topicName) throws Exception {
        Thread thread = new Thread("KafkaConsume") {
            public void run() {
                KafkaConsumer<String, String> consumer = createKafkaConsumer(topicName);
                consumer.subscribe(Collections.singletonList(topic));
                ConsumerRecords<String, String> records = consumer.poll(Duration.ofMillis(Long.MAX_VALUE));
                for (ConsumerRecord<String, String> record : records) {
                    System.out.println("got record! " + record.value() + " from " + record.topic());
                }
            }
        };
        thread.start();
        System.out.println("Started Kafka consumer thread");
        return thread;
    }

    public Thread startConsumingMessages(String groupName, long timeoutMs, Consumer<ConsumerRecords<String, String>> callback) throws Exception {
        Thread thread = new Thread("KafkaConsume") {
            public void run() {
                try (KafkaConsumer<String, String> consumer = createKafkaConsumer(groupName)) {
                    consumer.subscribe(Collections.singletonList(topic));
                    while (true) {
                        ConsumerRecords<String, String> records = consumer.poll(Duration.ofMillis(timeoutMs));
                        if (records.isEmpty()) {
                            consumer.unsubscribe();
                            break;
                        }
                        callback.accept(records);
                    }
                }
            }
        };
        thread.start();
        System.out.println("Started Kafka consumer thread");
        return thread;
    }

    // For APM testing, produce message without starting a new thread
    public void produceMessageWithoutNewThread(String message) throws Exception {
        produceMessageWithoutNewThread(message, (Map<String, String>) null);
    }

    public void produceMessageWithoutNewThread(String message, Map<String, String> headers) throws Exception {
        KafkaTemplate<String, String> kafkaTemplate = createKafkaTemplateForProducer();
        System.out.printf("Publishing message: %s%n", message);
        ProducerRecord<String, String> record = new ProducerRecord<>(topic, message);
        if (headers != null) {
            for (Map.Entry<String, String> entry : headers.entrySet()) {
                record.headers().add(new RecordHeader(entry.getKey(), entry.getValue().getBytes(StandardCharsets.UTF_8)));
            }
        }
        kafkaTemplate.send(record).get();
    }

    // For APM testing, produce message without starting a new thread
    public void produceMessageWithoutNewThread(@Nonnull String key, @Nonnull String value) throws Exception {
        KafkaTemplate<String, String> kafkaTemplate = createKafkaTemplateForProducer();
        System.out.printf("Publishing message: %s->%s%n", key, value);
        kafkaTemplate.send(topic, key, value);
    }

    // For APM testing, a consume message without starting a new thread
    public boolean consumeMessageWithoutNewThread(Integer timeout_ms) throws Exception {
        return consumeMessageWithDetails(timeout_ms, null) != null;
    }

    public Map<String, Object> consumeMessageWithDetails(Integer timeoutMs, String downstreamUrl) throws Exception {
        try (KafkaConsumer<String, String> consumer = createKafkaConsumer(topic)) {
            consumer.subscribe(Collections.singletonList(topic));
            long startTime = System.currentTimeMillis();
            ObjectMapper mapper = new ObjectMapper();

            while (System.currentTimeMillis() - startTime < timeoutMs) {
                ConsumerRecords<String, String> records = consumer.poll(Duration.ofMillis(100));
                for (ConsumerRecord<String, String> record : records) {
                    System.out.println("got record! " + record.value() + " from " + record.topic());
                    Map<String, String> rawHeaders = new HashMap<>();
                    for (Header header : record.headers()) {
                        if (header.value() != null) {
                            rawHeaders.put(header.key(), new String(header.value(), StandardCharsets.UTF_8));
                        }
                    }
                    Map<String, Object> result = new HashMap<>();
                    result.put("message", record.value());
                    result.put("headers", rawHeaders);
                    if (downstreamUrl != null && !downstreamUrl.isEmpty()) {
                        String body = Utils.sendGetRequest(downstreamUrl);
                        Map<String, Object> downstreamHeaders = mapper.readValue(
                            body, new TypeReference<Map<String, Object>>() {}
                        );
                        result.put("downstream_headers", downstreamHeaders);
                    }
                    return result;
                }
            }
        }
        return null;
    }
}
