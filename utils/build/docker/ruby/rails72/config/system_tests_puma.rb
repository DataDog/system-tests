# Puma process model of the weblog, read from SYSTEM_TESTS_PUMA_WORKERS and
# SYSTEM_TESTS_PUMA_PRELOAD.
module SystemTestsPuma
  workers_setting = ENV.fetch("SYSTEM_TESTS_PUMA_WORKERS", "")
  workers_setting = "1" if workers_setting.empty?
  unless workers_setting.match?(/\A[0-9]+\z/)
    raise ArgumentError,
      "SYSTEM_TESTS_PUMA_WORKERS must consist of decimal digits: #{workers_setting.inspect}"
  end

  # Number of workers that Puma forks. Zero runs Puma in single mode.
  # @return [Integer]
  WORKERS = Integer(workers_setting, 10)

  # Whether Puma loads the application in its master process and then forks
  # the workers from it.
  # @return [Boolean]
  PRELOAD = ENV["SYSTEM_TESTS_PUMA_PRELOAD"] == "true"

  # Puma ignores preload_app! in single mode and runs no on_worker_boot hook.
  if PRELOAD && WORKERS.zero?
    raise ArgumentError, "SYSTEM_TESTS_PUMA_PRELOAD requires at least one Puma worker"
  end
end
