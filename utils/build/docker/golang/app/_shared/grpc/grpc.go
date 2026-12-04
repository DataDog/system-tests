package grpc

import (
	"context"
	"encoding/json"
	"fmt"
	"io"
	"log"
	"net"
	"net/http"
	"strings"

	"google.golang.org/grpc"
	"google.golang.org/grpc/credentials/insecure"
	"google.golang.org/grpc/metadata"
	"google.golang.org/grpc/reflection"
	"google.golang.org/protobuf/types/known/structpb"

	grpctrace "github.com/DataDog/dd-trace-go/contrib/google.golang.org/grpc/v2"

	"systemtests.weblog/_shared/common"
)

type propagationRequest struct {
	Action        string `json:"action"`
	DownstreamURL string `json:"downstream_url,omitempty"`
}

func ListenAndServe() {
	lis, err := net.Listen("tcp", ":7778")
	if err != nil {
		log.Fatalf("failed to listen: %v", err)
	}
	grpcServer := grpc.NewServer(
		grpc.UnaryInterceptor(grpctrace.UnaryServerInterceptor(grpctrace.WithRequestTags())),
		grpc.StreamInterceptor(grpctrace.StreamServerInterceptor()),
		grpc.Creds(insecure.NewCredentials()),
	)
	RegisterWeblogServer(grpcServer, server{})
	reflection.Register(grpcServer)
	if err := grpcServer.Serve(lis); err != nil {
		log.Fatal(err)
	}
}

func CallHandler(w http.ResponseWriter, r *http.Request) {
	target := r.URL.Query().Get("target")
	if target == "" {
		target = "127.0.0.1:7778"
	}
	downstreamURL := r.URL.Query().Get("downstream_url")

	conn, err := grpc.NewClient(target, dialOptions()...)
	if err != nil {
		http.Error(w, fmt.Sprintf("grpc.NewClient: %v", err), http.StatusInternalServerError)
		return
	}
	defer conn.Close()

	payloadBytes, err := json.Marshal(propagationRequest{
		Action:        "context_propagation",
		DownstreamURL: downstreamURL,
	})
	if err != nil {
		http.Error(w, fmt.Sprintf("json.Marshal: %v", err), http.StatusInternalServerError)
		return
	}

	client := NewWeblogClient(conn)
	resp, err := client.Unary(r.Context(), structpb.NewStringValue(string(payloadBytes)))
	if err != nil {
		http.Error(w, fmt.Sprintf("grpc Unary: %v", err), http.StatusInternalServerError)
		return
	}

	w.Header().Set("Content-Type", "application/json")
	w.WriteHeader(http.StatusOK)
	w.Write([]byte(resp.GetStringValue()))
}

type server struct {
	UnimplementedWeblogServer
}

func (s server) Unary(ctx context.Context, req *structpb.Value) (*structpb.Value, error) {
	raw := req.GetStringValue()
	if strings.HasPrefix(raw, "{") {
		var pReq propagationRequest
		if err := json.Unmarshal([]byte(raw), &pReq); err == nil && pReq.Action == "context_propagation" {
			headers := make(map[string][]string)
			if md, ok := metadata.FromIncomingContext(ctx); ok {
				for k, v := range md {
					headers[strings.ToLower(k)] = append([]string(nil), v...)
				}
			}
			result := map[string]any{
				"headers": headers,
			}
			if pReq.DownstreamURL != "" {
				httpReq, err := http.NewRequestWithContext(ctx, http.MethodGet, pReq.DownstreamURL, nil)
				if err != nil {
					return nil, err
				}
				httpResp, err := common.HTTPClient().Do(httpReq)
				if err != nil {
					return nil, err
				}
				bodyBytes, readErr := io.ReadAll(httpResp.Body)
				httpResp.Body.Close()
				if readErr != nil {
					return nil, readErr
				}
				var downstreamHeaders map[string]any
				if err := json.Unmarshal(bodyBytes, &downstreamHeaders); err != nil {
					return nil, err
				}
				result["downstream_headers"] = downstreamHeaders
			}
			out, err := json.Marshal(result)
			if err != nil {
				return nil, err
			}
			return structpb.NewStringValue(string(out)), nil
		}
	}
	return structpb.NewStringValue("hello from Go"), nil
}

func (s server) ServerStream(req *structpb.Value, stream Weblog_ServerStreamServer) error {
	for c := 0; c < 10; c++ {
		err := stream.Send(structpb.NewStringValue(fmt.Sprintf("hello from grpc go server %d", c)))
		if err == io.EOF {
			break
		}
		if err != nil {
			return err
		}
	}
	return nil
}

func (s server) ClientStream(stream Weblog_ClientStreamServer) error {
	for {
		_, err := stream.Recv()
		if err == io.EOF {
			return stream.SendAndClose(structpb.NewStringValue("hello from grpc go server"))
		}
		if err != nil {
			return err
		}
	}
}

func (s server) Bidi(stream Weblog_BidiServer) error {
	for {
		_, err := stream.Recv()
		if err == io.EOF {
			return stream.Send(structpb.NewStringValue("hello from grpc go server"))
		}
		if err != nil {
			return err
		}
	}
}
