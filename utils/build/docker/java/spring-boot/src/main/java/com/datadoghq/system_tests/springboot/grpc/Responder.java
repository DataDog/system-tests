package com.datadoghq.system_tests.springboot.grpc;

import com.datadoghq.system_tests.iast.utils.Utils;
import com.fasterxml.jackson.core.type.TypeReference;
import com.fasterxml.jackson.databind.JsonNode;
import com.fasterxml.jackson.databind.ObjectMapper;
import com.google.protobuf.Value;
import io.grpc.Status;
import io.grpc.stub.StreamObserver;

import java.util.Collections;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;

public class Responder extends WeblogGrpc.WeblogImplBase {
  private static final ObjectMapper MAPPER = new ObjectMapper();

  @Override
  public void unary(Value request, StreamObserver<Value> responseObserver) {
    String raw = request.getStringValue();
    if (raw != null && raw.startsWith("{")) {
      try {
        JsonNode node = MAPPER.readTree(raw);
        if (node.isObject() && "context_propagation".equals(node.path("action").asText())) {
          Map<String, List<String>> incoming = WebLogInterface.INCOMING_METADATA_KEY.get();
          Map<String, Object> result = new LinkedHashMap<>();
          result.put("headers", incoming != null ? incoming : Collections.emptyMap());

          String downstreamUrl = node.path("downstream_url").asText("");
          if (!downstreamUrl.isEmpty()) {
            String body = Utils.sendGetRequest(downstreamUrl);
            if (body != null && !body.isEmpty()) {
              Map<String, Object> downstreamHeaders = MAPPER.readValue(
                  body, new TypeReference<Map<String, Object>>() {});
              result.put("downstream_headers", downstreamHeaders);
            }
          }

          responseObserver.onNext(Value.newBuilder().setStringValue(MAPPER.writeValueAsString(result)).build());
          responseObserver.onCompleted();
          return;
        }
      } catch (Exception e) {
        responseObserver.onError(Status.INTERNAL.withDescription(e.getMessage()).withCause(e).asRuntimeException());
        return;
      }
    }

    responseObserver.onNext(Value.newBuilder().setStringValue("hello " + raw).build());
    responseObserver.onCompleted();
  }
}
