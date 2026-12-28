# Docker Buildx bake file for dotnet base images.
#
# `context` is this directory: base image Dockerfiles only COPY files from here.

group "default" {
  targets = [
    "parametric-build",
    "parametric-runtime",
  ]
}

target "_common" {
  context = "."
}

target "parametric-build" {
  inherits   = ["_common"]
  dockerfile = "parametric-build.base.Dockerfile"
  tags       = ["datadog/system-tests:dotnet-parametric-build.base"]
}

target "parametric-runtime" {
  inherits   = ["_common"]
  dockerfile = "parametric-runtime.base.Dockerfile"
  tags       = ["datadog/system-tests:dotnet-parametric-runtime.base"]
}
