require_relative "../../lib/grpc_weblog"

class InternalController < ApplicationController
  skip_before_action :verify_authenticity_token

  # Responds with the tracer library name and version once the gRPC weblog
  # server accepts connections, and with status 503 until then.
  #
  # Under preload, the first Puma worker starts the gRPC server from an
  # on_worker_boot hook, while the other workers already serve HTTP. Puma logs
  # and discards an exception raised by the hook, so a failed gRPC start leaves
  # the weblog serving HTTP.
  def healthcheck
    unless GrpcWeblog.server_listening?
      render plain: "Cannot connect to the gRPC weblog server on port #{GrpcWeblog::PORT}",
        status: :service_unavailable
      return
    end

    gemspec = Gem.loaded_specs['datadog'] || Gem.loaded_specs['ddtrace']
    version = gemspec.version.to_s

    render json: {status: 'ok', library: {name: 'ruby', version: version}}
  end

  def flush
    # NOTE: If anything needs to be flushed here before the test suite ends,
    #       this is the place to do it.
    #       See https://github.com/DataDog/system-tests/blob/64539d1d19d14e0ab040d8e4a01562da1531b7d5/docs/internals/flushing.md
    if telemetry = Datadog.send(:components)&.telemetry
      if worker = telemetry.instance_variable_get(:@worker)
        # NOTE: We are flushing telemetry metrics manually.
        if metrics_manager = worker.instance_variable_get(:@metrics_manager)
          metric_events = metrics_manager.flush!
          worker.send(:flush_events, metric_events) if metric_events.any?
        end

        # HACK: In the current implementation there is no way to force the flushing.
        #       Instead we are giving us a fraction of time after setting `loop_wait_time`
        #       and just wait till all penging messages are flushed.
        #
        # NOTE: Be aware that system-tests doesn't like slow responses, so change that
        #       value carefully.
        worker.loop_wait_time = 0
        sleep 0.2
      end
    end

    # NOTE: We don't expose directly flushing in the OpenFeature component as it
    #       has no use now. But this might change, but for now we are going to
    #       flush manually knowing some internals.
    if open_feature = Datadog.send(:components)&.open_feature
      worker = open_feature.instance_variable_get(:@worker)
      worker.send(:send_events, *worker.dequeue)
    end

    # Flush OTel metrics
    begin
      if defined?(::OpenTelemetry)
        meter_provider = ::OpenTelemetry.meter_provider
        meter_provider.force_flush if meter_provider.respond_to?(:force_flush)
      end
    rescue => e
      Rails.logger.error("Failed to flush OTel metrics: #{e.class}: #{e}\n#{e.backtrace.join("\n")}")
      raise
    end

    render plain: 'OK'
  end
end
