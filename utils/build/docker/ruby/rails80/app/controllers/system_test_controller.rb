require 'json'
require_relative '../../lib/grpc_weblog'

require 'datadog/kit/appsec/events'
require 'bunny'
require 'rdkafka'

class SystemTestController < ApplicationController
  skip_before_action :verify_authenticity_token

  def root
    render plain: "Hello world!\n"
  end

  def waf
    render plain: 'Hello, world!'
  end

  def handle_path_params
    render plain: 'Hello, world!'
  end

  def generate_spans
    begin
      repeats = Integer(request.params['repeats'] || 0)
      garbage = Integer(request.params['garbage'] || 0)
    rescue ArgumentError
      render plain: 'bad request', status: 400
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
    response.set_header('Content-Type', 'text/plain')
    response.set_header('Content-Length', '15')
    response.set_header('Content-Language', 'en-US')

    render plain: 'Hello, headers!'
  end

  def identify
    trace = Datadog::Tracing.active_trace
    trace.set_tag('usr.id', 'usr.id')
    trace.set_tag('usr.name', 'usr.name')
    trace.set_tag('usr.email', 'usr.email')
    trace.set_tag('usr.session_id', 'usr.session_id')
    trace.set_tag('usr.role', 'usr.role')
    trace.set_tag('usr.scope', 'usr.scope')

    render plain: 'Hello, world!'
  end

  def status
    render plain: "Ok", status: params[:code]
  end

  def read_file
    render plain: File.read(params[:file])
  end

  def thread_context_sharing
    span = Datadog::Tracing.active_span
    return render plain: 'No active span', status: :internal_server_error if span.nil?

    File.write(params.fetch(:path), 'system-tests thread context sharing')

    render json: { trace_id: span.trace_id.to_s, span_id: span.id.to_s }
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
      "url": url,
      "status_code": response.code.to_i,
      "request_headers": request.each_header.to_h,
      "response_headers": response.each_header.to_h,
    }

    render json: result
  end

  def tag_value
    event_value = params[:tag_value]
    status_code = params[:status_code]

    headers = request.query_string.split('&').map {|e | e.split('=')} || []
    headers.each do |key, value|
      response.headers[key] = value
    end

    if request.method == "POST" && event_value.include?('payload_in_response_body')
      render json: { payload: request.POST }
      return
    end

    trace = Datadog::Tracing.active_trace
    trace.set_tag("appsec.events.system_tests_appsec_event.value", event_value)

    render plain: 'Value tagged', status: status_code
  end

  def users
    user_id = request.params["user"]

    Datadog::Kit::Identity.set_user(id: user_id)

    render plain: 'Hello, user!'
  end

  def kafka_produce
    config = {
      :"bootstrap.servers" => "kafka:9092",
      :"client.id" => "system-tests-client-producer",
      :"group.id" => "system-tests-group",
    }
    topic = request.params["topic"]
    custom_headers = request.params["headers"].present? ? JSON.parse(request.params["headers"]) : nil
    producer = Rdkafka::Config.new(config).producer
    stop = false
    while stop == false
      delivery_handles = []
      begin
        Datadog::Tracing.trace('kafka_produce') do |span|
          produce_opts = {
            topic: topic,
            payload: "Hello, world!",
          }
          produce_opts[:headers] = custom_headers if custom_headers
          delivery_handles << producer.produce(**produce_opts)
          # This has to be done manually for now, because ruby does not add the topic
          # to the span at all
          span.set_tag("span.kind", "producer")
          span.set_tag("kafka.topic", topic)
          stop = true
        end
      rescue Rdkafka::BaseError
      end
      delivery_handles.each(&:wait)
    end
    producer.close

    render plain: "Done"
  end


  def kafka_consume
    topic = request.params["topic"]
    downstream_url = request.params["downstream_url"]
    config = {
      :"bootstrap.servers" => "kafka:9092",
      :"client.id" => "system-tests-client-consumer",
      :"group.id" => "system-tests-group-#{topic}",
      :"auto.offset.reset" => "earliest",
    }
    consumer = Rdkafka::Config.new(config).consumer
    consumer.subscribe(topic)
    result = nil
    begin
      consumer.each do |message|
        if not message.nil?
          raw_headers = {}
          (message.headers || {}).each do |k, v|
            raw_headers[k.to_s] = v.to_s unless v.nil?
          end
          result = { message: message.payload, headers: raw_headers }
          Datadog::Tracing.trace('kafka_consume') do |span|
            span.set_tag("span.kind", "consumer")
            span.set_tag("kafka.topic", topic)
            if downstream_url.present?
              uri = URI(downstream_url)
              ext_response = Net::HTTP.get_response(uri)
              result[:downstream_headers] = JSON.parse(ext_response.body)
            end
          end
          break
        end
      end
    rescue Exception => e
      puts "An error has occurred while consuming messages from Kafka: #{e}"
    ensure
      consumer.close
    end

    if result
      render json: JSON.generate(result), content_type: 'application/json'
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
    uri = URI('http://localhost:7777/returnheaders')
    ext_request = nil
    ext_response = nil

    Net::HTTP.start(uri.host, uri.port) do |http|
      ext_request = Net::HTTP::Get.new(uri)

      ext_response = http.request(ext_request)
    end

    render json: ext_response.body, content_type: 'application/json'
  end

  def grpc_call
    target = params[:target].presence || "localhost:#{GrpcWeblog::PORT}"
    result = GrpcWeblog.call(target: target, downstream_url: params[:downstream_url].presence)
    render json: result, content_type: 'application/json'
  end

  def return_headers
    request_headers = request.headers.each.to_h.select do |k, _v|
      k.start_with?('HTTP_') || k == 'CONTENT_TYPE' || k == 'CONTENT_LENGTH'
    end
    request_headers = request_headers.transform_keys do |k|
      k.sub(/^HTTP_/, '').split('_').map(&:capitalize).join('-')
    end
    render json: JSON.generate(request_headers), content_type: 'application/json'
  end

  def inferred_proxy_span_creation
    status_code = (params[:status_code] || 200).to_i
    render plain: 'ok', status: status_code
  end

  def handle_path_params
    render plain: 'OK'
  end
end
