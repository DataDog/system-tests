require "json"
require "bunny"
require_relative "../../lib/grpc_weblog"
require "kafka"
require "opentelemetry"

class SystemTestController < ApplicationController
  skip_before_action :verify_authenticity_token

  def root
    render plain: "Hello world!\n"
  end

  def spawn_child
    sleep_sec = params[:sleep]&.to_i
    crash = params[:crash].to_s.downcase
    fork_param = (params[:fork] || '').to_s.downcase
    if sleep_sec.nil? || sleep_sec.negative?
      render plain: 'sleep required', status: 400
      return
    end
    unless %w[true false].include?(crash)
      render plain: 'crash required (boolean)', status: 400
      return
    end
    unless %w[true false].include?(fork_param)
      render plain: 'fork required (boolean)', status: 400
      return
    end
    do_crash = crash == 'true'
    use_fork = fork_param == 'true'

    if use_fork
      pid = Process.fork do
        sleep(sleep_sec)
        do_crash ? Process.kill('SEGV', Process.pid) : exit(0)
      end
      Process.wait(pid)
      render plain: "Child process #{pid} exited"
    else
      pid = Process.spawn('ruby', '-e', "sleep(#{sleep_sec}); #{do_crash ? "Process.kill('SEGV', Process.pid)" : 'exit(0)'}")
      Process.wait(pid)
      render plain: "Child process #{pid} exited"
    end
  end

  def waf
    render plain: "Hello, world!"
  end

  def handle_path_params
    render plain: "Hello, world!"
  end

  def generate_spans
    begin
      repeats = Integer(request.params["repeats"] || 0)
      garbage = Integer(request.params["garbage"] || 0)
    rescue ArgumentError
      render plain: "bad request", status: 400
    else
      repeats.times do |i|
        Datadog::Tracing.trace('repeat-#{i}') do |span|
          garbage.times do |j|
            span.set_tag("garbage-#{j}", "#{j}")
          end
        end
      end
    end

    render plain: 'Generated #{repeats} spans with #{garbage} garbage tags'
  end

  def test_headers
    response.set_header("Content-Type", "text/plain")
    response.set_header("Content-Length", "15")
    response.set_header("Content-Language", "en-US")

    render plain: "Hello, headers!"
  end

  def identify
    trace = Datadog::Tracing.active_trace
    trace.set_tag("usr.id", "usr.id")
    trace.set_tag("usr.name", "usr.name")
    trace.set_tag("usr.email", "usr.email")
    trace.set_tag("usr.session_id", "usr.session_id")
    trace.set_tag("usr.role", "usr.role")
    trace.set_tag("usr.scope", "usr.scope")

    render plain: "Hello, world!"
  end

  def status
    render plain: "Ok", status: params[:code]
  end

  def read_file
    render plain: File.read(params[:file])
  end

  def trace_manual_keep_drop
    decision = params[:decision]
    return render plain: 'decision must be keep or drop', status: 400 unless %w[keep drop].include?(decision)

    trace = Datadog::Tracing.active_trace
    decision == 'keep' ? trace.keep! : trace.reject!

    # Call downstream so that tests can assert on the sampling decision that gets propagated
    url = 'http://localhost:7777/'
    uri = URI(url)
    request = nil
    response = nil

    Net::HTTP.start(uri.host, uri.port) do |http|
      request = Net::HTTP::Get.new(uri)

      response = http.request(request)
    end

    render json: {
      "url": url,
      "status_code": response.code.to_i,
      "request_headers": request.each_header.to_h,
      "response_headers": response.each_header.to_h,
    }
  end

  def make_distant_call
    url = params[:url]
    uri = URI(url)
    request = nil
    response = nil

    Net::HTTP.start(uri.host, uri.port) do |http|
      request = Net::HTTP::Get.new(uri)

      response = http.request(request)
    end

    result = {
      url: url,
      status_code: response.code.to_i,
      request_headers: request.each_header.to_h,
      response_headers: response.each_header.to_h
    }

    render json: result
  end

  def log_library
    message = params[:msg]
    Rails.logger.info(message)
    render plain: "OK"
  end

  def tag_value
    event_value = params[:tag_value]
    status_code = params[:status_code]

    headers = request.query_string.split("&").map { |e| e.split("=") } || []
    headers.each do |key, value|
      response.headers[key] = value
    end

    if request.method == "POST" && event_value.include?("payload_in_response_body")
      render json: {payload: request.POST}
      return
    end

    trace = Datadog::Tracing.active_trace
    trace.set_tag("appsec.events.system_tests_appsec_event.value", event_value)

    render plain: "Value tagged", status: status_code
  end

  def users
    user_id = request.params["user"]

    Datadog::Kit::Identity.set_user(id: user_id)

    render plain: "Hello, user!"
  end

  def kafka_produce
    kafka = Kafka.new(
      seed_brokers: ["kafka:9092"],
      client_id: "system-tests-client-producer"
    )
    producer = kafka.producer
    topic = request.params["topic"] || "DistributedTracing"
    custom_headers = request.params["headers"].present? ? JSON.parse(request.params["headers"]) : {}
    begin
      producer.produce(
        "Hello, world!",
        topic: topic,
        headers: custom_headers
      )
      producer.deliver_messages
      producer.shutdown
    rescue Exception => e
      puts "An error has occurred while consuming messages from Kafka: #{e}"
    end
    render plain: "Done"
  end

  def kafka_consume
    kafka = Kafka.new(
      seed_brokers: ["kafka:9092"],
      client_id: "system-tests-client-consumer",
      socket_timeout: 20
    )
    topic = request.params["topic"] || "DistributedTracing"
    downstream_url = request.params["downstream_url"]
    result = nil
    begin
      kafka.each_message(topic: topic) do |message|
        if !message.nil?
          puts "Received message: #{message.value}"
          raw_headers = {}
          (message.headers || {}).each do |k, v|
            raw_headers[k.to_s] = v.to_s unless v.nil?
          end
          result = { message: message.value, headers: raw_headers }
          if downstream_url.present?
            ext_response = Net::HTTP.get_response(URI(downstream_url))
            result[:downstream_headers] = JSON.parse(ext_response.body)
          end
          break
        end
      end
    rescue Exception => e
      puts "An error has occurred while consuming messages from Kafka: #{e}"
    end

    if result
      render json: JSON.generate(result), content_type: "application/json"
    else
      render plain: "Done", status: 500
    end
  end

  def rabbitmq_produce
    queue = request.params["queue"] || "DistributedTracingContextPropagation"
    exchange = request.params["exchange"] || "DistributedTracingContextPropagation"
    routing_key = request.params["routing_key"] || "DistributedTracingContextPropagationRoutingKey"
    custom_headers = request.params["headers"].present? ? JSON.parse(request.params["headers"]) : {}

    connection = Bunny.new("amqp://rabbitmq:5672")
    connection.start
    begin
      channel = connection.create_channel
      amqp_exchange = channel.direct(exchange, durable: true)
      channel.queue(queue, durable: true).bind(amqp_exchange, routing_key: routing_key)
      amqp_exchange.publish("Hello from Ruby RabbitMQ Context Propagation Test", routing_key: routing_key, headers: custom_headers)
    ensure
      connection.close
    end

    render json: JSON.generate({ result: "ok" }), content_type: "application/json"
  end

  def rabbitmq_consume
    queue = request.params["queue"] || "DistributedTracingContextPropagation"
    exchange = request.params["exchange"] || "DistributedTracingContextPropagation"
    routing_key = request.params["routing_key"] || "DistributedTracingContextPropagationRoutingKey"
    timeout = (request.params["timeout"] || 60).to_i
    downstream_url = request.params["downstream_url"]

    result = nil
    connection = Bunny.new("amqp://rabbitmq:5672")
    connection.start
    begin
      channel = connection.create_channel
      amqp_exchange = channel.direct(exchange, durable: true)
      amqp_queue = channel.queue(queue, durable: true).bind(amqp_exchange, routing_key: routing_key)
      deadline = Process.clock_gettime(Process::CLOCK_MONOTONIC) + timeout
      while result.nil? && Process.clock_gettime(Process::CLOCK_MONOTONIC) < deadline
        _delivery_info, properties, payload = amqp_queue.pop
        if payload.nil?
          sleep 0.1
          next
        end

        raw_headers = {}
        (properties.headers || {}).each do |k, v|
          raw_headers[k.to_s] = v.to_s unless v.nil?
        end
        result = { message: payload, headers: raw_headers }
        if downstream_url.present?
          ext_response = Net::HTTP.get_response(URI(downstream_url))
          result[:downstream_headers] = JSON.parse(ext_response.body)
        end
      end
    ensure
      connection.close
    end

    if result
      render json: JSON.generate(result), content_type: "application/json"
    else
      render json: JSON.generate({ error: "Message not received" }), content_type: "application/json", status: 400
    end
  end

  def request_downstream
    uri = URI("http://localhost:7777/returnheaders")
    ext_request = nil
    ext_response = nil

    Net::HTTP.start(uri.host, uri.port) do |http|
      ext_request = Net::HTTP::Get.new(uri)

      ext_response = http.request(ext_request)
    end

    render json: ext_response.body, content_type: "application/json"
  end

  def grpc_call
    target = params[:target].presence || "localhost:#{GrpcWeblog::PORT}"
    result = GrpcWeblog.call(target: target, downstream_url: params[:downstream_url].presence)
    render json: result, content_type: "application/json"
  end

  def return_headers
    request_headers = request.headers.each.to_h.select do |k, _v|
      k.start_with?("HTTP_") || k == "CONTENT_TYPE" || k == "CONTENT_LENGTH"
    end
    request_headers = request_headers.transform_keys do |k|
      k.sub(/^HTTP_/, "").split("_").map(&:capitalize).join("-")
    end
    render json: JSON.generate(request_headers), content_type: "application/json"
  end

  def otel_drop_in_default_propagator_extract
    # The extract operation succeeds with a custom OpenTelemetry propagator, but not with the default one.
    # To see this, uncomment the next line, and use that propagator to do the context extraction
    # propagator = OpenTelemetry::Context::Propagation::CompositeTextMapPropagator.compose_propagators([OpenTelemetry::Trace::Propagation::TraceContext.text_map_propagator, OpenTelemetry::Baggage::Propagation.text_map_propagator])
    context = OpenTelemetry.propagation.extract(request.headers.to_h)

    span_context = OpenTelemetry::Trace.current_span(context).context

    baggage = OpenTelemetry::Baggage.raw_entries
    baggage_str = ""
    baggage.each_pair do |key, value|
      baggage_str << value << ","
    end
    baggage_str.chop!

    result = {}
    result["trace_id"] = span_context.hex_trace_id.from(16).to_i(16)
    result["span_id"] = span_context.hex_span_id.to_i(16)
    result["tracestate"] = span_context.tracestate.to_s
    result["baggage"] = baggage_str

    render json: JSON.generate(result), content_type: "application/json"
  end

  def otel_drop_in_extract_and_make_distant_call
    url = params[:url]
    # Propagation#extract requires a Hash; requests' type ActionDispatch::Http::Headers lacks empty?
    context = OpenTelemetry.propagation.extract(request.headers.to_h)
    tracer = OpenTelemetry.tracer_provider.tracer("system-tests")
    span = tracer.start_span("otel_extract_distant_call", with_parent: context, kind: :server)
    result = {}
    OpenTelemetry::Trace.with_span(span) do
      uri = URI(url)
      req = nil
      res = nil
      Net::HTTP.start(uri.host, uri.port) do |http|
        req = Net::HTTP::Get.new(uri)
        res = http.request(req)
      end
      result = {
        url: url,
        status_code: res.code.to_i,
        request_headers: req.each_header.to_h,
        response_headers: res.each_header.to_h
      }
    end
    span.finish
    render json: result
  end

  def otel_drop_in_default_propagator_inject
    headers = {}
    OpenTelemetry.propagation.inject(headers)
    render json: JSON.generate(headers), content_type: "application/json"
  end

  def otel_drop_in_baggage_api_otel
    baggage_to_remove = request.params[:baggage_remove].split(",") || []
    baggage_to_set = request.params[:baggage_set].split(",").map { |item| item.split("=") } || []

    baggage_to_remove.each do |key|
      OpenTelemetry::Baggage.remove_value(key)
    end
    baggage_to_set.each do |key, value|
      OpenTelemetry::Baggage.set_value(key, value)
    end

    url = params[:url]
    uri = URI(url)
    request = nil
    response = nil

    Net::HTTP.start(uri.host, uri.port) do |http|
      request = Net::HTTP::Get.new(uri)

      response = http.request(request)
    end

    result = {
      url: url,
      status_code: response.code.to_i,
      request_headers: request.each_header.to_h,
      response_headers: response.each_header.to_h
    }

    render json: result
  end

  def otel_drop_in_baggage_api_datadog
    baggage_to_remove = request.params[:baggage_remove].split(",") || []
    baggage_to_set = request.params[:baggage_set].split(",").map { |item| item.split("=") } || []

    baggage_to_remove.each do |key|
      Datadog::Tracing.baggage.delete(key)
    end
    baggage_to_set.each do |key, value|
      Datadog::Tracing.baggage[key] = value
    end

    url = params[:url]
    uri = URI(url)
    request = nil
    response = nil

    Net::HTTP.start(uri.host, uri.port) do |http|
      request = Net::HTTP::Get.new(uri)

      response = http.request(request)
    end

    result = {
      url: url,
      status_code: response.code.to_i,
      request_headers: request.each_header.to_h,
      response_headers: response.each_header.to_h
    }

    render json: result
  end

  def handle_path_params
    render plain: "OK"
  end

  def inferred_proxy_span_creation
    status_code = (params[:status_code] || 200).to_i
    render plain: "ok", status: status_code
  end
end
