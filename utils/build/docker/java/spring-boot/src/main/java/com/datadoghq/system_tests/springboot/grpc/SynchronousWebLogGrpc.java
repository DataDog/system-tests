package com.datadoghq.system_tests.springboot.grpc;

import com.google.protobuf.Value;
import io.grpc.ManagedChannel;
import io.grpc.ManagedChannelBuilder;
import java.util.concurrent.TimeUnit;

public class SynchronousWebLogGrpc implements AutoCloseable {

    private final ManagedChannel channel;
    private final WeblogGrpc.WeblogBlockingStub impl;

    public SynchronousWebLogGrpc(int port) {
        this.channel = ManagedChannelBuilder.forAddress("localhost", port).usePlaintext().build();
        this.impl = WeblogGrpc.newBlockingStub(channel);
    }

    public String unary(String message) {
        Value unary = impl.withDeadlineAfter(10, TimeUnit.SECONDS).unary(Value.newBuilder().setStringValue(message).build());
        return unary.getStringValue();
    }

    public String unary(String target, String message) {
        if (target == null || target.isEmpty()) {
            return unary(message);
        }
        ManagedChannel customChannel = ManagedChannelBuilder.forTarget(target).usePlaintext().build();
        try {
            WeblogGrpc.WeblogBlockingStub stub = WeblogGrpc.newBlockingStub(customChannel);
            Value unary = stub.withDeadlineAfter(10, TimeUnit.SECONDS).unary(Value.newBuilder().setStringValue(message).build());
            return unary.getStringValue();
        } finally {
            customChannel.shutdown();
        }
    }

    @Override
    public void close() {
        channel.shutdown();
    }
}
