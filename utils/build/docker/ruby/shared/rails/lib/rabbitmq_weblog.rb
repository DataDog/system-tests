require 'bunny'
require 'json'
require 'net/http'

module RabbitmqWeblog
  URL = 'amqp://rabbitmq:5672'
  DEFAULT_QUEUE = 'DistributedTracingContextPropagation'
  DEFAULT_EXCHANGE = 'DistributedTracingContextPropagation'
  DEFAULT_ROUTING_KEY = 'DistributedTracingContextPropagationRoutingKey'

  module_function

  def produce(params)
    custom_headers = params['headers'].present? ? JSON.parse(params['headers']) : {}
    with_queue(params) do |amqp_exchange, _amqp_queue, routing_key|
      amqp_exchange.publish('Hello from Ruby RabbitMQ Context Propagation Test', routing_key: routing_key, headers: custom_headers)
    end
    [200, { result: 'ok' }]
  end

  def consume(params)
    timeout = (params['timeout'] || 60).to_i
    downstream_url = params['downstream_url']

    result = nil
    error = nil
    with_queue(params) do |_amqp_exchange, amqp_queue, _routing_key|
      finished = ::Queue.new
      consumer = nil

      timer = Thread.new do
        sleep timeout
        finished << :timeout
      end

      begin
        consumer = amqp_queue.subscribe do |_delivery_info, properties, payload|
          begin
            raw_headers = {}
            (properties.headers || {}).each do |k, v|
              raw_headers[k.to_s] = v.to_s unless v.nil?
            end
            result = { message: payload, headers: raw_headers }
            if downstream_url.present?
              ext_response = Net::HTTP.get_response(URI(downstream_url))
              unless ext_response.is_a?(Net::HTTPSuccess)
                raise "Downstream call to #{downstream_url} failed with status #{ext_response.code}"
              end
              result[:downstream_headers] = JSON.parse(ext_response.body)
            end
          rescue Exception => e
            error = e.message
          ensure
            finished << :done
          end
        end

        finished.pop
      ensure
        timer.kill
        begin
          consumer&.cancel
        rescue StandardError
          nil
        end
      end
    end

    if error
      [500, { error: error }]
    elsif result
      [200, result]
    else
      [400, { error: 'Message not received' }]
    end
  end

  def with_queue(params)
    queue = params['queue'] || DEFAULT_QUEUE
    exchange = params['exchange'] || DEFAULT_EXCHANGE
    routing_key = params['routing_key'] || DEFAULT_ROUTING_KEY

    connection = Bunny.new(URL)
    connection.start
    begin
      channel = connection.create_channel
      amqp_exchange = channel.direct(exchange, durable: true)
      amqp_queue = channel.queue(queue, durable: true).bind(amqp_exchange, routing_key: routing_key)
      yield amqp_exchange, amqp_queue, routing_key
    ensure
      connection.close
    end
  end
end
