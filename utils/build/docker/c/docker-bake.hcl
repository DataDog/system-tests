# Docker Buildx bake file for C base images.
#
# `context` is this directory: base image Dockerfiles only COPY files from here.

group "default" {
  targets = [
    "perl-mojolicious-packages",
    "perl-mojolicious-runtime",
  ]
}

target "_common" {
  context = "."
}

target "perl-mojolicious-packages" {
  inherits   = ["_common"]
  dockerfile = "perl-mojolicious-packages.base.Dockerfile"
  tags       = ["datadog/system-tests:perl-mojolicious-packages.base"]
}

target "perl-mojolicious-runtime" {
  inherits   = ["_common"]
  dockerfile = "perl-mojolicious-runtime.base.Dockerfile"
  tags       = ["datadog/system-tests:perl-mojolicious-runtime.base"]
}
