# Build stages of the parametric test client: pulled from MCR once here, so that parametric shards
# pull it from the system-tests mirror instead of mcr.microsoft.com.
FROM mcr.microsoft.com/dotnet/sdk:8.0

# Opt-out of .NET SDK CLI telemetry
ENV DOTNET_CLI_TELEMETRY_OPTOUT=1
