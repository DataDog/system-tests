import logging
import os

from flask import Flask, request
from requests import post

from samcli.local.apigw.event_constructor import construct_v1_event, construct_v2_event_http
from samcli.local.apigw.local_apigw_service import LocalApigwService
from samcli.local.apigw.local_apigw_service import PathConverter

from alb import build_alb_event, parse_alb_lambda_output

logger = logging.getLogger()

PORT = 7777
BINARY_TYPES = ["application/octet-stream"]

RIE_HOST = os.environ.get("RIE_HOST", "lambda-weblog")
RIE_PORT = os.environ.get("RIE_PORT", "8080")
FUNCTION_NAME = os.environ.get("FUNCTION_NAME", "function")
RIE_URL = f"http://{RIE_HOST}:{RIE_PORT}/2015-03-31/functions/{FUNCTION_NAME}/invocations"

LAMBDA_EVENT_TYPE: str | None = os.environ.get("LAMBDA_EVENT_TYPE")

app = Flask(__name__)

app.config["PROVIDE_AUTOMATIC_OPTIONS"] = False


def build_v2_event(**kwargs: str) -> dict:
    """Build a payload format 2.0 event, used by HTTP APIs and function URLs.

    SAM only approximates the events AWS sends. The differences fixed here were found by comparing it
    with AWS Lambda sample events:
    - https://github.com/awsdocs/aws-lambda-developer-guide/blob/main/sample-apps/java-events/event.json
    - https://github.com/aws/aws-lambda-go/tree/main/lambdaurl/testdata
    """
    event = construct_v2_event_http(request, PORT, binary_types=BINARY_TYPES, **kwargs)
    event["requestContext"]["http"]["userAgent"] = request.user_agent.string

    # Header names are lowercase
    event["headers"] = {name.lower(): value for name, value in event["headers"].items()}

    # Cookies are listed as the client sent them: SAM decodes them and drops repeated names
    cookies = (cookie.strip() for cookie in request.headers.get("Cookie", "").split(";"))
    event["cookies"] = [cookie for cookie in cookies if cookie]

    # Only the query string is sent when empty
    return {name: value for name, value in event.items() if name == "rawQueryString" or value not in (None, "", [], {})}


def invoke_lambda_function_api_gateway_rest():
    """
    This function is used to invoke the Lambda function with the provided request.
    It constructs a v1 event from the Flask request and sends it to the RIE URL.
    """
    converted_event = construct_v1_event(
        request,
        PORT,
        binary_types=BINARY_TYPES,
        stage_name="Prod",
    )

    converted_event["requestContext"]["identity"]["userAgent"] = request.user_agent.string

    response = post(
        RIE_URL,
        json=converted_event,
        headers={"Content-Type": "application/json"},
    )

    (status_code, headers, body) = LocalApigwService._parse_v1_payload_format_lambda_output(
        response.content.decode("utf-8"),
        binary_types=BINARY_TYPES,
        flask_request=request,
        event_type="Api",
    )

    return app.response_class(response=body, status=status_code, headers=headers)


def invoke_lambda_function_api_gateway_http():
    """
    This function is used to invoke the Lambda function with the provided request.
    It constructs a v2 event http from the Flask request and sends it to the RIE URL.
    """

    path = PathConverter.convert_path_to_api_gateway(request.path)
    route_key = LocalApigwService._v2_route_key(request.method, path, is_default_route=False)
    converted_event = build_v2_event(route_key=route_key)
    # HTTP APIs only send cookies in the list, function URLs also keep the header
    converted_event["headers"].pop("cookie", None)

    response = post(
        RIE_URL,
        json=converted_event,
        headers={"Content-Type": "application/json"},
    )

    (status_code, headers, body) = LocalApigwService._parse_v2_payload_format_lambda_output(
        response.content.decode("utf-8"), binary_types=BINARY_TYPES, flask_request=request
    )

    return app.response_class(response=body, status=status_code, headers=headers)


def invoke_lambda_function_function_url_service():
    """
    This function is used to invoke the Lambda function with the provided request.
    It constructs from the Flask request a v2 event http as if it was serialized
    by the lambda function url service and sends it to the RIE endpoint.
    """
    converted_event = build_v2_event(stage_name="$default", route_key="$default")

    rc: dict[str, str] = converted_event["requestContext"]
    rc["domainName"] = "abcde.lambda-url.us-east-1.on.aws"
    rc["domainPrefix"] = "abcde"
    converted_event["headers"]["host"] = "abcde.lambda-url.us-east-1.on.aws"

    response = post(
        RIE_URL,
        json=converted_event,
        headers={"Content-Type": "application/json"},
    )

    (status_code, headers, body) = LocalApigwService._parse_v2_payload_format_lambda_output(
        response.content.decode("utf-8"), binary_types=BINARY_TYPES, flask_request=request
    )

    return app.response_class(response=body, status=status_code, headers=headers)


def invoke_lambda_function_application_load_balancer():
    """
    This function is used to invoke the Lambda function with the provided request.
    It constructs from the Flask request an ALB event payload and sends it to the RIE endpoint.
    """
    converted_event = build_alb_event(request, multi=False)

    response = post(
        RIE_URL,
        json=converted_event,
        headers={"Content-Type": "application/json"},
    )

    (status_code, headers, body) = parse_alb_lambda_output(response.content.decode(), multi=False)
    return app.response_class(response=body, status=status_code, headers=headers)


def invoke_lambda_function_application_load_balancer_multi_value_headers():
    """
    This function is used to invoke the Lambda function with the provided request.
    It constructs from the Flask request an ALB event payload with multi-value headers
    and multi-value query parameters before sending it to the RIE endpoint.
    """
    converted_event = build_alb_event(request, multi=True)

    response = post(
        RIE_URL,
        json=converted_event,
        headers={"Content-Type": "application/json"},
    )

    (status_code, headers, body) = parse_alb_lambda_output(response.content.decode(), multi=True)
    return app.response_class(response=body, status=status_code, headers=headers)


match LAMBDA_EVENT_TYPE:
    case "apigateway-rest":
        lambda_invoker = invoke_lambda_function_api_gateway_rest
    case "apigateway-http":
        lambda_invoker = invoke_lambda_function_api_gateway_http
    case "function-url":
        lambda_invoker = invoke_lambda_function_function_url_service
    case "application-load-balancer":
        lambda_invoker = invoke_lambda_function_application_load_balancer
    case "application-load-balancer-multi":
        lambda_invoker = invoke_lambda_function_application_load_balancer_multi_value_headers
    case _:
        logger.error(
            f"Unsupported Lambda event type: {LAMBDA_EVENT_TYPE}",
        )
        exit(1)

ROUTES = [
    ("/sca/vulnerable-call", ["GET"]),
    ("/sca/vulnerable-call-alt", ["GET"]),
    ("/", ["GET", "POST", "OPTIONS"]),
    ("/finger_print", ["GET"]),
    ("/headers", ["GET"]),
    ("/external_request", ["GET", "POST", "PUT", "TRACE"]),
    ("/params/<path>/", ["GET", "POST", "OPTIONS"]),
    ("/session/new", ["GET"]),
    ("/tag_value/<tag_value>/<status_code>", ["GET", "POST", "OPTIONS"]),
    ("/user_login_success_event", ["GET"]),
    ("/user_login_failure_event", ["GET"]),
    ("/user_login_success_event_v2", ["POST"]),
    ("/user_login_failure_event_v2", ["POST"]),
    ("/custom_event", ["GET"]),
    ("/custom_event_v2", ["POST"]),
    ("/users", ["GET"]),
    ("/waf", ["GET", "POST", "OPTIONS"]),
    ("/waf/", ["GET", "POST", "OPTIONS"]),
    ("/waf/<path>", ["GET", "POST", "OPTIONS"]),
    ("/.git", ["GET"]),
    ("/rasp/lfi", ["GET", "POST"]),
    ("/rasp/ssrf", ["GET", "POST"]),
    ("/rasp/sqli", ["GET", "POST"]),
    ("/rasp/cmdi", ["GET", "POST"]),
    ("/rasp/shi", ["GET", "POST"]),
]

for endpoint, methods in ROUTES:
    app.add_url_rule(
        endpoint,
        endpoint,
        lambda **kwargs: lambda_invoker(),
        methods=methods,
    )


@app.get("/healthcheck")
def healthcheck():
    return "Ok"
