<?php

require_once __DIR__ . '/messaging_common.php';

const KAFKA_SERVER = 'kafka:9092';

function kafka_produce()
{
    $topic = $_GET['topic'] ?? 'DistributedTracing';
    $headers = messaging_request_headers();

    $conf = new RdKafka\Conf();
    $conf->set('bootstrap.servers', KAFKA_SERVER);
    $producer = new RdKafka\Producer($conf);
    $producer->newTopic($topic)->producev(0, 0, 'Distributed Tracing Test from PHP for Kafka!', null, $headers);
    $err = $producer->flush(10000);
    if ($err !== RD_KAFKA_RESP_ERR_NO_ERROR) {
        throw new RuntimeException('Kafka produce failed: ' . rd_kafka_err2str($err));
    }

    messaging_json(['result' => 'ok']);
}

function kafka_consume()
{
    $topic = $_GET['topic'] ?? 'DistributedTracing';
    $timeout = isset($_GET['timeout']) ? (float)$_GET['timeout'] : 60;

    $conf = new RdKafka\Conf();
    $conf->set('bootstrap.servers', KAFKA_SERVER);
    $conf->set('group.id', 'apm_test_' . $topic);
    $conf->set('auto.offset.reset', 'earliest');
    $conf->set('enable.auto.commit', 'false');
    $consumer = new RdKafka\KafkaConsumer($conf);
    $consumer->assign([new RdKafka\TopicPartition($topic, 0, RD_KAFKA_OFFSET_STORED)]);

    $lastError = 'none';
    try {
        $deadline = microtime(true) + $timeout;
        while (microtime(true) < $deadline) {
            $message = $consumer->consume(1000);
            if ($message->err === RD_KAFKA_RESP_ERR_NO_ERROR) {
                $result = [
                    'message' => $message->payload,
                    'headers' => messaging_string_headers($message->headers ?? []),
                ];
                if (!empty($_GET['downstream_url'])) {
                    $result['downstream_headers'] = messaging_call_downstream($_GET['downstream_url']);
                }
                try {
                    $consumer->commit($message);
                } catch (RdKafka\Exception $e) {
                    error_log("Kafka commit on $topic failed: {$e->getMessage()}");
                }
                messaging_json($result);
                return;
            }
            if ($message->err !== RD_KAFKA_RESP_ERR__TIMED_OUT && $message->err !== RD_KAFKA_RESP_ERR__PARTITION_EOF) {
                $lastError = $message->errstr();
                error_log("Kafka consume from $topic: $lastError");
                $consumer->assign([new RdKafka\TopicPartition($topic, 0, RD_KAFKA_OFFSET_STORED)]);
            }
        }
    } finally {
        $consumer->close();
    }

    http_response_code(500);
    messaging_json(['error' => "Message not consumed from $topic within {$timeout}s (last error: $lastError)"]);
}

messaging_route('kafka', [
    '/produce' => 'kafka_produce',
    '/consume' => 'kafka_consume',
]);
