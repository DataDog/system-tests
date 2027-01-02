Rails.application.routes.draw do
  # Define your application routes per the DSL in https://guides.rubyonrails.org/routing.html

  # Defines the root path route ("/")
  # root "articles#index"

  class ResourceRenamingRackApp
    def call(_env)
      [200, {'Content-Type' => 'text/plain'}, ['OK']]
    end
  end
  get '/resource_renaming/*path', to: ResourceRenamingRackApp.new

  get  '/' => 'system_test#root'
  post '/' => 'system_test#root'

  get '/healthcheck' => 'internal#healthcheck'
  get '/flush' => 'internal#flush'
  get '/spawn_child' => 'system_test#spawn_child'

  get  '/waf' => 'system_test#waf'
  post '/waf' => 'system_test#waf'
  get  '/waf/*other' => 'system_test#waf'
  post '/waf/*other' => 'system_test#waf'

  get '/kafka/produce' => 'system_test#kafka_produce'
  get '/kafka/consume' => 'system_test#kafka_consume'
  get '/rabbitmq/produce' => 'system_test#rabbitmq_produce'
  get '/rabbitmq/consume' => 'system_test#rabbitmq_consume'

  get '/params/:value' => 'system_test#handle_path_params'
  get '/spans' => 'system_test#generate_spans'
  get '/status' => 'system_test#status'
  get '/read_file' => 'system_test#read_file'
  get '/trace/manual_keep_drop' => 'system_test#trace_manual_keep_drop'
  get '/make_distant_call' => 'system_test#make_distant_call'
  get '/log/library' => 'system_test#log_library'

  get '/headers' => 'system_test#test_headers'
  get '/identify' => 'system_test#identify'

  get 'user_login_success_event' => 'business_logic_events#user_login_success_event'
  get 'user_login_failure_event' => 'business_logic_events#user_login_failure_event'
  get 'custom_event' => 'business_logic_events#custom_event'
  post 'user_login_success_event_v2' => 'business_logic_events#user_login_success_event_v2'
  post 'user_login_failure_event_v2' => 'business_logic_events#user_login_failure_event_v2'

  %i[get post].each do |request_method|
    send(request_method, '/tag_value/:tag_value/:status_code' => 'system_test#tag_value')
  end
  match '/tag_value/:tag_value/:status_code' => 'system_test#tag_value', via: :options
  get '/users' => 'system_test#users'

  devise_for :users, skip: :all
  devise_scope :user do
    get '/login' => 'login_events#create', format: false

    post '/login' => 'login_events#create', format: false
    post '/signup' => 'signup_events#create', format: false

    get 'session/new' => 'sessions#create'
  end

  get '/requestdownstream' => 'system_test#request_downstream'
  get '/returnheaders' => 'system_test#return_headers'
  get '/grpc/call' => 'system_test#grpc_call'

  get '/otel_drop_in_default_propagator_extract' => 'system_test#otel_drop_in_default_propagator_extract'
  get '/otel_drop_in_default_propagator_inject' => 'system_test#otel_drop_in_default_propagator_inject'
  get '/otel_drop_in_baggage_api_otel' => 'system_test#otel_drop_in_baggage_api_otel'
  get '/otel_drop_in_baggage_api_datadog' => 'system_test#otel_drop_in_baggage_api_datadog'
  get '/otel_drop_in_extract_and_make_distant_call' => 'system_test#otel_drop_in_extract_and_make_distant_call'

  get '/debugger/init' => 'debugger#init'
  get '/debugger/pii' => 'debugger#pii'
  get '/debugger/log' => 'debugger#log_probe'
  get '/debugger/metric/:id' => 'debugger#run_metric_probe'
  get '/debugger/mix/:string_arg/:int_arg' => 'debugger#mix_probe'
  get '/debugger/snapshot/limits' => 'debugger#snapshot_limits'
  get '/debugger/expression' => 'debugger#run_expression'
  %w(operators strings collections null exception).each do |sub|
    get "/debugger/expression/#{sub}" => "debugger#expression_#{sub}"
  end
  get '/debugger/budgets/:loops' => 'debugger#budgets'
  get '/debugger/correlation' => 'debugger#correlation'
  get '/debugger/correlation/loop/:loops' => 'debugger#correlation_loop'

  scope '/rasp' do
    get 'sqli' => 'rasp#sqli'
    get 'ssrf' => 'rasp#ssrf'

    post 'sqli' => 'rasp#sqli'
    post 'ssrf' => 'rasp#ssrf'
  end

  match '/external_request' => 'rasp#external_request', via: %i[get post put trace]
  get '/external_request/redirect' => 'rasp#external_request_redirect'

  get '/sample_rate_route/:i' => 'api_security#sample_rate_route'
  get '/api_security_sampling/:i' => 'api_security#sampling_by_path'
  get '/api_security/sampling/:status' => 'api_security#sampling_by_status'
  get '/api_security/multi-params-in-segment/:id.:format' => 'api_security#multi_params_in_segment'
  get '/api_security/optional-params/:id(.:format)' => 'api_security#optional_params'

  post '/ffe' => 'open_feature#evaluate'
  post '/ffe/start' => 'open_feature#start'
  post '/ffe/evaluate' => 'open_feature#evaluate'
  get '/ffe/provider-events' => 'open_feature#provider_events'

  post '/ai_guard/evaluate' => 'ai_guard#evaluate'

  get '/inferred-proxy/span-creation' => 'system_test#inferred_proxy_span_creation'
end
