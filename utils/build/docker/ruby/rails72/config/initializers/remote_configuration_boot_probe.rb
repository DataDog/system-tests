# frozen_string_literal: true

# Reports whether Remote Configuration already polls when boot ends. This hook runs after the
# datadog railtie's, so after Rails configures the library again.
Rails.application.config.after_initialize do
  remote = Datadog::Core::Remote.active_remote
  state = if remote.nil?
    'unavailable'
  else
    remote.started? ? 'true' : 'false'
  end
  $stdout.puts "SYSTEM_TESTS_RC_STARTED_AT_BOOT=#{state}"
  $stdout.flush
end
