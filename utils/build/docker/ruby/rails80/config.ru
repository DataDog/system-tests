# This file is used by Rack-based servers to start the application.

require_relative "config/environment"
require_relative "lib/grpc_weblog"

GrpcWeblog.start_server

run Rails.application
Rails.application.load_server
