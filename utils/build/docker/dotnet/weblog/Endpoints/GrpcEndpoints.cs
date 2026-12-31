using System;
using System.Collections.Generic;
using System.Net.Http;
using System.Text.Json;
using System.Threading.Tasks;
using Google.Protobuf;
using Google.Protobuf.WellKnownTypes;
using Grpc.Core;
using Grpc.Net.Client;
using Microsoft.AspNetCore.Builder;
using Microsoft.AspNetCore.Http;
using Microsoft.AspNetCore.Routing;

namespace weblog;

[BindServiceMethod(typeof(WeblogGrpcBase), nameof(BindService))]
public abstract class WeblogGrpcBase
{
    internal static readonly Method<Value, Value> UnaryMethod = new(
        MethodType.Unary,
        "weblog.Weblog",
        "Unary",
        Marshallers.Create(m => m.ToByteArray(), Value.Parser.ParseFrom),
        Marshallers.Create(m => m.ToByteArray(), Value.Parser.ParseFrom));

    public static void BindService(ServiceBinderBase serviceBinder, WeblogGrpcBase? serviceImpl)
    {
        serviceBinder.AddMethod(UnaryMethod, serviceImpl == null
            ? null
            : new UnaryServerMethod<Value, Value>(serviceImpl.Unary));
    }

    public virtual Task<Value> Unary(Value request, ServerCallContext context)
    {
        throw new RpcException(new Status(StatusCode.Unimplemented, ""));
    }
}

public class WeblogGrpcService : WeblogGrpcBase
{
    public override async Task<Value> Unary(Value request, ServerCallContext context)
    {
        var raw = request.StringValue;
        if (!string.IsNullOrEmpty(raw) && raw.StartsWith('{'))
        {
            try
            {
                using var doc = JsonDocument.Parse(raw);
                if (doc.RootElement.ValueKind == JsonValueKind.Object &&
                    doc.RootElement.TryGetProperty("action", out var actionEl) &&
                    actionEl.GetString() == "context_propagation")
                {
                    var headers = new Dictionary<string, List<string>>();
                    foreach (var entry in context.RequestHeaders)
                    {
                        if (entry.IsBinary)
                        {
                            continue;
                        }
                        var key = entry.Key.ToLowerInvariant();
                        if (!headers.TryGetValue(key, out var list))
                        {
                            list = new List<string>();
                            headers[key] = list;
                        }
                        list.Add(entry.Value);
                    }

                    var result = new Dictionary<string, object?>
                    {
                        ["headers"] = headers
                    };

                    if (doc.RootElement.TryGetProperty("downstream_url", out var urlEl))
                    {
                        var downstreamUrl = urlEl.GetString();
                        if (!string.IsNullOrWhiteSpace(downstreamUrl))
                        {
                            using var httpClient = new HttpClient();
                            var body = await httpClient.GetStringAsync(downstreamUrl);
                            result["downstream_headers"] = JsonSerializer.Deserialize<Dictionary<string, object?>>(body);
                        }
                    }

                    return Value.ForString(JsonSerializer.Serialize(result));
                }
            }
            catch (JsonException)
            {
                // Fall through to default string response for non-JSON inputs.
            }
        }

        return Value.ForString("hello " + raw);
    }
}

public class GrpcEndpoints : ISystemTestEndpoint
{
    public void Register(IEndpointRouteBuilder routeBuilder)
    {
        routeBuilder.MapGet("/grpc/call", async context =>
        {
            var target = context.Request.Query["target"].ToString();
            if (string.IsNullOrWhiteSpace(target))
            {
                target = "127.0.0.1:7778";
            }
            var address = target.StartsWith("http://", StringComparison.OrdinalIgnoreCase) ||
                          target.StartsWith("https://", StringComparison.OrdinalIgnoreCase)
                ? target
                : $"http://{target}";

            var downstreamUrl = context.Request.Query["downstream_url"].ToString();
            var payload = new Dictionary<string, object?>
            {
                ["action"] = "context_propagation"
            };
            if (!string.IsNullOrWhiteSpace(downstreamUrl))
            {
                payload["downstream_url"] = downstreamUrl;
            }

            using var channel = GrpcChannel.ForAddress(address);
            var invoker = channel.CreateCallInvoker();
            var request = Value.ForString(JsonSerializer.Serialize(payload));
            var response = await invoker.AsyncUnaryCall(
                WeblogGrpcService.UnaryMethod,
                null,
                new CallOptions(deadline: DateTime.UtcNow.AddSeconds(10)),
                request);

            context.Response.ContentType = "application/json";
            await context.Response.WriteAsync(response.StringValue);
        });
    }
}
