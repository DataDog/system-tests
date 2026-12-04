package com.datadoghq.system_tests.springboot.grpc;

import io.grpc.Context;
import io.grpc.Contexts;
import io.grpc.Metadata;
import io.grpc.Server;
import io.grpc.ServerCall;
import io.grpc.ServerCallHandler;
import io.grpc.ServerInterceptor;
import io.grpc.ServerInterceptors;
import io.grpc.netty.shaded.io.grpc.netty.NettyServerBuilder;

import java.io.IOException;
import java.net.InetAddress;
import java.net.InetSocketAddress;
import java.net.UnknownHostException;
import java.util.ArrayList;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Locale;
import java.util.Map;

public class WebLogInterface implements AutoCloseable {

    public static final Context.Key<Map<String, List<String>>> INCOMING_METADATA_KEY =
            Context.key("weblog-incoming-metadata");

    private final Server server;

    public WebLogInterface() throws IOException {
        ServerInterceptor metadataCaptureInterceptor = new ServerInterceptor() {
            @Override
            public <ReqT, RespT> ServerCall.Listener<ReqT> interceptCall(
                    ServerCall<ReqT, RespT> call,
                    Metadata headers,
                    ServerCallHandler<ReqT, RespT> next) {
                Map<String, List<String>> captured = new LinkedHashMap<>();
                for (String keyName : headers.keys()) {
                    if (keyName.endsWith(Metadata.BINARY_HEADER_SUFFIX)) {
                        continue;
                    }
                    Metadata.Key<String> key = Metadata.Key.of(keyName, Metadata.ASCII_STRING_MARSHALLER);
                    Iterable<String> values = headers.getAll(key);
                    if (values != null) {
                        List<String> list = new ArrayList<>();
                        for (String value : values) {
                            list.add(value);
                        }
                        captured.put(keyName.toLowerCase(Locale.ROOT), list);
                    }
                }
                Context ctx = Context.current().withValue(INCOMING_METADATA_KEY, captured);
                return Contexts.interceptCall(ctx, call, headers, next);
            }
        };
        this.server = serverBuilder()
                .addService(ServerInterceptors.intercept(new Responder(), metadataCaptureInterceptor))
                .build()
                .start();
    }

    public int getPort() {
        return server.getPort();
    }

    private static NettyServerBuilder serverBuilder() {
        try {
            return NettyServerBuilder.forAddress(
                    new InetSocketAddress(InetAddress.getByName("0.0.0.0"), 7778));
        } catch (UnknownHostException e) {
            throw new AssertionError(e);
        }
    }

    @Override
    public void close() {
        server.shutdownNow();
    }
}
