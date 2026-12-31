# frozen_string_literal: true

require 'open_feature/sdk'
require 'datadog/open_feature/provider'

# Records the provider lifecycle events of this process for GET /ffe/provider-events.
module OpenFeatureProviderEvents
  EVENTS = %w[PROVIDER_READY PROVIDER_ERROR PROVIDER_STALE].freeze

  @mutex = Mutex.new
  @events = []

  def self.record(type, details)
    message = details[:message] if details.is_a?(Hash)
    @mutex.synchronize { @events << {type: type, message: message} }
  end

  def self.all
    @mutex.synchronize { @events.dup }
  end
end

OpenFeature::SDK.configure do |config|
  OpenFeatureProviderEvents::EVENTS.each do |type|
    config.add_handler(
      OpenFeature::SDK::ProviderEvent.const_get(type),
      ->(details) { OpenFeatureProviderEvents.record(type, details) }
    )
  end
  config.set_provider(Datadog::OpenFeature::Provider.new)
end
