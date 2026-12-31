require 'grpc'
require 'google/protobuf/struct_pb'
require 'json'
require 'net/http'
require 'socket'

module GrpcWeblog
  PORT = 7778

  # Time in seconds that start_server waits for the server to run.
  # @return [Integer]
  START_TIMEOUT_SECONDS = 10

  class Service
    include GRPC::GenericService

    self.marshal_class_method = :encode
    self.unmarshal_class_method = :decode
    self.service_name = 'weblog.Weblog'

    rpc :Unary, Google::Protobuf::Value, Google::Protobuf::Value
  end

  Stub = Service.rpc_stub_class

  class Handler < Service
    def unary(request, call)
      raw = request.string_value
      payload = parse_payload(raw)
      return Google::Protobuf::Value.new(string_value: "hello #{raw}") unless payload

      headers = {}
      call.metadata.each do |key, value|
        key = key.to_s.downcase
        next if key.end_with?('-bin')

        headers[key] = value.is_a?(Array) ? value.map(&:to_s) : [value.to_s]
      end

      result = { 'headers' => headers }
      downstream_url = payload['downstream_url']
      if downstream_url && !downstream_url.empty?
        uri = URI(downstream_url)
        response = Net::HTTP.start(uri.host, uri.port, open_timeout: 10, read_timeout: 10) { |http| http.get(uri.request_uri) }
        result['downstream_headers'] = JSON.parse(response.body)
      end

      Google::Protobuf::Value.new(string_value: JSON.generate(result))
    end

    private

    def parse_payload(raw)
      return nil unless raw.start_with?('{')

      payload = JSON.parse(raw)
      payload if payload.is_a?(Hash) && payload['action'] == 'context_propagation'
    rescue JSON::ParserError
      nil
    end
  end

  def self.start_server
    return @server if @server

    server = GRPC::RpcServer.new(pool_size: 4)
    server.add_http2_port("0.0.0.0:#{PORT}", :this_port_is_insecure)
    server.handle(Handler)
    thread = Thread.new { server.run }
    unless server.wait_till_running(START_TIMEOUT_SECONDS)
      raise "gRPC weblog server did not start within #{START_TIMEOUT_SECONDS} seconds"
    end
    at_exit do
      server.stop
      thread.join(5)
    end
    @server = server
  end

  # Checks whether a process on this host accepts TCP connections on the gRPC
  # weblog port.
  # @return [Boolean]
  def self.server_listening?
    TCPSocket.new('127.0.0.1', PORT).close
    true
  rescue Errno::ECONNREFUSED
    false
  end

  def self.call(target:, downstream_url: nil)
    payload = { 'action' => 'context_propagation' }
    payload['downstream_url'] = downstream_url if downstream_url

    stub = Stub.new(target, :this_channel_is_insecure, channel_args: { 'grpc.enable_http_proxy' => 0 })
    request = Google::Protobuf::Value.new(string_value: JSON.generate(payload))
    stub.unary(request, deadline: Time.now + 10).string_value
  end
end
