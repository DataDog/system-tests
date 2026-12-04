using System;
using System.Collections.Generic;
using System.Net.Http;
using System.Text;
using System.Text.Json;
using System.Threading.Tasks;
using Amazon.SQS;
using Amazon.SQS.Model;
using System.Threading;
using Confluent.Kafka;
using Microsoft.AspNetCore.Builder;
using Microsoft.AspNetCore.Http;
using Microsoft.AspNetCore.Routing;

namespace weblog;

public class MessagingEndpoints : ISystemTestEndpoint
{
    public void Register(IEndpointRouteBuilder routeBuilder)
    {
        routeBuilder.MapGet("/kafka/produce", async context =>
        {
            var topic = context.Request.Query["topic"].ToString();
            var headers = ParseHeadersParam(context.Request.Query["headers"].ToString());
            KafkaProduce(topic, headers);
            await context.Response.CompleteAsync();
        });
        routeBuilder.MapGet("/kafka/consume", async context =>
        {
            var (topic, timeout) = GetQueueNameAndTimeout("topic", context);
            var downstreamUrl = context.Request.Query["downstream_url"].ToString();
            var result = KafkaConsume(topic, timeout, downstreamUrl);
            if (result == null)
            {
                context.Response.StatusCode = 500;
                await context.Response.CompleteAsync();
                return;
            }
            context.Response.ContentType = "application/json";
            await context.Response.WriteAsync(JsonSerializer.Serialize(result));
        });
        routeBuilder.MapGet("/rabbitmq/produce", async context =>
        {
            var queue = context.Request.Query["queue"].ToString();
            var headers = ParseHeadersParam(context.Request.Query["headers"].ToString());
            // request can contain an "exchange" parameter, but we don't need it
            RabbitProduce(queue, headers);
            await context.Response.CompleteAsync();
        });
        routeBuilder.MapGet("/rabbitmq/consume", async context =>
        {
            var (queue, timeout) = GetQueueNameAndTimeout("queue", context);
            var downstreamUrl = context.Request.Query["downstream_url"].ToString();
            var result = RabbitConsume(queue, timeout, downstreamUrl);
            if (result == null)
            {
                context.Response.StatusCode = 500;
                await context.Response.CompleteAsync();
                return;
            }
            context.Response.ContentType = "application/json";
            await context.Response.WriteAsync(JsonSerializer.Serialize(result));
        });
        routeBuilder.MapGet("/sqs/produce", async context =>
        {
            var queue = context.Request.Query["queue"].ToString();
            var message = context.Request.Query["message"].ToString();
            await SqsProduce(queue, message);
            await context.Response.CompleteAsync();
        });
        routeBuilder.MapGet("/sqs/consume", async context =>
        {
            var (queue, timeout) = GetQueueNameAndTimeout("queue", context);
            var message = context.Request.Query["message"].ToString();
            var success = await SqsConsume(queue, timeout, message);
            if (!success)
                context.Response.StatusCode = 500;
            await context.Response.CompleteAsync();
        });
        return;

        // extracts and parses the queue name and timeout from the request parameters
        (string, TimeSpan) GetQueueNameAndTimeout(string queueParamName, HttpContext context)
        {
            var queue = context.Request.Query[queueParamName].ToString();
            TimeSpan timeout;
            try
            {
                timeout = TimeSpan.FromSeconds(Int32.Parse(context.Request.Query["timeout"].ToString()));
            }
            catch // I don't want to deal with the different ways this can fail, I'm catching all to set the default.
            {
                Console.WriteLine("timeout set to default value");
                timeout = TimeSpan.FromMinutes(1);
            }

            return (queue, timeout);
        }
    }

    private static Dictionary<string, string>? ParseHeadersParam(string raw)
    {
        if (string.IsNullOrWhiteSpace(raw))
            return null;
        return JsonSerializer.Deserialize<Dictionary<string, string>>(raw);
    }

    private static Dictionary<string, string>? FetchDownstreamHeaders(string downstreamUrl)
    {
        if (string.IsNullOrWhiteSpace(downstreamUrl))
            return null;
        using var httpClient = new HttpClient { Timeout = TimeSpan.FromSeconds(10) };
        var body = httpClient.GetStringAsync(downstreamUrl).GetAwaiter().GetResult();
        return JsonSerializer.Deserialize<Dictionary<string, string>>(body);
    }

    private static void KafkaProduce(string topic, Dictionary<string, string>? headers)
    {
        using var producer = KafkaHelper.GetProducer("kafka:9092");
        var msg = new Message<Null, string> { Value = "message produced from dotnet" };
        if (headers != null && headers.Count > 0)
        {
            msg.Headers = new Headers();
            foreach (var kv in headers)
            {
                msg.Headers.Add(kv.Key, Encoding.UTF8.GetBytes(kv.Value));
            }
        }
        producer.Produce(topic, msg);
        producer.Flush();
        Console.WriteLine("kafka message produced to topic " + topic);
    }

    private static Dictionary<string, object?>? KafkaConsume(string topic, TimeSpan timeout, string downstreamUrl)
    {
        Console.WriteLine("consuming one message from topic " + topic);
        using var consumer = KafkaHelper.GetConsumer("kafka:9092", "apm_test_" + topic);
        consumer.Subscribe(new List<string> { topic });
        var result = consumer.Consume((int)timeout.TotalMilliseconds);
        if (result == null)
        {
            return null;
        }

        var rawHeaders = new Dictionary<string, string>();
        if (result.Message.Headers != null)
        {
            foreach (var h in result.Message.Headers)
            {
                var val = h.GetValueBytes();
                if (val != null)
                    rawHeaders[h.Key] = Encoding.UTF8.GetString(val);
            }
        }
        var payload = new Dictionary<string, object?>
        {
            ["message"] = result.Message.Value,
            ["headers"] = rawHeaders
        };
        if (!string.IsNullOrWhiteSpace(downstreamUrl))
        {
            payload["downstream_headers"] = FetchDownstreamHeaders(downstreamUrl);
        }
        Console.WriteLine("received message: " + result.Message);
        return payload;
    }

    private static void RabbitProduce(string queue, Dictionary<string, string>? headers)
    {
        using var helper = new RabbitMQHelper();
        helper.CreateQueue(queue);
        helper.DirectPublish(queue, "hello from dotnet", headers);
        Console.WriteLine("Rabbit message produced to queue " + queue);
    }

    private static Dictionary<string, object?>? RabbitConsume(string queue, TimeSpan timeout, string downstreamUrl)
    {
        Console.WriteLine("consuming one message from queue " + queue);
        using var helper = new RabbitMQHelper();
        helper.CreateQueue(queue); // ensure the queue exist in case this starts before the producer
        var completion = new AutoResetEvent(false);
        Dictionary<string, object?>? payload = null;
        helper.AddListenerWithHeaders(queue, (msg, amqpHeaders) =>
        {
            var rawHeaders = new Dictionary<string, string>();
            if (amqpHeaders != null)
            {
                foreach (var kv in amqpHeaders)
                {
                    if (kv.Value is byte[] bytes)
                        rawHeaders[kv.Key] = Encoding.UTF8.GetString(bytes);
                    else if (kv.Value != null)
                        rawHeaders[kv.Key] = kv.Value.ToString() ?? "";
                }
            }
            var res = new Dictionary<string, object?>
            {
                ["message"] = msg,
                ["headers"] = rawHeaders
            };
            if (!string.IsNullOrWhiteSpace(downstreamUrl))
            {
                res["downstream_headers"] = FetchDownstreamHeaders(downstreamUrl);
            }
            payload = res;
            completion.Set();
        });
        completion.WaitOne(timeout);
        return payload;
    }

    private static async Task SqsProduce(string queue, string message)
    {
        string awsUrl = Environment.GetEnvironmentVariable("SYSTEM_TESTS_AWS_URL");

        IAmazonSQS sqsClient;
        if (!string.IsNullOrEmpty(awsUrl))
        {
            // If SYSTEM_TESTS_AWS_URL is set, use it for ServiceURL
            sqsClient = new AmazonSQSClient(new AmazonSQSConfig { ServiceURL = awsUrl });
        }
        else
        {
            // If SYSTEM_TESTS_AWS_URL is not set, create a default client
            sqsClient = new AmazonSQSClient();
        }
        var responseCreate = await sqsClient.CreateQueueAsync(queue);
        var qUrl = responseCreate.QueueUrl;
        await sqsClient.SendMessageAsync(qUrl, message);
        Console.WriteLine($"SQS message {message} produced to queue {queue} with url {qUrl}");
    }

    private static async Task<bool> SqsConsume(string queue, TimeSpan timeout, string message)
    {
        Console.WriteLine($"consuming one message from SQS queue {queue} in max {(int)timeout.TotalSeconds} seconds");

        string awsUrl = Environment.GetEnvironmentVariable("SYSTEM_TESTS_AWS_URL");

        IAmazonSQS sqsClient;
        if (!string.IsNullOrEmpty(awsUrl))
        {
            // If SYSTEM_TESTS_AWS_URL is set, use it for ServiceURL
            sqsClient = new AmazonSQSClient(new AmazonSQSConfig { ServiceURL = awsUrl });
        }
        else
        {
            // If SYSTEM_TESTS_AWS_URL is not set, create a default client
            sqsClient = new AmazonSQSClient();
        }
        var responseCreate = await sqsClient.CreateQueueAsync(queue);
        var qUrl = responseCreate.QueueUrl;

        // WaitTimeSeconds must be less than 20, and the timeout provided is often greater, so we do several 1 second calls to handle that.
        for (int i = 0; i < (int)timeout.TotalSeconds; i++)
        {
            var result = await sqsClient.ReceiveMessageAsync(new ReceiveMessageRequest
            {
                QueueUrl = qUrl,
                MaxNumberOfMessages = 1,
                WaitTimeSeconds = 1
            });
            if (result != null && result.Messages.Count != 0 && result.Messages[0].Body == message)
            {
                Console.WriteLine(
                    $"received {result.Messages.Count} message(s). Content: " + string.Join(", ", result.Messages));
                if (result.Messages.Count > 1)
                    Console.WriteLine("ERROR: consumed more than one message from SQS, this shouldn't happen");
                return result.Messages.Count == 1;
            }
        }

        return false;
    }
}