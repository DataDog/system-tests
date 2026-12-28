<?php

require_once __DIR__ . '/vendor/autoload.php';
require_once __DIR__ . '/messaging_common.php';

use PhpAmqpLib\Connection\AMQPStreamConnection;
use PhpAmqpLib\Exception\AMQPTimeoutException;
use PhpAmqpLib\Message\AMQPMessage;
use PhpAmqpLib\Wire\AMQPTable;

function rabbitmq_with_channel(callable $action)
{
    $queue = $_GET['queue'] ?? 'DistributedTracingContextPropagation';
    $exchange = $_GET['exchange'] ?? 'DistributedTracingContextPropagation';
    $routingKey = $_GET['routing_key'] ?? 'DistributedTracingContextPropagationRoutingKey';

    $connection = new AMQPStreamConnection('rabbitmq', 5672, 'guest', 'guest');
    try {
        $channel = $connection->channel();
        $channel->exchange_declare($exchange, 'direct', false, true, false);
        $channel->queue_declare($queue, false, true, false, false);
        $channel->queue_bind($queue, $exchange, $routingKey);
        $action($channel, $queue, $exchange, $routingKey);
        $channel->close();
    } finally {
        $connection->close();
    }
}

function rabbitmq_produce()
{
    $headers = messaging_request_headers();
    rabbitmq_with_channel(function ($channel, $queue, $exchange, $routingKey) use ($headers) {
        $properties = $headers ? ['application_headers' => new AMQPTable($headers)] : [];
        $message = new AMQPMessage('Hello from PHP RabbitMQ Context Propagation Test', $properties);
        $channel->basic_publish($message, $exchange, $routingKey);
    });
    messaging_json(['result' => 'ok']);
}

function rabbitmq_consume()
{
    $timeout = isset($_GET['timeout']) ? (float)$_GET['timeout'] : 60;
    $downstreamUrl = $_GET['downstream_url'] ?? '';
    $result = null;

    rabbitmq_with_channel(function ($channel, $queue) use ($timeout, $downstreamUrl, &$result) {
        $callback = function (AMQPMessage $message) use ($downstreamUrl, &$result) {
            $headers = $message->has('application_headers')
                ? $message->get('application_headers')->getNativeData()
                : [];
            $result = [
                'message' => $message->getBody(),
                'headers' => messaging_string_headers($headers),
            ];
            if ($downstreamUrl !== '') {
                $result['downstream_headers'] = messaging_call_downstream($downstreamUrl);
            }
            $message->ack();
        };
        $consumerTag = $channel->basic_consume($queue, '', false, false, false, false, $callback);

        $deadline = microtime(true) + $timeout;
        while ($result === null && ($remaining = $deadline - microtime(true)) > 0) {
            try {
                $channel->wait(null, false, $remaining);
            } catch (AMQPTimeoutException $e) {
                break;
            }
        }
        $channel->basic_cancel($consumerTag);
    });

    if ($result === null) {
        http_response_code(500);
        messaging_json(['error' => "Message not consumed within {$timeout}s"]);
        return;
    }
    messaging_json($result);
}

messaging_route('rabbitmq', [
    '/produce' => 'rabbitmq_produce',
    '/consume' => 'rabbitmq_consume',
]);
