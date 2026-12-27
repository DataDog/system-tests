# This file is used by Rack-based servers to start the application.

require_relative "config/environment"
require_relative "lib/grpc_weblog"
require_relative "config/puma_preload"

# Under preload, a Puma worker starts the server after the fork.
GrpcWeblog.start_server unless SystemTestsPumaPreload::ENABLED

run Rails.application
Rails.application.load_server
