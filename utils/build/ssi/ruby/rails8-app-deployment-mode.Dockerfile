ARG BASE_IMAGE

FROM ${BASE_IMAGE}
WORKDIR /app

ENV RAILS_ENV="production"
ENV SECRET_KEY_BASE="1234567890abcdef"
ENV RAILS_LOG_TO_STDOUT="1"
ENV RAILS_SERVE_STATIC_FILES="1"

COPY lib-injection/build/docker/ruby/lib_injection_rails80_app/ .
RUN rm -vf .ruby-version
ENV HOME  /root
ENV RBENV_ROOT $HOME/.rbenv
ENV PATH $RBENV_ROOT/shims:$RBENV_ROOT/bin:$PATH
RUN set -eu; \
    ruby_minor="$(ruby -e 'print RUBY_VERSION.split(".").take(2).join(".")')"; \
    cp "gemfiles/ruby-${ruby_minor}.gemfile.lock" Gemfile.lock; \
    env DD_APM_INSTRUMENTATION_DEBUG=false bundle config set --local deployment true; \
    env DD_APM_INSTRUMENTATION_DEBUG=false bundle install; \
    rbenv rehash
EXPOSE 18080
CMD ["bin/rails", "server", "-b", "0.0.0.0", "-p", "18080"]
