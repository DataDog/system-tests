package com.datadoghq.system_tests.springboot.rabbitmq;

import com.datadoghq.system_tests.iast.utils.Utils;
import com.fasterxml.jackson.core.type.TypeReference;
import com.fasterxml.jackson.databind.ObjectMapper;
import com.rabbitmq.client.BuiltinExchangeType;
import com.rabbitmq.client.Channel;
import com.rabbitmq.client.Connection;
import com.rabbitmq.client.ConnectionFactory;
import com.rabbitmq.client.Consumer;
import com.rabbitmq.client.DefaultConsumer;
import com.rabbitmq.client.Envelope;
import com.rabbitmq.client.AMQP.BasicProperties;

import java.nio.charset.StandardCharsets;

import com.sun.net.httpserver.HttpExchange;
import com.sun.net.httpserver.HttpHandler;
import com.sun.net.httpserver.HttpServer;

import java.io.IOException;
import java.io.OutputStream;
import java.io.StringWriter;
import java.io.PrintWriter;
import java.net.InetSocketAddress;
import java.time.Duration;
import java.util.Arrays;
import java.util.HashMap;
import java.util.Map;
import java.util.Properties;
import java.util.concurrent.CompletableFuture;
import java.util.concurrent.ThreadLocalRandom;
import java.util.concurrent.TimeUnit;

public class RabbitmqConnector {
	private static final String DIRECT_EXCHANGE_NAME = "systemTestDirectExchange";
	private static final String DIRECT_ROUTING_KEY = "systemTestDirectRoutingKey";
	private static final String QUEUE = "systemTestRabbitmqQueue";

    protected static Channel createChannel() throws Exception {
                ConnectionFactory connectionFactory = new ConnectionFactory();
                connectionFactory.setHost("rabbitmq");
                connectionFactory.setPort(5672);
                connectionFactory.setUsername("guest");
                connectionFactory.setPassword("guest");
                Connection connection = null;
                while (connection == null) {
                    try {
                        connection = connectionFactory.newConnection();
                    } catch (Exception e) {
                        e.printStackTrace();
                    }
                    if (connection == null) {
                        Thread.sleep(/*10s*/10000);
                    }
                }
                return connection.createChannel();
    }

	protected static Consumer createConsumer(Channel channel, int failAfter) throws Exception {
		return new DefaultConsumer(channel) {

			@Override
			public void handleDelivery(String consumerTag,
									   Envelope envelope,
									   BasicProperties properties,
									   byte[] body) throws IOException{

				String message = new String(body, "UTF-8");
				System.out.println("[rabbitmq] Received '" + message + "'");

				long deliveryTag = envelope.getDeliveryTag();
				try {
					Thread.sleep(10);
				} catch (Exception e) {}
				channel.basicAck(deliveryTag, false);
			}
		};
	}

    public Thread startProducingMessage(String message) throws Exception {
        Thread thread = new Thread("RabbitmqProduce") {
            public void run() {
                try {
                    Channel channel = createChannel();
                    channel.exchangeDeclare(DIRECT_EXCHANGE_NAME, BuiltinExchangeType.DIRECT, true);
                    channel.queueDeclare(QUEUE, /*durable=*/true, /*exclusive=*/false, /*autoDelete=*/false, /*arguments=*/null);
                    channel.queueBind(QUEUE, DIRECT_EXCHANGE_NAME, DIRECT_ROUTING_KEY);
                    channel.basicPublish(DIRECT_EXCHANGE_NAME, DIRECT_ROUTING_KEY, null, message.getBytes("UTF-8"));
                    System.out.println("[rabbitmq] Published " + message);
                } catch (Exception e) {
                    System.out.println("[rabbitmq] Unable to produce message");
                    e.printStackTrace();
                }
            }
        };
        thread.start();
        return thread;
    }


    public Thread startProducingMessageWithQueue(String message, String queue, String exchange) throws Exception {
        Thread thread = new Thread("RabbitmqProduce") {
            public void run() {
                try {
                    Channel channel = createChannel();
                    channel.exchangeDeclare(exchange, BuiltinExchangeType.DIRECT, true);
                    channel.queueDeclare(queue, /*durable=*/true, /*exclusive=*/false, /*autoDelete=*/false, /*arguments=*/null);
                    channel.queueBind(queue, exchange, DIRECT_ROUTING_KEY.concat(queue));
                    channel.basicPublish(exchange, DIRECT_ROUTING_KEY.concat(queue), null, message.getBytes("UTF-8"));
                    System.out.println("[rabbitmq] Published " + message);
                } catch (Exception e) {
                    System.out.println("[rabbitmq] Unable to produce message");
                    e.printStackTrace();
                }
            }
        };
        thread.start();
        return thread;
    }

    public Thread startConsumingMessages() throws Exception {
        System.out.println("[rabbitmq] Start consuming messages");
        Thread thread = new Thread("RabbitmqConsume") {
            public void run() {
                try {
                    Channel channel = createChannel();

                    channel.exchangeDeclare(DIRECT_EXCHANGE_NAME, BuiltinExchangeType.DIRECT, true);
                    channel.queueDeclare(QUEUE, /*durable=*/true, /*exclusive=*/false, /*autoDelete=*/false, /*arguments=*/null);
                    channel.queueBind(QUEUE, DIRECT_EXCHANGE_NAME, DIRECT_ROUTING_KEY);
                    System.out.println("[rabbitmq] Start consume-side bindings");

                    final Consumer consumer = createConsumer(channel, ThreadLocalRandom.current().nextInt(0, 200));
                    channel.basicConsume(QUEUE, /*autoAck=*/false, consumer);
                } catch (Exception e) {
                    System.out.println("[rabbitmq] Unable to consume message");
                    e.printStackTrace();
                }
            }
        };
        thread.start();
        return thread;
    }

    public CompletableFuture<Boolean> startConsumingMessagesWithQueue(String queue, String exchange, Integer timeout) throws Exception {
        CompletableFuture<Boolean> future = new CompletableFuture<>();

        System.out.println("[rabbitmq] Start consuming messages");
        Thread thread = new Thread("RabbitmqConsume") {
            public void run() {
                try {
                    Channel channel = createChannel();

                    channel.exchangeDeclare(exchange, BuiltinExchangeType.DIRECT, true);
                    channel.queueDeclare(queue, /*durable=*/true, /*exclusive=*/false, /*autoDelete=*/false, /*arguments=*/null);
                    channel.queueBind(queue, exchange, DIRECT_ROUTING_KEY.concat(queue));
                    System.out.println("[rabbitmq] Start consume-side bindings");

                    final Consumer consumer = createConsumer(channel, ThreadLocalRandom.current().nextInt(0, 200));
                    channel.basicConsume(queue, /*autoAck=*/false, consumer);

                    future.complete(true); // Message consumed successfully
                } catch (Exception e) {
                    System.out.println("[rabbitmq] Unable to consume message");
                    e.printStackTrace();
                    future.complete(false); // Error occurred
                }
            }
        };
        thread.start();

        // Add timeout
        if (timeout > 0) {
            thread.join(TimeUnit.SECONDS.toMillis(timeout));
            if (thread.isAlive()) {
                future.complete(false); // Timeout occurred
                thread.interrupt(); // Interrupt the thread if still running
            }
        }
        return future;
    }

    public void produceMessageWithQueue(String message, String queue, String exchange, Map<String, String> headers) throws Exception {
        Channel channel = createChannel();
        Connection connection = channel.getConnection();
        try {
            channel.exchangeDeclare(exchange, BuiltinExchangeType.DIRECT, true);
            channel.queueDeclare(queue, /*durable=*/true, /*exclusive=*/false, /*autoDelete=*/false, /*arguments=*/null);
            channel.queueBind(queue, exchange, DIRECT_ROUTING_KEY.concat(queue));
            BasicProperties props = null;
            if (headers != null && !headers.isEmpty()) {
                Map<String, Object> amqpHeaders = new HashMap<>(headers);
                props = new BasicProperties.Builder().headers(amqpHeaders).build();
            }
            channel.basicPublish(exchange, DIRECT_ROUTING_KEY.concat(queue), props, message.getBytes(StandardCharsets.UTF_8));
            System.out.println("[rabbitmq] Published " + message);
        } finally {
            try {
                channel.close();
            } catch (Exception ignored) {
            }
            try {
                connection.close();
            } catch (Exception ignored) {
            }
        }
    }

    public Map<String, Object> consumeMessageWithDetails(String queue, String exchange, Integer timeoutSec, String downstreamUrl) throws Exception {
        Channel channel = createChannel();
        Connection connection = channel.getConnection();
        CompletableFuture<Map<String, Object>> resultFuture = new CompletableFuture<>();
        ObjectMapper mapper = new ObjectMapper();
        try {
            channel.exchangeDeclare(exchange, BuiltinExchangeType.DIRECT, true);
            channel.queueDeclare(queue, /*durable=*/true, /*exclusive=*/false, /*autoDelete=*/false, /*arguments=*/null);
            channel.queueBind(queue, exchange, DIRECT_ROUTING_KEY.concat(queue));

            final Consumer consumer = new DefaultConsumer(channel) {
                @Override
                public void handleDelivery(String consumerTag, Envelope envelope, BasicProperties properties, byte[] body) throws IOException {
                    String msgText = new String(body, StandardCharsets.UTF_8);
                    System.out.println("[rabbitmq] Received '" + msgText + "'");
                    Map<String, String> rawHeaders = new HashMap<>();
                    if (properties != null && properties.getHeaders() != null) {
                        for (Map.Entry<String, Object> entry : properties.getHeaders().entrySet()) {
                            Object val = entry.getValue();
                            if (val instanceof byte[]) {
                                rawHeaders.put(entry.getKey(), new String((byte[]) val, StandardCharsets.UTF_8));
                            } else if (val != null) {
                                rawHeaders.put(entry.getKey(), val.toString());
                            }
                        }
                    }
                    Map<String, Object> result = new HashMap<>();
                    result.put("message", msgText);
                    result.put("headers", rawHeaders);
                    if (downstreamUrl != null && !downstreamUrl.isEmpty()) {
                        try {
                            String respBody = Utils.sendGetRequest(downstreamUrl);
                            Map<String, Object> downstreamHeaders = mapper.readValue(
                                respBody, new TypeReference<Map<String, Object>>() {}
                            );
                            result.put("downstream_headers", downstreamHeaders);
                        } catch (Exception e) {
                            resultFuture.completeExceptionally(e);
                            channel.basicAck(envelope.getDeliveryTag(), false);
                            return;
                        }
                    }
                    channel.basicAck(envelope.getDeliveryTag(), false);
                    resultFuture.complete(result);
                }
            };
            channel.basicConsume(queue, /*autoAck=*/false, consumer);
            return resultFuture.get(timeoutSec, TimeUnit.SECONDS);
        } finally {
            try {
                channel.close();
            } catch (Exception ignored) {
            }
            try {
                connection.close();
            } catch (Exception ignored) {
            }
        }
    }
}
