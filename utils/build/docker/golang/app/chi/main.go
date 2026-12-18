package main

import (
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"math/rand"
	"net/http"
	"os"
	"os/signal"
	"strconv"
	"strings"
	"syscall"
	"time"

	"systemtests.weblog/_shared/common"
	"systemtests.weblog/_shared/dbm"
	"systemtests.weblog/_shared/grpc"
	"systemtests.weblog/_shared/rasp"

	"github.com/go-chi/chi/v5"
	"github.com/sirupsen/logrus"

	chitrace "github.com/DataDog/dd-trace-go/contrib/go-chi/chi.v5/v2"
	httptrace "github.com/DataDog/dd-trace-go/contrib/net/http/v2"
	dd_logrus "github.com/DataDog/dd-trace-go/contrib/sirupsen/logrus/v2"
	"github.com/DataDog/dd-trace-go/v2/appsec"
	ddotel "github.com/DataDog/dd-trace-go/v2/ddtrace/opentelemetry"
	_ "github.com/DataDog/dd-trace-go/v2/ddtrace/opentelemetry/metric"
	"github.com/DataDog/dd-trace-go/v2/ddtrace/tracer"
	"github.com/DataDog/dd-trace-go/v2/profiler"
	"go.opentelemetry.io/otel"
	"go.opentelemetry.io/otel/propagation"
)

func main() {
	logrus.SetFormatter(&logrus.JSONFormatter{})
	logrus.SetOutput(os.Stdout)
	logrus.SetLevel(logrus.DebugLevel)

	// Add Datadog context log hook
	logrus.AddHook(&dd_logrus.DDContextLogHook{})

	tracer.Start()
	defer tracer.Stop()

	err := profiler.Start(
		profiler.WithService("weblog"),
		profiler.WithEnv("system-tests"),
		profiler.WithVersion("1.0"),
		profiler.WithTags(),
		profiler.WithProfileTypes(profiler.CPUProfile, profiler.HeapProfile),
	)

	if err != nil {
		logrus.Fatal(err)
	}
	defer profiler.Stop()

	// Chi rejects non-standard HTTP methods before route middleware runs.
	// Register PROPFIND because it is the method used by semantic-convention coverage;
	// global tracing middleware is not an alternative because it breaks AppSec.
	chi.RegisterMethod("PROPFIND")
	mux := chi.NewRouter().With(chitrace.Middleware())

	mux.HandleFunc("/stats-unique", func(w http.ResponseWriter, r *http.Request) {
		if c := r.URL.Query().Get("code"); c != "" {
			if code, err := strconv.Atoi(c); err == nil {
				w.WriteHeader(code)
				return
			}
		}
		w.WriteHeader(http.StatusOK)
	})

	mux.HandleFunc("/waf", func(w http.ResponseWriter, r *http.Request) {
		body, err := common.ParseBody(r)
		if err == nil {
			appsec.MonitorParsedHTTPBody(r.Context(), body)
		}
		w.Write([]byte("Hello, WAF!\n"))
	})

	mux.HandleFunc("/healthcheck", func(w http.ResponseWriter, r *http.Request) {

		healthCheck, err := common.GetHealtchCheck()
		if err != nil {
			http.Error(w, "Can't get JSON data", http.StatusInternalServerError)
		}

		jsonData, err := json.Marshal(healthCheck)
		if err != nil {
			http.Error(w, "Can't build JSON data", http.StatusInternalServerError)
			return
		}

		w.Header().Set("Content-Type", "application/json")
		w.Write(jsonData)
	})

	mux.HandleFunc("/waf/*", func(w http.ResponseWriter, r *http.Request) {
		body, err := common.ParseBody(r)
		if err == nil {
			appsec.MonitorParsedHTTPBody(r.Context(), body)
		}
		w.Write([]byte("Hello, WAF!\n"))
	})

	mux.HandleFunc("/users", func(w http.ResponseWriter, r *http.Request) {
		userId := r.URL.Query().Get("user")
		if err := appsec.SetUser(r.Context(), userId); err != nil {
			return
		}
		w.Write([]byte("Hello, user!"))
	})

	mux.HandleFunc("/sample_rate_route/{i}", func(w http.ResponseWriter, r *http.Request) {
		w.Write([]byte("OK"))
	})

	mux.HandleFunc("/params/{myParam}", func(w http.ResponseWriter, r *http.Request) {
		w.Write([]byte("OK"))
	})

	mux.HandleFunc("/tag_value/{tag_value}/{status_code}", func(w http.ResponseWriter, r *http.Request) {
		ctx := chi.RouteContext(r.Context())
		tag := ctx.URLParam("tag_value")
		status, _ := strconv.Atoi(ctx.URLParam("status_code"))
		span, _ := tracer.SpanFromContext(r.Context())
		span.SetTag("appsec.events.system_tests_appsec_event.value", tag)
		for key, values := range r.URL.Query() {
			for _, value := range values {
				w.Header().Add(key, value)
			}
		}
		w.WriteHeader(status)
		w.Write([]byte("Value tagged"))
		switch {
		case r.Header.Get("Content-Type") == "application/json":
			body, _ := io.ReadAll(r.Body)
			var bodyMap map[string]any
			if err := json.Unmarshal(body, &bodyMap); err == nil {
				appsec.MonitorParsedHTTPBody(r.Context(), bodyMap)
			}
		case r.ParseForm() == nil:
			appsec.MonitorParsedHTTPBody(r.Context(), r.PostForm)
		}
	})

	mux.HandleFunc("/status", func(w http.ResponseWriter, r *http.Request) {
		if c := r.URL.Query().Get("code"); c != "" {
			if code, err := strconv.Atoi(c); err == nil {
				w.WriteHeader(code)
			}
		}
		w.Write([]byte("OK"))
	})

	mux.HandleFunc("/trace/manual_keep_drop", common.ManualKeepDrop)
	mux.HandleFunc("/security/thread_context_sharing", common.ThreadContextSharing)

	mux.HandleFunc("/make_distant_call", func(w http.ResponseWriter, r *http.Request) {
		url := r.URL.Query().Get("url")
		if url == "" {
			w.Write([]byte("OK"))
			return
		}

		client := httptrace.WrapClient(http.DefaultClient)
		req, _ := http.NewRequestWithContext(r.Context(), http.MethodGet, url, nil)
		// Inject the current span's context into req.Header so headers are
		// visible after client.Do (the wrapped client injects into a cloned request).
		if span, ok := tracer.SpanFromContext(r.Context()); ok {
			tracer.Inject(span.Context(), tracer.HTTPHeadersCarrier(req.Header))
		}
		res, err := client.Do(req)
		if err != nil {
			logrus.Fatalln("client.Do", err)
		}

		defer res.Body.Close()

		requestHeaders := make(map[string]string, len(req.Header))
		for key, values := range req.Header {
			requestHeaders[strings.ToLower(key)] = strings.Join(values, ",")
		}

		responseHeaders := make(map[string]string, len(res.Header))
		for key, values := range res.Header {
			responseHeaders[key] = strings.Join(values, ",")
		}

		jsonResponse, err := json.Marshal(struct {
			URL             string            `json:"url"`
			StatusCode      int               `json:"status_code"`
			RequestHeaders  map[string]string `json:"request_headers"`
			ResponseHeaders map[string]string `json:"response_headers"`
		}{URL: url, StatusCode: res.StatusCode, RequestHeaders: requestHeaders, ResponseHeaders: responseHeaders})
		if err != nil {
			logrus.Fatalln(err)
		}
		w.Header().Set("Content-Type", "application/json")
		w.Write(jsonResponse)
	})

	mux.HandleFunc("/otel_drop_in_extract_and_make_distant_call", func(w http.ResponseWriter, r *http.Request) {
		url := r.URL.Query().Get("url")
		if url == "" {
			w.Write([]byte("OK"))
			return
		}

		// Extract the incoming trace context via the OTel propagation API and start a new span.
		// We intentionally use context.Background() instead of r.Context(): r.Context() already
		// carries the server span created by the HTTP middleware, which would cause the dd-trace-go
		// OTel bridge to parent otel_extract_distant_call to that span rather than creating a
		// fresh root with a span link (the expected restart behavior).
		otel.SetTextMapPropagator(propagation.NewCompositeTextMapPropagator(propagation.TraceContext{}, propagation.Baggage{}))
		propagator := otel.GetTextMapPropagator()
		ctx := propagator.Extract(context.Background(), propagation.HeaderCarrier(r.Header))

		p := ddotel.NewTracerProvider()
		otel.SetTracerProvider(p)
		otelTracer := p.Tracer("")
		ctx, span := otelTracer.Start(ctx, "otel_extract_distant_call")
		defer span.End()

		req, _ := http.NewRequestWithContext(ctx, http.MethodGet, url, nil)
		if ddSpan, ok := tracer.SpanFromContext(ctx); ok {
			tracer.Inject(ddSpan.Context(), tracer.HTTPHeadersCarrier(req.Header))
		}
		propagator.Inject(ctx, propagation.HeaderCarrier(req.Header))

		res, err := http.DefaultClient.Do(req)
		if err != nil {
			logrus.Fatalln("client.Do", err)
		}
		defer res.Body.Close()

		requestHeaders := make(map[string]string, len(req.Header))
		for key, values := range req.Header {
			requestHeaders[strings.ToLower(key)] = strings.Join(values, ",")
		}

		responseHeaders := make(map[string]string, len(res.Header))
		for key, values := range res.Header {
			responseHeaders[key] = strings.Join(values, ",")
		}

		jsonResponse, err := json.Marshal(struct {
			URL             string            `json:"url"`
			StatusCode      int               `json:"status_code"`
			RequestHeaders  map[string]string `json:"request_headers"`
			ResponseHeaders map[string]string `json:"response_headers"`
		}{URL: url, StatusCode: res.StatusCode, RequestHeaders: requestHeaders, ResponseHeaders: responseHeaders})
		if err != nil {
			logrus.Fatalln(err)
		}
		w.Header().Set("Content-Type", "application/json")
		w.Write(jsonResponse)
	})

	mux.HandleFunc("/headers/", headers)
	mux.HandleFunc("/headers", headers)

	identify := func(w http.ResponseWriter, r *http.Request) {
		if span, ok := tracer.SpanFromContext(r.Context()); ok {
			tracer.SetUser(
				span, "usr.id", tracer.WithUserEmail("usr.email"),
				tracer.WithUserName("usr.name"), tracer.WithUserSessionID("usr.session_id"),
				tracer.WithUserRole("usr.role"), tracer.WithUserScope("usr.scope"),
			)
		}
		w.Write([]byte("Hello, identify!"))
	}
	mux.HandleFunc("/identify/", identify)
	mux.HandleFunc("/identify", identify)
	mux.HandleFunc("/identify-propagate", func(w http.ResponseWriter, r *http.Request) {
		if span, ok := tracer.SpanFromContext(r.Context()); ok {
			tracer.SetUser(span, "usr.id", tracer.WithPropagation())
		}
		w.Write([]byte("Hello, identify-propagate!"))
	})

	mux.HandleFunc("/user_login_success_event", func(w http.ResponseWriter, r *http.Request) {
		uquery := r.URL.Query()
		uid := "system_tests_user"
		if q := uquery.Get("event_user_id"); q != "" {
			uid = q
		}
		appsec.TrackUserLoginSuccessEvent(r.Context(), uid, map[string]string{"metadata0": "value0", "metadata1": "value1"})
	})

	mux.HandleFunc("/user_login_success_event_v2", func(w http.ResponseWriter, r *http.Request) {
		var data struct {
			Login    string            `json:"login"`
			UserID   string            `json:"user_id"`
			Metadata map[string]string `json:"metadata"`
		}
		if err := json.NewDecoder(r.Body).Decode(&data); err != nil {
			logrus.Println("error decoding request body for", r.URL, ":", err)
			w.WriteHeader(http.StatusBadRequest)
			w.Write([]byte(err.Error()))
			return
		}

		appsec.TrackUserLoginSuccess(r.Context(), data.Login, data.UserID, data.Metadata)
	})

	mux.HandleFunc("/user_login_failure_event", func(w http.ResponseWriter, r *http.Request) {
		uquery := r.URL.Query()
		uid := "system_tests_user"
		if q := uquery.Get("event_user_id"); q != "" {
			uid = q
		}
		exists := true
		if q := uquery.Get("event_user_exists"); q != "" {
			parsed, err := strconv.ParseBool(q)
			if err != nil {
				exists = parsed
			}
		}
		appsec.TrackUserLoginFailureEvent(r.Context(), uid, exists, map[string]string{"metadata0": "value0", "metadata1": "value1"})
	})

	mux.HandleFunc("/user_login_failure_event_v2", func(w http.ResponseWriter, r *http.Request) {
		var data struct {
			Login    string            `json:"login"`
			Exists   string            `json:"exists"`
			Metadata map[string]string `json:"metadata"`
		}
		if err := json.NewDecoder(r.Body).Decode(&data); err != nil {
			logrus.Println("error decoding request body for ", r.URL, ":", err)
			w.WriteHeader(http.StatusBadRequest)
			w.Write([]byte(err.Error()))
			return
		}

		exists, err := strconv.ParseBool(data.Exists)
		if err != nil {
			logrus.Printf("error parsing exists value %q: %v\n", data.Exists, err)
			w.WriteHeader(http.StatusBadRequest)
			w.Write([]byte(err.Error()))
			return
		}

		appsec.TrackUserLoginFailure(r.Context(), data.Login, exists, data.Metadata)
	})

	mux.HandleFunc("/custom_event", func(w http.ResponseWriter, r *http.Request) {
		uquery := r.URL.Query()
		name := "system_tests_event"
		if q := uquery.Get("event_name"); q != "" {
			name = q
		}
		appsec.TrackCustomEvent(r.Context(), name, map[string]string{"metadata0": "value0", "metadata1": "value1"})
	})

	mux.HandleFunc("/e2e_single_span", func(w http.ResponseWriter, r *http.Request) {
		parentName := r.URL.Query().Get("parentName")
		childName := r.URL.Query().Get("childName")

		tags := []tracer.StartSpanOption{}

		// We need to propagate the user agent header to retain the mapping between the system-tests/weblog request id
		// and the traces/spans that will be generated below, so that we can reference to them in our tests.
		// See https://github.com/DataDog/system-tests/blob/2d6ae4d5bf87d55855afd36abf36ee710e7d8b3c/utils/interfaces/_core.py#L156
		userAgent := r.UserAgent()
		tags = append(tags, tracer.Tag("http.useragent", userAgent))

		if r.URL.Query().Get("shouldIndex") == "1" {
			tags = append(tags, common.ForceSpanIndexingTags()...)
		}

		// Make a fresh root span!
		duration, _ := time.ParseDuration("10s")
		parentSpan, parentCtx := tracer.StartSpanFromContext(context.Background(), parentName, tags...)
		childSpan, _ := tracer.StartSpanFromContext(parentCtx, childName, tags...)
		childSpan.Finish(tracer.FinishTime(time.Now().Add(duration)))
		parentSpan.Finish(tracer.FinishTime(time.Now().Add(duration * 2)))

		w.Write([]byte("OK"))
	})

	mux.HandleFunc("/read_file", func(w http.ResponseWriter, r *http.Request) {
		path := r.URL.Query().Get("file")
		content, err := os.ReadFile(path)

		if err != nil {
			logrus.Fatalln(err)
			w.WriteHeader(500)
			return
		}
		w.Write([]byte(content))
	})

	mux.HandleFunc("/session/new", func(w http.ResponseWriter, r *http.Request) {
		sessionID := strconv.Itoa(rand.Int())
		w.Header().Add("Set-Cookie", "session="+sessionID+"; Path=/; Max-Age=3600; Secure; HttpOnly")
	})

	mux.HandleFunc("/session/user", func(w http.ResponseWriter, r *http.Request) {
		user := r.URL.Query().Get("sdk_user")
		cookie, err := r.Cookie("session")
		if err != nil {
			w.WriteHeader(500)
			w.Write([]byte("missing session cookie"))
		}
		appsec.TrackUserLoginSuccessEvent(r.Context(), user, map[string]string{}, tracer.WithUserSessionID(cookie.Value))
	})

	mux.HandleFunc("/log/library", func(w http.ResponseWriter, r *http.Request) {
		msg := r.URL.Query().Get("msg")
		if msg == "" {
			msg = "msg"
		}
		ctx := r.Context()
		switch r.URL.Query().Get("level") {
		case "warn":
			logrus.WithContext(ctx).Warn(msg)
		case "error":
			logrus.WithContext(ctx).Error(msg)
		case "debug":
			logrus.WithContext(ctx).Debug(msg)
		default:
			logrus.WithContext(ctx).Info(msg)
		}
		w.WriteHeader(200)
		w.Write([]byte("ok"))
	})

	mux.HandleFunc("/rasp/lfi", rasp.LFI)
	mux.HandleFunc("/rasp/multiple", rasp.LFIMultiple)
	mux.HandleFunc("/rasp/ssrf", rasp.SSRF)
	mux.HandleFunc("/rasp/sqli", rasp.SQLi)
	mux.HandleFunc("/rasp/cmdi", rasp.CMDI)

	mux.HandleFunc("/external_request", rasp.ExternalRequest)
	mux.HandleFunc("GET /external_request/redirect", rasp.ExternalRedirectRequest)
	mux.HandleFunc("/stub_dbm", dbm.StubDbmHandler)

	mux.HandleFunc("/*", func(w http.ResponseWriter, r *http.Request) {
		w.WriteHeader(http.StatusNotFound)
	})

	mux.HandleFunc("/", func(w http.ResponseWriter, r *http.Request) {
		w.Header().Set("Content-Type", "text/plain")
		w.Header().Set("Content-Length", "13")
		w.WriteHeader(http.StatusOK)
		w.Write([]byte("Hello world!\n"))
	})

	mux.HandleFunc("/requestdownstream", common.Requestdownstream)
	mux.HandleFunc("/returnheaders", common.Returnheaders)
	mux.HandleFunc("/grpc/call", grpc.CallHandler)
	mux.HandleFunc("/ffe", common.FFeEval())

	mux.HandleFunc("/inferred-proxy/span-creation", func(w http.ResponseWriter, r *http.Request) {
		statusCodeStr := r.URL.Query().Get("status_code")
		statusCode := 200
		if statusCodeStr != "" {
			var err error
			statusCode, err = strconv.Atoi(statusCodeStr)
			if err != nil {
				statusCode = 400 // Bad request if conversion fails
			}
		}

		// Log the request headers
		fmt.Println("Received an API Gateway request")
		for key, values := range r.Header {
			for _, value := range values {
				fmt.Printf("%s: %s\n", key, value)
			}
		}

		// Send the response
		w.WriteHeader(statusCode)
		w.Write([]byte("ok"))
	})

	// RFC-1125 normalized route endpoints (see docs/understand/weblogs/end-to-end_weblog.md).
	// chi has no optional parameters, so optional parts are declared as separate routes.
	for _, route := range []string{
		"/api_security/multi-params-in-segment/{id}.{format}",
		"/api_security/three-params/{a}-{b}-{c}",
		"/api_security/optional-params/{id}",
		"/api_security/optional-params/{id}.{format}",
		"/api_security/static-text/user-{id}",
		"/api_security/version/v{version}/items",
		"/api_security/files/{name}.json",
		"/api_security/optional-segment/{id}",
		"/api_security/optional-segment/{id}/{tab}",
		"/api_security/catch-all/*",
		"/api_security/search",
		"/api_security/search.{format}",
		"/api_security/optional-chain",
		"/api_security/optional-chain/{x}",
		"/api_security/optional-chain/{x}/{y}",
		"/api_security/encoded/café",
		"/api_security/param-names/{user-id}/{user_id}",
		"/api_security/drafts",
		"/api_security/drafts/preview",
	} {
		mux.HandleFunc(route, func(w http.ResponseWriter, r *http.Request) {
			w.Write([]byte("ok"))
		})
	}

	var d DebuggerController
	mux.HandleFunc("/debugger/log", d.logProbe)
	mux.HandleFunc("/debugger/mix", d.mixProbe)
	mux.HandleFunc("/debugger/expression", d.expression)
	mux.HandleFunc("/debugger/budgets/{count}", func(w http.ResponseWriter, r *http.Request) {
		loops, _ := strconv.Atoi(chi.RouteContext(r.Context()).URLParam("count"))
		d.budgets(w, r, loops)
	})
	mux.HandleFunc("/debugger/correlation", d.correlation)
	mux.HandleFunc("/debugger/correlation/loop/{count}", func(w http.ResponseWriter, r *http.Request) {
		loops, _ := strconv.Atoi(chi.RouteContext(r.Context()).URLParam("count"))
		d.correlationLoop(w, r, loops)
	})

	srv := &http.Server{
		Addr:    ":7777",
		Handler: mux,
	}

	common.InitDatadog()
	go grpc.ListenAndServe()
	go func() {
		if err := srv.ListenAndServe(); !errors.Is(err, http.ErrServerClosed) {
			logrus.Fatal(err)
		}
	}()

	c := make(chan os.Signal, 1)
	signal.Notify(c, syscall.SIGTERM)
	<-c

	ctx, cancel := context.WithTimeout(context.Background(), 10*time.Second)
	defer cancel()
	if err := srv.Shutdown(ctx); err != nil {
		logrus.Fatalf("HTTP shutdown error: %v", err)
	}
}

func headers(w http.ResponseWriter, r *http.Request) {
	//Data used for header content is irrelevant here, only header presence is checked
	w.Header().Set("Content-Type", "text/plain")
	w.Header().Set("Content-Length", "15")
	w.Header().Set("Content-Language", "en-US")
	w.Write([]byte("Hello, headers!"))
}
