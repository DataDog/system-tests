# frozen_string_literal: true

class OpenFeatureController < ApplicationController
  skip_before_action :verify_authenticity_token

  def start
    OpenFeature::SDK.set_provider_and_wait(Datadog::OpenFeature::Provider.new)
    render json: {}
  rescue => e
    render json: {error: e.message}, status: :internal_server_error
  end

  def provider_events
    render json: {events: OpenFeatureProviderEvents.all}
  end

  def evaluate
    response.set_header('X-System-Tests-Runtime-Id', Datadog::Core::Environment::Identity.id)
    client = OpenFeature::SDK.build_client

    payload = JSON.parse(request.body.string)
    args = {
      flag: payload['flag'],
      variation_type: payload['variationType'],
      default_value: payload['defaultValue'],
      targeting_key: payload['targetingKey'],
      targeting_keys: payload['targetingKeys'],
      attributes: payload['attributes']
    }

    begin
      targeting_keys =
        if args[:targeting_keys].is_a?(Array) && !args[:targeting_keys].empty?
          args[:targeting_keys]
        else
          [args[:targeting_key]]
        end
      value = nil

      targeting_keys.each do |targeting_key|
        context = OpenFeature::SDK::EvaluationContext.new(
          targeting_key: targeting_key, **args[:attributes]
        )
        options = {
          flag_key: args[:flag], default_value: args[:default_value], evaluation_context: context
        }

        value =
          case args[:variation_type]
          when 'BOOLEAN'then client.fetch_boolean_value(**options)
          when 'STRING' then client.fetch_string_value(**options)
          when 'INTEGER' then client.fetch_integer_value(**options)
          when 'NUMERIC' then client.fetch_float_value(**options)
          when 'JSON' then client.fetch_object_value(**options)
          else 'FATAL_UNEXPECTED_VARIATION_TYPE'
          end
      end

      render json: {value: value, reason: 'DEFAULT', count: targeting_keys.length}
    rescue
      render json: {value: args[:default_value], reason: 'ERROR'}
    end
  end
end
