#!/bin/bash
set -u

url=""
method=GET
IFS='&' read -ra params <<< "${QUERY_STRING:-}"
for param in "${params[@]}"; do
  case "$param" in
    url=*) url="${param#url=}" ;;
    method=*) method="${param#method=}" ;;
  esac
done
url="${url//+/ }"
url=$(printf '%b' "${url//%/\\x}")

if [[ ! $url =~ ^https?://[^[:space:]]+$ ]]; then
  printf 'Status: 400\r\nContent-Type: text/plain\r\n\r\nurl must be an absolute http(s) URL\n'
  exit 0
fi

request_headers='{}'
curl_args=()
for var in $(compgen -v HTTP_); do
  case "$var" in
    HTTP_HOST | HTTP_CONNECTION) continue ;;
  esac
  name=$(tr 'A-Z_' 'a-z-' <<< "${var#HTTP_}")
  value="${!var}"
  curl_args+=(-H "$name: $value")
  request_headers=$(jq -c --arg k "$name" --arg v "$value" '. + {($k): $v}' <<< "$request_headers")
done

response_headers_file=$(mktemp)
trap 'rm -f "$response_headers_file"' EXIT

if ! status_code=$(curl -s -o /dev/null -D "$response_headers_file" -w '%{http_code}' --max-time 10 -X "$method" "${curl_args[@]}" -- "$url"); then
  printf 'Status: 502\r\nContent-Type: text/plain\r\n\r\ncall to %s failed\n' "$url"
  exit 0
fi

response_headers=$(jq -R -s -c '
  split("\r\n")
  | map(select(test("^[^:]+:")) | capture("^(?<k>[^:]+):\\s*(?<v>.*)$") | {(.k): .v})
  | add // {}' < "$response_headers_file")

printf 'Content-Type: application/json\r\n\r\n'
jq -n -c \
  --arg url "$url" \
  --argjson status_code "$status_code" \
  --argjson request_headers "$request_headers" \
  --argjson response_headers "$response_headers" \
  '{url: $url, status_code: $status_code, request_headers: $request_headers, response_headers: $response_headers}'
