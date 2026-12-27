# Puma preload setting of the weblog, read from SYSTEM_TESTS_PUMA_PRELOAD.
module SystemTestsPumaPreload
  # Whether Puma loads the application in its master process and then forks
  # the workers from it.
  # @return [Boolean]
  ENABLED = ENV["SYSTEM_TESTS_PUMA_PRELOAD"] == "true"
end
