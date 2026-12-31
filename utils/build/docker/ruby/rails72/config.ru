# This file is used by Rack-based servers to start the application.

require_relative "config/environment"
require_relative "lib/grpc_weblog"
require_relative "config/system_tests_puma"

# Under preload, a Puma worker starts the server after the fork.
GrpcWeblog.start_server unless SystemTestsPuma::PRELOAD

run Rails.application
Rails.application.load_server
