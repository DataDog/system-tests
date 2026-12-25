package main

import (
	"context"
	"encoding/json"
	"errors"
	"fmt"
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

	"github.com/gin-gonic/gin"
	"github.com/sirupsen/logrus"

	gintrace "github.com/DataDog/dd-trace-go/contrib/gin-gonic/gin/v2"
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

	r := gin.New()
	r.Use(gintrace.Middleware("weblog"))

	r.Any("/", func(ctx *gin.Context) {
		ctx.Writer.Header().Set("Content-Type", "text/plain")
		ctx.Writer.Header().Set("Content-Length", "13")
		ctx.Writer.WriteHeader(http.StatusOK)
		ctx.Writer.Write([]byte("Hello world!\n"))
	})
	r.Any("/stats-unique", func(ctx *gin.Context) {
		if c := ctx.Request.URL.Query().Get("code"); c != "" {
			if code, err := strconv.Atoi(c); err == nil {
				ctx.Writer.WriteHeader(code)
				return
			}
		}
		ctx.Writer.WriteHeader(http.StatusOK)
	})

	r.GET("/healthcheck", func(ctx *gin.Context) {
		healthCheck, err := common.GetHealtchCheck()

		if err != nil {
			ctx.JSON(http.StatusInternalServerError, err)
		}

		ctx.JSON(http.StatusOK, healthCheck)
	})

	r.Any("/waf", func(ctx *gin.Context) {
		body, err := common.ParseBody(ctx.Request)
		if err == nil {
			appsec.MonitorParsedHTTPBody(ctx.Request.Context(), body)
		}
		ctx.Writer.Write([]byte("Hello, WAF!\n"))
	})
	r.Any("/users", func(ctx *gin.Context) {
		userId := ctx.Query("user")
		if appsec.SetUser(ctx.Request.Context(), ctx.Query("user")) != nil {
			return
		}
		ctx.Writer.Write([]byte("Hello, " + userId))
	})
	r.Any("/waf/*allpaths", func(ctx *gin.Context) {
		ctx.Writer.Write([]byte("Hello, WAF!\n"))
	})
	r.Any("/sample_rate_route/:i", func(ctx *gin.Context) {
		ctx.Writer.Write([]byte("OK"))
	})
	r.Any("/params/:myParam", func(ctx *gin.Context) {
		ctx.Writer.Write([]byte("OK"))
	})

	r.Any("/tag_value/:tag_value/:status_code", func(ctx *gin.Context) {
		tag := ctx.Param("tag_value")
		status, _ := strconv.Atoi(ctx.Param("status_code"))
		span, _ := tracer.SpanFromContext(ctx.Request.Context())
		span.SetTag("appsec.events.system_tests_appsec_event.value", tag)
		for key, values := range ctx.Request.URL.Query() {
			for _, value := range values {
				ctx.Writer.Header().Add(key, value)
			}
		}
		var bodyMap map[string]any
		switch {
		case ctx.Request.Header.Get("Content-Type") == "application/json":
			dec := json.NewDecoder(ctx.Request.Body)
			dec.UseNumber()
			if err := dec.Decode(&bodyMap); err != nil {
				logrus.Errorf("Error decoding request JSON body: %v", err)
				ctx.Error(err)
				return
			}
			appsec.MonitorParsedHTTPBody(ctx.Request.Context(), bodyMap)
		case ctx.Request.ParseForm() == nil:
			bodyMap = make(map[string]any, len(ctx.Request.PostForm))
			for key, value := range ctx.Request.PostForm {
				bodyMap[key] = value
			}
			appsec.MonitorParsedHTTPBody(ctx.Request.Context(), bodyMap)
		default:
			logrus.Warnf("Unsupported request content-type: %q", ctx.Request.Header.Get("Content-Type"))
		}

		if ctx.Request.Method == http.MethodPost && strings.HasPrefix(tag, "payload_in_response_body") {
			gintrace.JSON(ctx, status, map[string]any{"payload": bodyMap})
			return
		}

		ctx.Writer.WriteHeader(status)
		ctx.Writer.Write([]byte("Value tagged"))
	})

	r.Any("/status", func(ctx *gin.Context) {
		if c := ctx.Request.URL.Query().Get("code"); c != "" {
			if code, err := strconv.Atoi(c); err == nil {
				ctx.Writer.WriteHeader(code)
			}
		}
		ctx.Writer.Write([]byte("OK"))
	})

	r.Any("/trace/manual_keep_drop", ginHandleFunc(common.ManualKeepDrop))
	r.Any("/security/thread_context_sharing", ginHandleFunc(common.ThreadContextSharing))

	r.Any("/make_distant_call", func(ctx *gin.Context) {
		url := ctx.Request.URL.Query().Get("url")
		if url == "" {
			ctx.Writer.Write([]byte("OK"))
			return
		}

		client := httptrace.WrapClient(http.DefaultClient)
		req, _ := http.NewRequestWithContext(ctx.Request.Context(), http.MethodGet, url, nil)
		// Inject the current span's context into req.Header so headers are
		// visible after client.Do (the wrapped client injects into a cloned request).
		if span, ok := tracer.SpanFromContext(ctx.Request.Context()); ok {
			tracer.Inject(span.Context(), tracer.HTTPHeadersCarrier(req.Header))
		}
		res, err := client.Do(req)
		if err != nil {
			logrus.Fatalln(err)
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

		ctx.JSON(200, struct {
			URL             string            `json:"url"`
			StatusCode      int               `json:"status_code"`
			RequestHeaders  map[string]string `json:"request_headers"`
			ResponseHeaders map[string]string `json:"response_headers"`
		}{URL: url, StatusCode: res.StatusCode, RequestHeaders: requestHeaders, ResponseHeaders: responseHeaders})
	})

	r.Any("/otel_drop_in_extract_and_make_distant_call", func(ctx *gin.Context) {
		url := ctx.Request.URL.Query().Get("url")
		if url == "" {
			ctx.Writer.Write([]byte("OK"))
			return
		}

		// Extract the incoming trace context via the OTel propagation API and start a new span.
		// We intentionally use context.Background() instead of ctx.Request.Context(): that context
		// already carries the server span created by the HTTP middleware, which would cause the
		// dd-trace-go OTel bridge to parent otel_extract_distant_call to that span rather than
		// creating a fresh root with a span link (the expected restart behavior).
		otel.SetTextMapPropagator(propagation.NewCompositeTextMapPropagator(propagation.TraceContext{}, propagation.Baggage{}))
		propagator := otel.GetTextMapPropagator()
		gctx := propagator.Extract(context.Background(), propagation.HeaderCarrier(ctx.Request.Header))

		p := ddotel.NewTracerProvider()
		otel.SetTracerProvider(p)
		otelTracer := p.Tracer("")
		gctx, span := otelTracer.Start(gctx, "otel_extract_distant_call")
		defer span.End()

		req, _ := http.NewRequestWithContext(gctx, http.MethodGet, url, nil)
		if ddSpan, ok := tracer.SpanFromContext(gctx); ok {
			tracer.Inject(ddSpan.Context(), tracer.HTTPHeadersCarrier(req.Header))
		}
		propagator.Inject(gctx, propagation.HeaderCarrier(req.Header))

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

		ctx.JSON(200, struct {
			URL             string            `json:"url"`
			StatusCode      int               `json:"status_code"`
			RequestHeaders  map[string]string `json:"request_headers"`
			ResponseHeaders map[string]string `json:"response_headers"`
		}{URL: url, StatusCode: res.StatusCode, RequestHeaders: requestHeaders, ResponseHeaders: responseHeaders})
	})

	r.Any("/headers/", headers)
	r.Any("/headers", headers)

	identify := func(ctx *gin.Context) {
		if span, ok := tracer.SpanFromContext(ctx.Request.Context()); ok {
			tracer.SetUser(
				span, "usr.id", tracer.WithUserEmail("usr.email"),
				tracer.WithUserName("usr.name"), tracer.WithUserSessionID("usr.session_id"),
				tracer.WithUserRole("usr.role"), tracer.WithUserScope("usr.scope"),
			)
		}
		ctx.Writer.Write([]byte("Hello, identify!"))
	}
	r.Any("/identify/", identify)
	r.Any("/identify", identify)
	r.Any("/identify-propagate", func(ctx *gin.Context) {
		if span, ok := tracer.SpanFromContext(ctx.Request.Context()); ok {
			tracer.SetUser(span, "usr.id", tracer.WithPropagation())
		}
		ctx.Writer.Write([]byte("Hello, identify-propagate!"))
	})

	r.GET("/user_login_success_event", func(ctx *gin.Context) {
		uid := "system_tests_user"
		if q := ctx.Query("event_user_id"); q != "" {
			uid = q
		}
		appsec.TrackUserLoginSuccessEvent(ctx.Request.Context(), uid, map[string]string{"metadata0": "value0", "metadata1": "value1"})
	})

	r.POST("/user_login_success_event_v2", func(ctx *gin.Context) {
		var data struct {
			Login    string            `json:"login"`
			UserID   string            `json:"user_id"`
			Metadata map[string]string `json:"metadata"`
		}

		if err := ctx.BindJSON(&data); err != nil {
			logrus.Println("error decoding request body for", ctx.Request.URL, ":", err)

			ctx.Status(http.StatusBadRequest)
			ctx.Error(err)
			return
		}

		appsec.TrackUserLoginSuccess(ctx.Request.Context(), data.Login, data.UserID, data.Metadata)
	})

	r.GET("/user_login_failure_event", func(ctx *gin.Context) {
		uid := "system_tests_user"
		if q := ctx.Query("event_user_id"); q != "" {
			uid = q
		}
		exists := true
		if q := ctx.Query("event_user_exists"); q != "" {
			parsed, err := strconv.ParseBool(q)
			if err != nil {
				exists = parsed
			}
		}
		appsec.TrackUserLoginFailureEvent(ctx.Request.Context(), uid, exists, map[string]string{"metadata0": "value0", "metadata1": "value1"})
	})

	r.POST("/user_login_failure_event_v2", func(ctx *gin.Context) {
		var data struct {
			Login    string            `json:"login"`
			Exists   string            `json:"exists"`
			Metadata map[string]string `json:"metadata"`
		}
		if err := ctx.BindJSON(&data); err != nil {
			logrus.Println("error decoding request body for ", ctx.Request.URL, ":", err)
			ctx.Status(http.StatusBadRequest)
			ctx.Error(err)
			return
		}

		exists, err := strconv.ParseBool(data.Exists)
		if err != nil {
			logrus.Printf("error parsing exists value %q: %v\n", data.Exists, err)
			ctx.Status(http.StatusBadRequest)
			ctx.Error(err)
			return
		}

		appsec.TrackUserLoginFailure(ctx.Request.Context(), data.Login, exists, data.Metadata)
	})

	r.GET("/custom_event", func(ctx *gin.Context) {
		name := "system_tests_event"
		if q := ctx.Query("event_name"); q != "" {
			name = q
		}
		appsec.TrackCustomEvent(ctx.Request.Context(), name, map[string]string{"metadata0": "value0", "metadata1": "value1"})
	})

	r.GET("/read_file", func(ctx *gin.Context) {
		path := ctx.Query("file")
		content, err := os.ReadFile(path)

		if err != nil {
			logrus.Fatalln(err)
			ctx.Writer.WriteHeader(500)
		}
		ctx.Writer.Write(content)
	})

	r.GET("/session/new", func(ctx *gin.Context) {
		sessionID := strconv.Itoa(rand.Int())
		ctx.SetCookie("session", sessionID, 3600, "/", "", false, true)
	})

	r.GET("/session/user", func(ctx *gin.Context) {
		user := ctx.Query("sdk_user")
		cookie, err := ctx.Request.Cookie("session")
		if err != nil {
			ctx.Writer.WriteHeader(500)
		}
		appsec.TrackUserLoginSuccessEvent(ctx.Request.Context(), user, map[string]string{}, tracer.WithUserSessionID(cookie.Value))
	})

	r.GET("/inferred-proxy/span-creation", func(ctx *gin.Context) {
		statusCodeStr := ctx.Query("status_code")
		statusCode := 200
		if statusCodeStr != "" {
			var err error
			statusCode, err = strconv.Atoi(statusCodeStr)
			if err != nil {
				statusCode = 400
			}
		}

		// Log the request headers
		fmt.Println("Received an API Gateway request")
		for key, values := range ctx.Request.Header {
			for _, value := range values {
				fmt.Printf("%s: %s\n", key, value)
			}
		}

		// Send the response
		ctx.Writer.WriteHeader(statusCode)
		ctx.Writer.Write([]byte("ok"))
	})

	r.GET("/log/library", func(ctx *gin.Context) {
		msg := ctx.Query("msg")
		if msg == "" {
			msg = "msg"
		}
		reqCtx := ctx.Request.Context()
		switch ctx.Query("level") {
		case "warn":
			logrus.WithContext(reqCtx).Warn(msg)
		case "error":
			logrus.WithContext(reqCtx).Error(msg)
		case "debug":
			logrus.WithContext(reqCtx).Debug(msg)
		default:
			logrus.WithContext(reqCtx).Info(msg)
		}
		ctx.Writer.Write([]byte("OK"))
	})

	r.Any("/rasp/lfi", ginHandleFunc(rasp.LFI))
	r.Any("/rasp/multiple", ginHandleFunc(rasp.LFIMultiple))
	r.Any("/rasp/ssrf", ginHandleFunc(rasp.SSRF))
	r.Any("/rasp/sqli", ginHandleFunc(rasp.SQLi))
	r.Any("/rasp/cmdi", ginHandleFunc(rasp.CMDI))

	r.Any("/external_request", ginHandleFunc(rasp.ExternalRequest))
	r.GET("/external_request/redirect", ginHandleFunc(rasp.ExternalRedirectRequest))
	r.Any("/stub_dbm", ginHandleFunc(dbm.StubDbmHandler))

	r.Any("/requestdownstream", ginHandleFunc(common.Requestdownstream))
	r.Any("/returnheaders", ginHandleFunc(common.Returnheaders))
	r.Any("/grpc/call", ginHandleFunc(grpc.CallHandler))
	r.Any("/ffe", ginHandleFunc(common.FFeEval()))

	// RFC-1125 normalized route endpoints (see docs/understand/weblogs/end-to-end_weblog.md).
	// gin allows one parameter per segment, named up to the next "/", and has no optional
	// parameters: optional parts are separate routes, and multi-param segments and static
	// text after a parameter are not declared.
	for _, route := range []string{
		"/api_security/optional-params/:id",
		"/api_security/static-text/user-:id",
		"/api_security/version/v:version/items",
		"/api_security/optional-segment/:id",
		"/api_security/optional-segment/:id/:tab",
		"/api_security/catch-all/*path",
		"/api_security/search",
		"/api_security/search.:format",
		"/api_security/optional-chain",
		"/api_security/optional-chain/:x",
		"/api_security/optional-chain/:x/:y",
		"/api_security/encoded/café",
		"/api_security/param-names/:user-id/:user_id",
		"/api_security/drafts",
		"/api_security/drafts/preview",
	} {
		r.Any(route, func(ctx *gin.Context) {
			ctx.String(http.StatusOK, "ok")
		})
	}

	var d DebuggerController
	r.Any("/debugger/log", ginHandleFunc(d.logProbe))
	r.Any("/debugger/mix", ginHandleFunc(d.mixProbe))
	r.Any("/debugger/expression", ginHandleFunc(d.expression))
	r.Any("/debugger/budgets/:count", func(ctx *gin.Context) {
		loops, _ := strconv.Atoi(ctx.Param("count"))
		d.budgets(ctx.Writer, ctx.Request, loops)
	})
	r.Any("/debugger/correlation", ginHandleFunc(d.correlation))
	r.Any("/debugger/correlation/loop/:count", func(ctx *gin.Context) {
		loops, _ := strconv.Atoi(ctx.Param("count"))
		d.correlationLoop(ctx.Writer, ctx.Request, loops)
	})

	srv := &http.Server{
		Addr:    ":7777",
		Handler: r,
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

func ginHandleFunc(handlerFunc http.HandlerFunc) gin.HandlerFunc {
	return func(ctx *gin.Context) {
		handlerFunc(ctx.Writer, ctx.Request)
	}
}

func headers(ctx *gin.Context) {
	//Data used for header content is irrelevant here, only header presence is checked
	ctx.Writer.Header().Set("content-type", "text/plain")
	ctx.Writer.Header().Set("content-length", "15")
	ctx.Writer.Header().Set("content-language", "en-US")
	ctx.Writer.Write([]byte("Hello, headers!"))
}
