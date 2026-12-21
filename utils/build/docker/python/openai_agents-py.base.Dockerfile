FROM python:3.11.16-slim

# install bin dependancies
RUN apt-get update && apt-get install -y curl

WORKDIR /app

# Everything openai-agents needs is pinned, so the framework image only adds openai-agents. These versions shape the
# recorded request bodies: mcp and pydantic generate the input schema of the MCP tool that the agent sends to OpenAI.
RUN python -m pip install fastapi==0.167.0 uvicorn==0.54.0 starlette==1.10.0 mcp==2.3.0 mcp-types==2.3.0 \
    openai==3.45.0 pydantic==2.14.4 pydantic-core==2.50.5 typing-inspection==0.4.5 annotated-types==0.8.0 \
    annotated-doc==0.0.7 typing-extensions==4.16.0 anyio==4.16.0 sniffio==1.3.1 httpx2==2.18.1 httpcore2==2.18.1 \
    h11==0.16.0 idna==3.22 certifi==2026.11.20 jiter==0.19.0 sse-starlette==3.7.1 python-multipart==0.0.34 \
    jsonschema==4.26.0 jsonschema-specifications==2025.9.1 referencing==0.37.0 rpds-py==2026.9.1 attrs==26.1.0 \
    PyJWT==2.15.1 cryptography==51.0.1 cffi==2.1.1 pycparser==3.12 opentelemetry-api==1.46.1 click==8.5.1 \
    griffelib==2.4.1 requests==2.34.2 urllib3==2.8.0 charset-normalizer==3.5.3 websockets==16.1.1 \
    truststore==0.10.5 packaging==26.3 py-spy==0.4.2
