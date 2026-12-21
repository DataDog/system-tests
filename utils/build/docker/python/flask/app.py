import os

if os.environ.get("UWSGI_ENABLED", "false") == "false":
    # Patch with gevent but not for uwsgi-poc
    import gevent  # noqa: E402
    from gevent import monkey  # noqa: E402

    monkey.patch_all(thread=True)  # noqa: E402


import contextlib
import base64
import http.client
import json
import logging
import os
import signal
import time
import random
import shlex
import subprocess
import sys
import threading
import urllib.request
from pathlib import Path

import boto3
import flask
from moto import mock_aws
import mock
import urllib3
import xmltodict
import yaml
import graphene


if os.environ.get("INCLUDE_POSTGRES", "true") == "true":
    import asyncpg
    import psycopg2

if os.environ.get("INCLUDE_MYSQL", "true") == "true":
    import aiomysql
    import mysql
    import MySQLdb
    import pymysql

from loguru import logger as log

from flask import Flask
from flask import Response
from flask import jsonify
from flask import redirect
from flask import render_template_string
from flask import request
from flask import request as flask_request
from flask_login import LoginManager
from flask_login import login_user

from iast import weak_cipher
from iast import weak_cipher_secure_algorithm
from iast import weak_hash
from iast import weak_hash_duplicates
from iast import weak_hash_multiple
from iast import weak_hash_secure_algorithm
import openai
import requests
import stripe
import opentelemetry.baggage
import opentelemetry.context
import opentelemetry.propagate
import opentelemetry.trace


if os.environ.get("INCLUDE_SQLSERVER", "true") == "true":
    from integrations.db.mssql import executeMssqlOperation
if os.environ.get("INCLUDE_MYSQL", "true") == "true":
    from integrations.db.mysqldb import executeMysqlOperation
if os.environ.get("INCLUDE_POSTGRES", "true") == "true":
    from integrations.db.postgres import executePostgresOperation
from integrations.messaging.aws.kinesis import kinesis_consume
from integrations.messaging.aws.kinesis import kinesis_produce
from integrations.messaging.aws.sns import sns_consume
from integrations.messaging.aws.sns import sns_produce
from integrations.messaging.aws.sqs import sqs_consume
from integrations.messaging.aws.sqs import sqs_produce


if os.environ.get("INCLUDE_KAFKA", "true") == "true":
    from integrations.messaging.kafka import kafka_consume
    from integrations.messaging.kafka import kafka_produce
if os.environ.get("INCLUDE_RABBITMQ", "true") == "true":
    from integrations.messaging.rabbitmq import rabbitmq_consume
    from integrations.messaging.rabbitmq import rabbitmq_produce

import ddtrace

# This mimics a scenario where a user has one config setting set in multiple sources
# so that config chaining data is sent
if os.environ.get("CONFIG_CHAINING_TEST", "").lower() == "true":
    from ddtrace import config

    config._logs_injection = True

from ddtrace.appsec import trace_utils as appsec_trace_utils
from ddtrace.constants import MANUAL_DROP_KEY
from ddtrace.constants import MANUAL_KEEP_KEY
from ddtrace.internal import telemetry
from ddtrace.internal.datastreams import data_streams_processor
from ddtrace.internal.datastreams.processor import DsmPathwayCodec
from ddtrace.data_streams import set_consume_checkpoint
from ddtrace.data_streams import set_produce_checkpoint

from debugger.debugger_controller import debugger_blueprint
from exception_replay_controller import exception_replay_blueprint
from openfeature import api
from ddtrace.openfeature import DataDogProvider
from openfeature.evaluation_context import EvaluationContext

api.set_provider(DataDogProvider())
openfeature_client = api.get_client()


try:
    from ddtrace.trace import tracer
except ImportError:
    from ddtrace import tracer

# Patch kombu and urllib3 since they are not patched automatically
ddtrace.patch_all(kombu=True, urllib3=True, grpc=True)

_GRPC_CALL_FN = None
if os.environ.get("UWSGI_ENABLED", "false") == "false":
    try:
        from integrations.grpc_service import call_grpc as _GRPC_CALL_FN
        from integrations.grpc_service import start_grpc_server

        start_grpc_server()
    except ImportError:
        pass

try:
    from ddtrace.contrib.trace_utils import set_user
except ImportError:
    set_user = lambda *args, **kwargs: None


# Configure loguru logger
log.remove()
# Sink for unstructured logs
log.add(
    sys.stdout,
    format="{level}:{name}:{message}",
    level="INFO",
    serialize=False,
    filter=lambda record: not record["extra"].get("structured"),
)
# Sink for structured logs
log.add(
    sys.stdout,
    level="INFO",
    serialize=True,
    filter=lambda record: record["extra"].get("structured"),
)


POSTGRES_CONFIG = dict(
    host="postgres",
    port="5433",
    user="system_tests_user",
    password="system_tests",
    dbname="system_tests_dbname",
)
ASYNCPG_CONFIG = dict(POSTGRES_CONFIG)
ASYNCPG_CONFIG["database"] = ASYNCPG_CONFIG["dbname"]  # asyncpg uses 'database' instead of 'dbname'
del ASYNCPG_CONFIG["dbname"]

MYSQL_CONFIG = dict(
    host="mysqldb",
    port=3306,
    user="mysqldb",
    password="mysqldb",
    database="mysql_dbname",
)
AIOMYSQL_CONFIG = dict(MYSQL_CONFIG)
AIOMYSQL_CONFIG["db"] = AIOMYSQL_CONFIG["database"]
del AIOMYSQL_CONFIG["database"]

MARIADB_CONFIG = dict(AIOMYSQL_CONFIG)
MARIADB_CONFIG["collation"] = "utf8mb4_unicode_520_ci"


def main():
    app = Flask(__name__)
    app.secret_key = "SECRET_FOR_TEST"
    app.config["SESSION_TYPE"] = "memcached"
    app.register_blueprint(debugger_blueprint)
    app.register_blueprint(exception_replay_blueprint)
    return app


app = main()
login_manager = LoginManager()
login_manager.login_view = "login"
login_manager.init_app(app)
DB_AUTH = set()


@login_manager.user_loader
def load_user(user_id):
    return User.get(user_id)


class User:
    def __init__(self, uid, login, passwd, email):
        self.uid, self.login, self.passwd, self.email = uid, login, passwd, email

    def get_id(self):
        return self.uid

    @property
    def is_anonymous(self):
        return False

    @property
    def is_active(self):
        return True

    @property
    def is_authenticated(self):
        return self.uid in DB_AUTH

    @staticmethod
    def check(name, passwd):
        if name in DB_USER:
            return passwd == DB_USER[name].passwd, DB_USER[name]
        return False, None

    @staticmethod
    def get(uid):
        for user in DB_USER.values():
            if uid == user.uid:
                return user


DB_USER = {
    "test": User("social-security-id", "test", "1234", "testuser@ddog.com"),
    "testuuid": User("591dc126-8431-4d0f-9509-b23318d3dce4", "testuuid", "1234", "testuseruuid@ddog.com"),
}

tracer.trace("init.service").finish()

# Configure Stripe client for testing
stripe.api_key = "sk_FAKE"
stripe.api_base = "http://internal_server:8089"


def reset_dsm_context():
    # force reset DSM context for global tracer and global DSM processor
    try:
        del tracer.data_streams_processor._current_context.value
    except AttributeError:
        pass
    try:
        from ddtrace.internal.datastreams import data_streams_processor

        del data_streams_processor()._current_context.value
    except AttributeError:
        pass


def flush_dsm_checkpoints():
    # force flush stats to ensure they're available to agent after test setup is complete
    tracer.data_streams_processor.periodic()
    data_streams_processor().periodic()


def check_and_create_users_table():
    postgres_db = psycopg2.connect(**POSTGRES_CONFIG)
    cur = postgres_db.cursor()

    # Check if 'users' exists
    cur.execute(
        """
        SELECT EXISTS (
            SELECT FROM information_schema.tables
            WHERE table_name = 'users'
        );
    """
    )
    table_exists = cur.fetchone()[0]

    if not table_exists:
        cur.execute(
            """
            CREATE TABLE users (
                id VARCHAR(255) PRIMARY KEY,
                username VARCHAR(255),
                email VARCHAR(255),
                password VARCHAR(255)
            );
        """
        )
        postgres_db.commit()

        users_data = [
            ("1", "john_doe", "john@example.com", "hashed_password_1"),
            ("2", "jane_doe", "jane@example.com", "hashed_password_2"),
            ("3", "bob_smith", "bob@example.com", "hashed_password_3"),
        ]

        cur.executemany(
            "INSERT INTO users (id, username, email, password) VALUES (%s, %s, %s, %s) ON CONFLICT (id) DO NOTHING;",
            users_data,
        )
        postgres_db.commit()

        cur.close()
        postgres_db.close()


@app.route("/")
def hello_world():
    return "Hello, World!\\n"


@app.route("/healthcheck")
def healthcheck():
    return {
        "status": "ok",
        "library": {
            "name": "python",
            "version": ddtrace.__version__,
        },
    }


@app.route("/spawn_child")
def spawn_child():
    """Spawn child via fork or exec. Params: sleep, crash, fork. Used for telemetry session ID header tests."""
    sleep_arg = request.args.get("sleep", type=int)
    crash_arg = request.args.get("crash", "").lower()
    fork_arg = (request.args.get("fork") or "").lower()
    if sleep_arg is None:
        return "sleep required", 400
    if crash_arg not in ("true", "false"):
        return "crash required (boolean)", 400
    if fork_arg not in ("true", "false"):
        return "fork required (boolean)", 400
    crash = crash_arg == "true"
    use_fork = fork_arg == "true"

    if use_fork:
        pid = os.fork()
        if pid > 0:
            _, status = os.waitpid(pid, 0)
            return f"Child process {pid} exited with status {status}"
        time.sleep(sleep_arg)
        if crash:
            os.kill(os.getpid(), signal.SIGSEGV)
        sys.exit(0)

    # exec path: spawn subprocess
    proc = subprocess.run(
        [
            sys.executable,
            "-c",
            f"import time, sys, os, signal; time.sleep({sleep_arg}); os.kill(os.getpid(), signal.SIGSEGV) if {crash} else sys.exit(0)",
        ],
        timeout=sleep_arg + 5,
    )
    return f"Child process exited with status {proc.returncode}"


@app.route("/sample_rate_route/<i>")
def sample_rate(i):
    return "OK"


@app.route("/api_security_sampling/<i>")
def api_security_sampling(i):
    return "OK"


@app.route("/api_security/multi-params-in-segment/<string:id>.<string:format>")
def api_security_multi_params_in_segment(id: str, format: str) -> str:  # noqa: A002
    return "ok"


@app.route("/api_security/optional-params/<string:id>")
@app.route("/api_security/optional-params/<string:id>.<string:format>")
def api_security_optional_params(id: str, format: str = "") -> str:  # noqa: A002
    return "ok"


@app.route(
    "/api_security/sampling/<int:status_code>",
    methods=["GET"],
)
def api_security_sampling_status(*args, **kwargs):
    return Response("Hello!", status=kwargs["status_code"])


_TRACK_CUSTOM_APPSEC_EVENT_NAME = "system_tests_appsec_event"


@app.route("/waf", methods=["GET", "POST", "OPTIONS"])
@app.route("/waf/", methods=["GET", "POST", "OPTIONS"])
@app.route("/waf/<path:url>", methods=["GET", "POST", "OPTIONS"])
@app.route("/params/<path>", methods=["GET", "POST", "OPTIONS"])
@app.route("/tag_value/<string:tag_value>/<int:status_code>", methods=["GET", "POST", "OPTIONS"])
def waf(*args, **kwargs):
    if "tag_value" in kwargs:
        appsec_trace_utils.track_custom_event(
            tracer,
            event_name=_TRACK_CUSTOM_APPSEC_EVENT_NAME,
            metadata={"value": kwargs["tag_value"]},
        )
        if kwargs["tag_value"].startswith("payload_in_response_body") and request.method == "POST":
            return jsonify({"payload": request.form}), kwargs["status_code"], flask_request.args

        return "Value tagged", kwargs["status_code"], flask_request.args
    return "Hello, World!\n"


### BEGIN EXPLOIT PREVENTION


def retrieve_arg(key: str):
    res = None
    if request.method == "GET":
        res = flask_request.args.get(key)
    elif request.method == "POST":
        try:
            res = (request.form or request.json or {}).get(key)
        except Exception as e:
            print(repr(e), file=sys.stderr)
        try:
            if res is None:
                res = xmltodict.parse(flask_request.data).get(key)
        except Exception as e:
            print(repr(e), file=sys.stderr)
            pass
    return res


@app.route("/rasp/lfi", methods=["GET", "POST"])
def rasp_lfi(*args, **kwargs):
    file = retrieve_arg("file")
    if file is None:
        return Response("missing file parameter", status=400)
    try:
        with open(file, "rb") as f_in:
            f_in.seek(0, os.SEEK_END)
            return f"{file} open with {f_in.tell()} bytes"
    except OSError as e:
        return f"{file} could not be open: {e!r}"


@app.route("/rasp/multiple", methods=["GET", "POST"])
def rasp_multiple(*args, **kwargs):
    file1 = retrieve_arg("file1")
    file2 = retrieve_arg("file2")
    if file1 is None or file2 is None:
        return Response("missing file1 or file2 parameter", status=400)
    lengths = []
    for file in [file1, file2, "../etc/passwd"]:
        try:
            with open(file, "rb") as f_in:
                f_in.seek(0, os.SEEK_END)
                lengths.append(f_in.tell())
        except Exception:
            lengths.append(0)
    return Response(f"files open with {lengths} bytes")


@app.route("/rasp/ssrf", methods=["GET", "POST"])
def rasp_ssrf(*args, **kwargs):
    domain = retrieve_arg("domain")
    if domain is None:
        return Response("missing domain parameter", status=400)
    try:
        with urllib.request.urlopen(f"http://{domain}", timeout=1) as url_in:
            return f"url http://{domain} open with {len(url_in.read())} bytes"
    except http.client.HTTPException as e:
        return f"url http://{domain} could not be open: {e!r}"


@app.route("/rasp/sqli", methods=["GET", "POST"])
def rasp_sqli(*args, **kwargs):
    user_id = retrieve_arg("user_id")
    if user_id is None:
        return "missing user_id parameter", 400
    try:
        import sqlite3

        DB = sqlite3.connect(":memory:")
        print(f"SELECT * FROM users WHERE id='{user_id}'")
        cursor = DB.execute(f"SELECT * FROM users WHERE id='{user_id}'")
        print(f"DB request with {len(list(cursor))} results")
        return f"DB request with {len(list(cursor))} results"
    except Exception as e:
        print(f"DB request failure: {e!r}", file=sys.stderr)
        return f"DB request failure: {e!r}", 201


@app.route("/rasp/shi", methods=["GET", "POST"])
def rasp_shi(*args, **kwargs):
    list_dir = retrieve_arg("list_dir")
    if list_dir is None:
        return "missing list_dir parameter", 400
    try:
        command = f"ls {list_dir}"
        res = os.system(command)
        return f"Shell command [{command}] with result: {res}", 200
    except Exception as e:
        print(f"Shell command failure: {e!r}", file=sys.stderr)
        return f"Shell command failure: {e!r}", 201


@app.route("/rasp/cmdi", methods=["GET", "POST"])
def rasp_cmdi(*args, **kwargs):
    cmd = None
    if request.method == "GET":
        cmd = flask_request.args.get("command")
    elif request.method == "POST":
        try:
            cmd = (request.form or request.json or {}).get("command")
        except Exception as e:
            print(repr(e), file=sys.stderr)
        try:
            if cmd is None:
                cmd = xmltodict.parse(flask_request.data).get("command").get("cmd")
        except Exception as e:
            print(repr(e), file=sys.stderr)
            pass

    if cmd is None:
        return "missing cmd parameter", 400
    try:
        res = subprocess.run(cmd, capture_output=True)
        return f"Exec command [{cmd}] with result: [{res.returncode}]: {res.stdout}", 200
    except Exception as e:
        return f"Exec command [{cmd}] yfailure: {e!r}", 201


### END EXPLOIT PREVENTION


@app.route("/graphql", methods=["GET", "POST"])
def graphql_error_spans(*args, **kwargs):
    from integrations.graphql import Query

    data = request.get_json()

    schema = graphene.Schema(query=Query)

    result = schema.execute(
        data["query"],
        variables=data.get("variables"),
        operation_name=data.get("operationName"),
    )

    if result.errors:
        return jsonify(format_error(result.errors)), 200

    return jsonify(result.to_dict())


def format_error(errors):
    formatted_errors = []
    for error in errors:
        formatted_errors.append(
            {
                "message": error.message,
                "extensions": error.extensions,
            }
        )
    return {"errors": formatted_errors}


@app.route("/add_event", methods=["GET", "POST"])
def add_event():
    span = tracer.current_root_span()
    assert span
    name = "span_event"
    attributes = {"string": "value", "int": 1}
    span._add_event(name=name, attributes=attributes)
    return {"message": "event added", "status_code": 200}


@app.route("/read_file", methods=["GET"])
def read_file():
    if "file" not in flask_request.args:
        return "Please provide a file parameter", 400

    filename = flask_request.args.get("file")

    with open(filename, "r") as f:
        return f.read()


@app.route("/headers")
def headers():
    resp = Response("OK")
    resp.headers["Content-Language"] = "en-US"
    return resp


@app.route("/status")
def status_code():
    code = flask_request.args.get("code", default=200, type=int)
    return Response("OK, probably", status=code)


@app.route("/stats-unique")
def stats_unique():
    code = flask_request.args.get("code", default=200, type=int)
    return Response("OK, probably", status=code)


@app.route("/trace/manual_keep_drop")
def trace_manual_keep_drop():
    decision = flask_request.args.get("decision")
    if decision not in ("keep", "drop"):
        return Response("decision must be keep or drop", status=400)

    span = tracer.current_span()
    span.set_tag(MANUAL_KEEP_KEY if decision == "keep" else MANUAL_DROP_KEY)

    # Call downstream so that tests can assert on the sampling decision that gets propagated
    url = "http://localhost:7777/"
    response = requests.get(url)

    return {
        "url": url,
        "status_code": response.status_code,
        "request_headers": dict(response.request.headers),
        "response_headers": dict(response.headers),
    }


@app.route("/security/thread_context_sharing")
def thread_context_sharing():
    path = flask_request.args["path"]

    # Exercise a greenlet switch in flask-poc. uds-flask remains the synchronous
    # baseline, while uwsgi-poc handles the request on one of its native threads.
    if os.environ.get("UWSGI_ENABLED", "false") == "false" and os.environ.get("UDS_WEBLOG", "0") != "1":
        gevent.sleep(0)

    span = tracer.current_span()
    if span is None:
        return Response(status=500)

    with Path(path).open("w") as f:
        f.write("system-tests thread context sharing")

    return {
        "trace_id": str(span.trace_id),
        "span_id": str(span.span_id),
    }


@app.route("/make_distant_call")
def make_distant_call():
    url = flask_request.args["url"]
    # The method is configurable so semantic-convention tests can drive a non-standard verb
    # through the client instrumentation. Matches the nodejs express weblog.
    method = flask_request.args.get("method", "GET")
    response = requests.request(method, url)

    result = {
        "url": url,
        "status_code": response.status_code,
        "request_headers": dict(response.request.headers),
        "response_headers": dict(response.headers),
    }

    return result


@app.route("/identify")
def identify():
    set_user(
        tracer,
        user_id="usr.id",
        email="usr.email",
        name="usr.name",
        session_id="usr.session_id",
        role="usr.role",
        scope="usr.scope",
    )
    return Response("OK")


@app.route("/identify-propagate")
def identify_propagate():
    set_user(
        tracer,
        user_id="usr.id",
        email="usr.email",
        name="usr.name",
        session_id="usr.session_id",
        role="usr.role",
        scope="usr.scope",
        propagate=True,
    )
    return Response("OK")


@app.route("/users")
def users():
    user = flask_request.args.get("user")
    set_user(
        tracer,
        user_id=user,
        email="usr.email",
        name="usr.name",
        session_id="usr.session_id",
        role="usr.role",
        scope="usr.scope",
    )
    return Response("OK")


MAGIC_SESSION_KEY = "random_session_id"


@app.route("/session/new")
def session_new():
    response = Response(MAGIC_SESSION_KEY)
    response.set_cookie("session_id", MAGIC_SESSION_KEY)
    return response


@app.route("/session/user")
def session_user():
    user = flask_request.args.get("sdk_user", "")
    if user and flask_request.cookies.get("session_id", "") == MAGIC_SESSION_KEY:
        appsec_trace_utils.track_user_login_success_event(tracer, user_id=user, session_id=f"session_{user}")
    return Response("OK")


@app.route("/stub_dbm")
async def stub_dbm():
    integration = flask_request.args.get("integration")
    operation = flask_request.args.get("operation", None)

    if integration == "psycopg":
        postgres_db = psycopg2.connect(**POSTGRES_CONFIG)
        cursor = postgres_db.cursor()
        return await db_execute_and_retrieve_comment(operation, cursor)

    elif integration == "asyncpg":
        conn = await asyncpg.connect(**ASYNCPG_CONFIG)

        orig = ddtrace.propagation._database_monitoring.set_argument_value

        def mock_func(args, kwargs, sql_pos, sql_kw, sql_with_dbm_tags):
            return orig(args, kwargs, sql_pos, sql_kw, sql_with_dbm_tags)

        with mock.patch(
            "ddtrace.propagation._database_monitoring.set_argument_value", side_effect=mock_func
        ) as patched:
            if operation == "execute":
                await conn.execute("SELECT version()")
                return get_dbm_comment(None, "execute", patched.call_args_list[0][0][4])
            elif operation == "executemany":
                await cursor.executemany("SELECT version()", [((),)])
                return get_dbm_comment(None, "executemany", patched.call_args_list[0][0][4])
        return Response(f"Cursor method is not supported: {operation}", 406)

    elif integration == "aiomysql":
        conn = await aiomysql.connect(**AIOMYSQL_CONFIG)
        cursor = await conn.cursor()
        return await db_execute_and_retrieve_comment(operation, cursor, is_async=True)

    elif integration == "mysql-connector":
        conn = mysql.connector.connect(**MARIADB_CONFIG)
        cursor = conn.cursor()
        return await db_execute_and_retrieve_comment(operation, cursor)

    elif integration == "mysqldb":
        conn = MySQLdb.Connect(
            **{
                "host": MYSQL_CONFIG["host"],
                "user": MYSQL_CONFIG["user"],
                "passwd": MYSQL_CONFIG["password"],
                "db": MYSQL_CONFIG["database"],
                "port": MYSQL_CONFIG["port"],
            }
        )
        cursor = conn.cursor()
        return await db_execute_and_retrieve_comment(operation, cursor)

    elif integration == "pymysql":
        conn = pymysql.connect(**AIOMYSQL_CONFIG)
        cursor = conn.cursor()
        return await db_execute_and_retrieve_comment(operation, cursor)
    return Response(f"Integration is not supported: {integration}", 406)


async def db_execute_and_retrieve_comment(operation, cursor, is_async=False):
    if not is_async:
        cursor.__wrapped__ = mock.Mock()
        if operation == "execute":
            cursor.execute("SELECT version()")
            return get_dbm_comment(cursor.__wrapped__, "execute")
        elif operation == "executemany":
            cursor.executemany("SELECT version()", [((),)])
            return get_dbm_comment(cursor.__wrapped__, "executemany")
    else:
        cursor.__wrapped__ = mock.AsyncMock()
        if operation == "execute":
            await cursor.execute("SELECT version()")
            return get_dbm_comment(cursor.__wrapped__, "execute")
        elif operation == "executemany":
            await cursor.executemany("SELECT version()", [((),)])
            return get_dbm_comment(cursor.__wrapped__, "executemany")


def get_dbm_comment(wrapped_instance, operation, wrapped_call_args=None):
    if wrapped_call_args is None:
        dbm_comment = getattr(wrapped_instance, operation).call_args.args[0]
    else:
        dbm_comment = wrapped_call_args

    # Store response in a json object
    response = {"status": "ok", "dbm_comment": dbm_comment}
    return Response(json.dumps(response))


@app.route("/dbm")
def dbm():
    integration = flask_request.args.get("integration")
    if integration == "psycopg":
        postgres_db = psycopg2.connect(**POSTGRES_CONFIG)
        cursor = postgres_db.cursor()
        operation = flask_request.args.get("operation")
        if operation == "execute":
            cursor.execute("SELECT version()")
            return Response("OK")
        elif operation == "executemany":
            cursor.executemany("SELECT version()", [((),)])
            return Response("OK")
        return Response(f"Cursor method is not supported: {operation}", 406)

    return Response(f"Integration is not supported: {integration}", 406)


@app.route("/kafka/produce")
def produce_kafka_message():
    """
    The goal of this endpoint is to trigger kafka producer calls
    """
    topic = flask_request.args.get("topic", "DistributedTracing")
    headers_raw = flask_request.args.get("headers")
    headers = json.loads(headers_raw) if headers_raw else None
    message = b"Distributed Tracing Test from Python for Kafka!"
    output = kafka_produce(topic, message, headers=headers)
    if "error" in output:
        return output, 400
    else:
        return output, 200


@app.route("/kafka/consume")
def consume_kafka_message():
    """
    The goal of this endpoint is to trigger kafka consumer calls
    """
    topic = flask_request.args.get("topic", "DistributedTracing")
    timeout = int(flask_request.args.get("timeout", 60))
    downstream_url = flask_request.args.get("downstream_url")
    output = kafka_consume(topic, f"apm_test_{topic}", timeout, downstream_url=downstream_url)
    if "error" in output:
        return output, 400
    else:
        return output, 200


@app.route("/sqs/produce")
def produce_sqs_message():
    queue = flask_request.args.get("queue", "DistributedTracing")
    message = flask_request.args.get("message", "Hello from Python SQS")

    output = sqs_produce(queue, message)
    if "error" in output:
        return output, 400
    else:
        return output, 200


@app.route("/sqs/consume")
def consume_sqs_message():
    queue = flask_request.args.get("queue", "DistributedTracing")
    timeout = int(flask_request.args.get("timeout", 60))
    message = flask_request.args.get("message", "Hello from Python SQS")

    output = sqs_consume(queue, message, timeout)
    if "error" in output:
        return output, 400
    else:
        return output, 200


@app.route("/sns/produce")
def produce_sns_message():
    queue = flask_request.args.get("queue", "DistributedTracing SNS")
    topic = flask_request.args.get("topic", "DistributedTracing SNS Topic")
    message = flask_request.args.get("message", "Hello from Python SNS -> SQS")

    output = sns_produce(queue, topic, message)
    if "error" in output:
        return output, 400
    else:
        return output, 200


@app.route("/sns/consume")
def consume_sns_message():
    queue = flask_request.args.get("queue", "DistributedTracing SNS")
    timeout = int(flask_request.args.get("timeout", 60))
    message = flask_request.args.get("message", "Hello from Python SNS -> SQS")

    output = sns_consume(queue, message, timeout)
    if "error" in output:
        return output, 400
    else:
        return output, 200


@app.route("/kinesis/produce")
def produce_kinesis_message():
    stream = flask_request.args.get("stream", "DistributedTracing")
    timeout = int(flask_request.args.get("timeout", 60))
    message = flask_request.args.get("message", "Hello from Python Producer: Kinesis Context Propagation Test")

    output = kinesis_produce(stream, message, "1", timeout)
    if "error" in output:
        return output, 400
    else:
        return output, 200


@app.route("/kinesis/consume")
def consume_kinesis_message():
    stream = flask_request.args.get("stream", "DistributedTracing")
    timeout = int(flask_request.args.get("timeout", 60))
    message = flask_request.args.get("message", "Hello from Python Producer: Kinesis Context Propagation Test")

    output = kinesis_consume(stream, message, timeout)
    if "error" in output:
        return output, 400
    else:
        return output, 200


@app.route("/rabbitmq/produce")
def produce_rabbitmq_message():
    reset_dsm_context()

    queue = flask_request.args.get("queue", "DistributedTracingContextPropagation")
    exchange = flask_request.args.get("exchange", "DistributedTracingContextPropagation")
    routing_key = flask_request.args.get("routing_key", "DistributedTracingContextPropagationRoutingKey")
    headers_raw = flask_request.args.get("headers")
    headers = json.loads(headers_raw) if headers_raw else None
    message = "Hello from Python RabbitMQ Context Propagation Test"
    output = rabbitmq_produce(queue, exchange, routing_key, message, headers=headers)
    if "error" in output:
        return output, 400
    else:
        return output, 200


@app.route("/rabbitmq/consume")
def consume_rabbitmq_message():
    queue = flask_request.args.get("queue", "DistributedTracingContextPropagation")
    exchange = flask_request.args.get("exchange", "DistributedTracingContextPropagation")
    routing_key = flask_request.args.get("routing_key", "DistributedTracingContextPropagationRoutingKey")
    timeout = int(flask_request.args.get("timeout", 60))
    downstream_url = flask_request.args.get("downstream_url")
    output = rabbitmq_consume(queue, exchange, routing_key, timeout, downstream_url=downstream_url)
    if "error" in output:
        return output, 400
    else:
        return output, 200


@app.route("/dsm")
def dsm():
    logging.basicConfig(
        format="%(asctime)s %(levelname)-8s %(message)s", level=logging.INFO, datefmt="%Y-%m-%d %H:%M:%S"
    )
    integration = flask_request.args.get("integration")
    queue = flask_request.args.get("queue")
    topic = flask_request.args.get("topic")
    stream = flask_request.args.get("stream")
    exchange = flask_request.args.get("exchange")
    routing_key = flask_request.args.get("routing_key")
    message = flask_request.args.get("message")

    logging.info(f"[DSM] Got request with integration: {integration}")

    # force reset DSM context for global tracer and global DSM processor
    reset_dsm_context()

    response = Response(f"Integration is not supported: {integration}", 406)

    if integration == "kafka":

        def delivery_report(err, msg):
            if err is not None:
                logging.info(f"[kafka] Message delivery failed: {err}")
            else:
                logging.info("[kafka] Message delivered to topic %s and partition %s", msg.topic(), msg.partition())

        produce_thread = threading.Thread(
            target=kafka_produce, args=(queue, b"Hello, Kafka from DSM python!", delivery_report)
        )
        consume_thread = threading.Thread(target=kafka_consume, args=(queue, "testgroup1"))
        produce_thread.start()
        consume_thread.start()
        produce_thread.join()
        consume_thread.join()
        logging.info("[kafka] Returning response")
        response = Response("ok")
    elif integration == "sqs":
        produce_thread = threading.Thread(target=sqs_produce, args=(queue, message))
        consume_thread = threading.Thread(target=sqs_consume, args=(queue, message))
        produce_thread.start()
        consume_thread.start()
        produce_thread.join()
        consume_thread.join()
        logging.info("[sqs] Returning response")
        response = Response("ok")
    elif integration == "rabbitmq":
        timeout = int(flask_request.args.get("timeout", 60))
        produce_thread = threading.Thread(
            target=rabbitmq_produce, args=(queue, exchange, routing_key, "Hello, RabbitMQ from DSM python!")
        )
        consume_thread = threading.Thread(target=rabbitmq_consume, args=(queue, exchange, routing_key, timeout))
        produce_thread.start()
        consume_thread.start()
        produce_thread.join()
        consume_thread.join()
        logging.info("[RabbitMQ] Returning response")
        response = Response("ok")
    elif integration == "sns":
        produce_thread = threading.Thread(target=sns_produce, args=(queue, topic, message))
        consume_thread = threading.Thread(target=sns_consume, args=(queue, message))
        produce_thread.start()
        consume_thread.start()
        produce_thread.join()
        consume_thread.join()
        logging.info("[SNS->SQS] Returning response")
        response = Response("ok")
    elif integration == "kinesis":
        timeout = int(flask_request.args.get("timeout", "60"))

        produce_thread = threading.Thread(target=kinesis_produce, args=(stream, message, "1", timeout))
        consume_thread = threading.Thread(target=kinesis_consume, args=(stream, message, timeout))
        produce_thread.start()
        consume_thread.start()
        produce_thread.join()
        consume_thread.join()
        logging.info("[Kinesis] Returning response")
        response = Response("ok")

    # force flush stats to ensure they're available to agent after test setup is complete
    tracer.data_streams_processor.periodic()
    data_streams_processor().periodic()
    return response


@app.route("/dsm/manual/produce")
def dsm_manual_checkpoint_produce():
    reset_dsm_context()
    typ = flask_request.args.get("type")
    target = flask_request.args.get("target")
    headers = {}

    def setter(k, v):
        headers[k] = v

    set_produce_checkpoint(typ, target, setter)
    flush_dsm_checkpoints()

    # headers = quote(headers)

    logging.info(f"[DSM Manual Produced with Thread] Injected Headers: {headers}")

    return Response("ok", headers=headers)


@app.route("/dsm/manual/produce_with_thread")
def dsm_manual_checkpoint_produce_with_thread():
    reset_dsm_context()

    def worker(typ, target, headers):
        def setter(k, v):
            headers[k] = v

        set_produce_checkpoint(typ, target, setter)

    typ = flask_request.args.get("type")
    target = flask_request.args.get("target")
    headers = {}

    # Start a new thread to run the worker function
    thread = threading.Thread(target=worker, args=(typ, target, headers))
    thread.start()
    thread.join()  # Wait for the thread to complete for this example
    flush_dsm_checkpoints()

    # headers = quote(headers)

    logging.info(f"[DSM Manual Produce with Thread] Injected Headers: {headers}")

    return Response("ok", headers=headers)


@app.route("/dsm/manual/consume")
def dsm_manual_checkpoint_consume():
    reset_dsm_context()

    typ = flask_request.args.get("type")
    source = flask_request.args.get("source")
    carrier = json.loads(flask_request.headers.get("_datadog"))
    logging.info(f"[DSM Manual Consume] Received Headers: {carrier}")

    def getter(k):
        return carrier[k]

    set_consume_checkpoint(typ, source, getter)
    flush_dsm_checkpoints()
    return Response("ok")


@app.route("/dsm/manual/consume_with_thread")
def dsm_manual_checkpoint_consume_with_thread():
    reset_dsm_context()

    def worker(typ, target, headers):
        logging.info(f"[DSM Manual Consume With Thread] Received Headers: {headers}")

        def getter(k):
            return headers[k]

        set_consume_checkpoint(typ, target, getter)

    typ = flask_request.args.get("type")
    source = flask_request.args.get("source")
    carrier = json.loads(flask_request.headers.get("_datadog"))

    # Start a new thread to run the worker function
    thread = threading.Thread(target=worker, args=(typ, source, carrier))
    thread.start()
    thread.join()  # Wait for the thread to complete for this example
    flush_dsm_checkpoints()

    return Response("ok")


@app.route("/dsm/inject")
def inject_dsm_context():
    topic = flask_request.args.get("topic")
    integration = flask_request.args.get("integration")
    headers = {}

    reset_dsm_context()

    ctx = data_streams_processor().set_checkpoint(["direction:out", "topic:" + topic, "type:" + integration])
    DsmPathwayCodec.encode(ctx, headers)

    return Response(json.dumps(headers))


@app.route("/dsm/extract")
def extract_dsm_context():
    topic = flask_request.args.get("topic")
    integration = flask_request.args.get("integration")
    ctx = flask_request.args.get("ctx")

    reset_dsm_context()

    ctx = DsmPathwayCodec.decode(json.loads(ctx), data_streams_processor())
    ctx.set_checkpoint(["direction:in", "topic:" + topic, "type:" + integration])

    return Response("ok")


@app.route("/iast/insecure_hashing/multiple_hash")
def view_weak_hash_multiple_hash():
    weak_hash_multiple()
    return Response("OK")


@app.route("/iast/insecure_hashing/test_secure_algorithm")
def view_weak_hash_secure_algorithm():
    result = weak_hash_secure_algorithm()
    return Response("OK")


@app.route("/iast/insecure_hashing/test_md5_algorithm")
def view_weak_hash_md5_algorithm():
    result = weak_hash()
    return Response("OK")


@app.route("/iast/insecure_hashing/deduplicate")
def view_weak_hash_deduplicate():
    weak_hash_duplicates()
    return Response("OK")


@app.route("/iast/insecure_cipher/test_insecure_algorithm")
def view_weak_cipher_insecure():
    weak_cipher()
    return Response("OK")


@app.route("/iast/insecure_cipher/test_secure_algorithm")
def view_weak_cipher_secure():
    weak_cipher_secure_algorithm()
    return Response("OK")


def _sink_point_sqli(table="users", id="1"):
    check_and_create_users_table()
    sql = f"SELECT * FROM {table} WHERE id = '" + id + "'"
    postgres_db = psycopg2.connect(**POSTGRES_CONFIG)
    cursor = postgres_db.cursor()
    try:
        cursor.execute(sql)
    except Exception:
        pass


def _sink_point_path_traversal(tainted_str="user"):
    try:
        m = open(tainted_str)
        _ = m.read()
    except Exception:
        pass


@app.route("/iast/source/body/test", methods=["POST"])
def view_iast_source_body():
    table = flask_request.json.get("name")
    _sink_point_sqli(table=table)
    return Response("OK")


@app.route("/iast/source/cookiename/test")
def view_iast_source_cookie_name():
    param = [key for key in flask_request.cookies.keys() if key == "table"]
    _sink_point_path_traversal(param[0])
    return Response("OK")


@app.route("/iast/source/cookievalue/test")
def view_iast_source_cookie_value():
    table = flask_request.cookies.get("table")
    _sink_point_sqli(table=table)
    return Response("OK")


@app.route("/iast/source/headername/test")
def view_iast_source_header_name():
    param = [key for key in flask_request.headers.keys() if key == "User"]
    _sink_point_sqli(id=param[0])
    return Response("OK")


@app.route("/iast/source/header/test")
def view_iast_source_header_value():
    table = flask_request.headers.get("table")
    _sink_point_sqli(table=table)
    return Response("OK")


@app.route("/iast/source/parametername/test", methods=["GET"])
def view_iast_source_parametername_get():
    param = [key for key in flask_request.args.keys() if key == "user"]
    _sink_point_sqli(id=param[0])
    return Response("OK")


@app.route("/iast/source/parametername/test", methods=["POST"])
def view_iast_source_parametername_post():
    param = [key for key in flask_request.form.keys() if key == "user"]
    _sink_point_sqli(id=param[0])
    return Response("OK")


@app.route("/iast/source/parameter/test", methods=["GET", "POST"])
def view_iast_source_parameter():
    if flask_request.args:
        table = flask_request.args.get("table")
    else:
        table = flask_request.form.get("table")
    _sink_point_sqli(table=table)
    return Response("OK")


@app.route("/iast/sampling-by-route-method-count/<string:id>", methods=["GET", "POST"])
def view_iast_sampling_by_route_method(id):
    """Test function for IAST vulnerability sampling algorithm.

    This function contains 15 identical command injection vulnerabilities for both GET and POST methods.
    The IAST sampling algorithm should only report the first 2 vulnerabilities per request and skip the rest,
    then report the next 2 vulnerabilities in subsequent requests. This helps validate that the sampling
    mechanism works correctly by limiting vulnerability reports while still ensuring coverage over time.

    Args:
        request: The HTTP request object
        id: URL path parameter for the request

    Returns:
        HttpResponse with 200 status code
    """
    if flask_request.args:
        param_tainted = flask_request.args.get("param")
        os.system(f"ls {param_tainted}")
        os.system(f"ls {param_tainted}")
        os.system(f"ls {param_tainted}")
        os.system(f"ls {param_tainted}")
        os.system(f"ls {param_tainted}")
        os.system(f"ls {param_tainted}")
        os.system(f"ls {param_tainted}")
        os.system(f"ls {param_tainted}")
        os.system(f"ls {param_tainted}")
        os.system(f"ls {param_tainted}")
        os.system(f"ls {param_tainted}")
        os.system(f"ls {param_tainted}")
        os.system(f"ls {param_tainted}")
        os.system(f"ls {param_tainted}")
        os.system(f"ls {param_tainted}")
    elif flask_request.form:
        param_tainted = flask_request.form.get("param")
        os.system(f"ls {param_tainted}")
        os.system(f"ls {param_tainted}")
        os.system(f"ls {param_tainted}")
        os.system(f"ls {param_tainted}")
        os.system(f"ls {param_tainted}")
        os.system(f"ls {param_tainted}")
        os.system(f"ls {param_tainted}")
        os.system(f"ls {param_tainted}")
        os.system(f"ls {param_tainted}")
        os.system(f"ls {param_tainted}")
        os.system(f"ls {param_tainted}")
        os.system(f"ls {param_tainted}")
        os.system(f"ls {param_tainted}")
        os.system(f"ls {param_tainted}")
        os.system(f"ls {param_tainted}")
    return Response("OK")


@app.route("/iast/sampling-by-route-method-count-2/<string:id>", methods=["GET", "POST"])
def view_iast_sampling_by_route_method_2(id):
    """Secondary test function for IAST vulnerability sampling algorithm.

    Similar to view_iast_sampling_by_route_method, this function contains 15 identical command injection
    vulnerabilities but only for GET requests. It serves as an additional test case to verify that the
    IAST sampling algorithm consistently reports only the first 2 vulnerabilities per request and skips
    the rest, regardless of the endpoint being tested.

    Args:
        request: The HTTP request object
        id: URL path parameter for the request

    Returns:
        HttpResponse with 200 status code
    """
    param_tainted = flask_request.args.get("param")
    os.system(f"ls {param_tainted}")
    os.system(f"ls {param_tainted}")
    os.system(f"ls {param_tainted}")
    os.system(f"ls {param_tainted}")
    os.system(f"ls {param_tainted}")
    os.system(f"ls {param_tainted}")
    os.system(f"ls {param_tainted}")
    os.system(f"ls {param_tainted}")
    os.system(f"ls {param_tainted}")
    os.system(f"ls {param_tainted}")
    os.system(f"ls {param_tainted}")
    os.system(f"ls {param_tainted}")
    os.system(f"ls {param_tainted}")
    os.system(f"ls {param_tainted}")
    os.system(f"ls {param_tainted}")
    return Response("OK")


@app.route("/iast/source/path/test", methods=["GET", "POST"])
def view_iast_source_path():
    table = flask_request.path
    _sink_point_sqli(table=table)
    return Response("OK")


@app.route("/iast/source/path_parameter/test/<string:table>", methods=["GET", "POST"])
def view_iast_source_path_parameter(table):
    _sink_point_sqli(table=table)
    return Response("OK")


@app.route("/iast/path_traversal/test_insecure", methods=["POST"])
def view_iast_path_traversal_insecure():
    path = flask_request.form["path"]
    try:
        os.mkdir(path)
    except FileExistsError:
        pass
    return Response("OK")


@app.route("/iast/path_traversal/test_secure", methods=["POST"])
def view_iast_path_traversal_secure():
    path = flask_request.form["path"]
    root_dir = "/home/usr/secure_folder/"

    if os.path.commonprefix((os.path.realpath(path), root_dir)) == root_dir:
        open(path)

    return Response("OK")


@app.route("/iast/ssrf/test_insecure", methods=["POST"])
def view_iast_ssrf_insecure():
    import requests

    url = flask_request.form["url"]
    try:
        requests.get(url)
    except Exception:
        pass
    return Response("OK")


@app.route("/iast/ssrf/test_secure", methods=["POST"])
def view_iast_ssrf_secure():
    import requests

    try:
        requests.get("https://www.datadoghq.com")
    except Exception:
        pass

    return Response("OK")


@app.route("/iast/header_injection/test_insecure", methods=["POST"])
def view_iast_header_injection_insecure():
    header = flask_request.form["test"]
    resp = Response("OK")
    resp.headers["Header-Injection"] = header
    return resp


@app.route("/iast/header_injection/test_secure", methods=["POST"])
def view_iast_header_injection_secure():
    header = flask_request.form["test"]
    resp = Response("OK")
    resp.headers["Vary"] = header
    return resp


@app.route("/iast/code_injection/test_insecure", methods=["POST"])
def view_iast_code_injection_insecure():
    code_string = flask_request.form["code"]
    _ = eval(code_string)
    resp = Response("OK")
    return resp


@app.route("/iast/unvalidated_redirect/test_insecure_redirect", methods=["POST"])
def view_iast_unvalidated_redirect_insecure():
    location = flask_request.form["location"]
    return redirect(location)


@app.route("/iast/unvalidated_redirect/test_insecure_header", methods=["POST"])
def view_iast_unvalidated_redirect_insecure_header():
    location = flask_request.form["location"]
    response = Response("OK")
    response.headers["Location"] = location
    return response


@app.route("/iast/unvalidated_redirect/test_secure_redirect", methods=["POST"])
def view_iast_unvalidated_redirect_secure():
    location = "http://dummy.location.com"
    return redirect(location)


@app.route("/iast/unvalidated_redirect/test_secure_header", methods=["POST"])
def view_iast_unvalidated_redirect_secure_header():
    location = "http://dummy.location.com"
    response = Response("OK")
    response.headers["Location"] = location
    return response


@app.route("/iast/code_injection/test_secure", methods=["POST"])
def view_iast_code_injection_secure():
    import operator

    def safe_eval(expr):
        ops = {
            "+": operator.add,
            "-": operator.sub,
            "*": operator.mul,
            "/": operator.truediv,
        }
        if len(expr) != 3 or expr[1] not in ops:
            raise ValueError("Invalid expression")
        a, op, b = expr
        return ops[op](float(a), float(b))

    code_string = flask_request.form["code"]
    _ = safe_eval(code_string)
    resp = Response("OK")
    return resp


@app.route("/iast/untrusted_deserialization/test_insecure", methods=["GET"])
def view_iast_untrusted_deserialization_insecure():
    name = flask_request.args.get("name")
    _ = yaml.unsafe_load(name)
    return Response("OK")


@app.route("/iast/untrusted_deserialization/test_secure", methods=["GET"])
def view_iast_untrusted_deserialization_secure():
    _ = yaml.unsafe_load("name: example")
    return Response("OK")


@app.route("/iast/xss/test_insecure", methods=["POST"])
def view_iast_xss_insecure():
    param = flask_request.form["param"]

    return render_template_string("<p>XSS: {{ param|safe }}</p>", param=param)


@app.route("/iast/xss/test_secure", methods=["POST"])
def view_iast_xss_secure():
    param = flask_request.form["param"]

    return render_template_string("<p>XSS: {{ param }}</p>", param=param)


_TRACK_METADATA = {
    "metadata0": "value0",
    "metadata1": "value1",
}


_TRACK_USER = "system_tests_user"


@app.route("/user_login_success_event")
def track_user_login_success_event():
    appsec_trace_utils.track_user_login_success_event(
        tracer, user_id=_TRACK_USER, login=_TRACK_USER, metadata=_TRACK_METADATA
    )
    return Response("OK")


@app.route("/user_login_failure_event")
def track_user_login_failure_event():
    appsec_trace_utils.track_user_login_failure_event(
        tracer, user_id=_TRACK_USER, exists=True, metadata=_TRACK_METADATA
    )
    return Response("OK")


@app.before_request
def before_request():
    try:
        current_user = DB_USER.get(flask.session.get("login"), None)
        login = current_user.login if current_user else None
        user_id = current_user.uid if current_user else None
        session_id = flask_request.cookies.get("session_id", None)
        if current_user or session_id:
            try:
                import ddtrace.appsec.track_user_sdk as track_user_sdk

                track_user_sdk.track_user(login=login, user_id=user_id, session_id=session_id, _auto=True)
            except Exception:
                # Fallback to the legacy set_user function if track_user_sdk or _auto is not available
                set_user(ddtrace.tracer, user_id=user_id, email=login, session_id=session_id, mode="auto")
    except Exception:
        pass


@app.route("/login", methods=["GET", "POST"])
def login():
    username = flask_request.form.get("username")
    password = flask_request.form.get("password")
    sdk_event = flask_request.args.get("sdk_event")
    authorisation = flask_request.headers.get("Authorization")
    if authorisation:
        username, password = base64.b64decode(authorisation[6:]).decode().split(":")
    success, user = User.check(username, password)
    if success:
        login_user(user)
        appsec_trace_utils.track_user_login_success_event(
            tracer, user_id=user.uid, login_events_mode="auto", login=username
        )
        flask.session["login"] = user.login
    elif user:
        appsec_trace_utils.track_user_login_failure_event(
            tracer, user_id=user.uid, exists=True, login_events_mode="auto", login=username
        )
    else:
        appsec_trace_utils.track_user_login_failure_event(
            tracer, user_id=username, exists=False, login_events_mode="auto", login=username
        )
    if sdk_event:
        sdk_user = flask_request.args.get("sdk_user")
        sdk_mail = flask_request.args.get("sdk_mail")
        sdk_user_exists = flask_request.args.get("sdk_user_exists")
        if sdk_event == "success":
            appsec_trace_utils.track_user_login_success_event(tracer, user_id=sdk_user, email=sdk_mail, login=sdk_user)
            success = True
        elif sdk_event == "failure":
            appsec_trace_utils.track_user_login_failure_event(
                tracer, user_id=sdk_user, email=sdk_mail, exists=sdk_user_exists, login=sdk_user
            )
    if success:
        return Response("OK")
    return Response("login failure", status=401)


@app.route("/user_login_success_event_v2", methods=["POST"])
def user_login_success_event():
    try:
        from ddtrace.appsec import track_user_sdk
    except ImportError:
        return Response("KO", status=420)

    json_data = request.get_json()
    login = json_data.get("login")
    user_id = json_data.get("user_id")
    metadata = json_data.get("metadata")
    track_user_sdk.track_login_success(login=login, user_id=user_id, metadata=metadata)
    return Response("OK", status=200)


@app.route("/user_login_failure_event_v2", methods=["POST"])
def user_login_failure_event():
    try:
        from ddtrace.appsec import track_user_sdk
    except ImportError:
        return Response("KO", status=420)

    json_data = request.get_json()
    login = json_data.get("login")
    exists = False if json_data.get("exists") == "false" else True
    metadata = json_data.get("metadata")
    track_user_sdk.track_login_failure(login=login, exists=exists, metadata=metadata)
    return Response("OK", status=200)


_TRACK_CUSTOM_EVENT_NAME = "system_tests_event"


@app.route("/custom_event")
def track_custom_event():
    appsec_trace_utils.track_custom_event(tracer, event_name=_TRACK_CUSTOM_EVENT_NAME, metadata=_TRACK_METADATA)
    return Response("OK")


@app.route("/iast/sqli/test_secure", methods=["POST"])
def view_sqli_secure():
    check_and_create_users_table()
    sql = "SELECT * FROM users WHERE username = %s AND password = %s"
    postgres_db = psycopg2.connect(**POSTGRES_CONFIG)
    cursor = postgres_db.cursor()
    cursor.execute(sql, (flask_request.form["username"], flask_request.form["password"]))
    return Response("OK")


@app.route("/iast/sqli/test_insecure", methods=["POST"])
def view_sqli_insecure():
    check_and_create_users_table()
    sql = (
        "SELECT * FROM users WHERE username = '"
        + flask_request.form["username"]
        + "' AND password = '"
        + flask_request.form["password"]
        + "'"
    )
    postgres_db = psycopg2.connect(**POSTGRES_CONFIG)
    cursor = postgres_db.cursor()
    try:
        cursor.execute(sql)
    except Exception:
        pass
    return Response("OK")


@app.route("/set_cookie", methods=["GET"])
def set_cookie():
    name = flask_request.args.get("name")
    value = flask_request.args.get("value")
    resp = Response("OK")
    resp.headers["Set-Cookie"] = f"{name}={value}"
    return resp


@app.route("/log/library", methods=["GET"])
def log_library():
    message = flask_request.args.get("msg")
    structured = flask_request.args.get("structured", "true").lower() == "true"
    log.bind(structured=structured).info(message)
    return Response("OK")


@app.route("/iast/insecure-cookie/test_insecure")
def test_insecure_cookie():
    resp = Response("OK")
    resp.set_cookie("insecure", "cookie", secure=False, httponly=True, samesite="Strict")
    return resp


@app.route("/iast/insecure-cookie/test_secure")
def test_secure_cookie():
    resp = Response("OK")
    resp.set_cookie(key="secure3", value="value", secure=True, httponly=True, samesite="Strict")
    return resp


@app.route("/iast/insecure-cookie/test_empty_cookie")
def test_insecure_cookie_empty_cookie():
    resp = Response("OK")
    resp.set_cookie("insecure", "", secure=False, httponly=True, samesite="Strict")
    return resp


@app.route("/iast/no-httponly-cookie/test_insecure")
def test_nohttponly_insecure_cookie():
    resp = Response("OK")
    resp.set_cookie("insecure", "cookie", secure=True, httponly=False, samesite="Strict")
    return resp


@app.route("/iast/no-httponly-cookie/test_secure")
def test_nohttponly_secure_cookie():
    resp = Response("OK")
    resp.set_cookie(key="secure3", value="value", secure=True, httponly=True, samesite="Strict")
    return resp


@app.route("/iast/no-httponly-cookie/test_empty_cookie")
def test_nohttponly_empty_cookie():
    resp = Response("OK")
    resp.set_cookie(key="secure3", value="", secure=True, httponly=False, samesite="Strict")
    return resp


@app.route("/iast/no-samesite-cookie/test_insecure")
def test_nosamesite_insecure_cookie():
    resp = Response("OK")
    resp.set_cookie("insecure", "cookie", secure=True, httponly=True, samesite="None")
    return resp


@app.route("/iast/no-samesite-cookie/test_secure")
def test_nosamesite_secure_cookie():
    resp = Response("OK")
    resp.set_cookie(key="secure3", value="value", secure=True, httponly=True, samesite="Strict")
    return resp


@app.route("/iast/no-samesite-cookie/test_empty_cookie")
def test_no_samesite_empty_cookie():
    resp = Response("OK")
    resp.set_cookie("insecure", "", secure=True, httponly=True, samesite="None")
    return resp


@app.route("/iast/weak_randomness/test_insecure")
def test_weak_randomness_insecure():
    _ = random.randint(1, 100)
    return Response("OK")


@app.route("/iast/weak_randomness/test_secure")
def test_weak_randomness_secure():
    random_secure = random.SystemRandom()
    _ = random_secure.randint(1, 100)
    return Response("OK")


@app.route("/iast/stack_trace_leak/test_insecure")
def test_stacktrace_leak_insecure():
    return Response(
        """Traceback (most recent call last):
File "/usr/local/lib/python3.9/site-packages/some_module.py", line 42, in process_data
result = complex_calculation(data)
File "/usr/local/lib/python3.9/site-packages/another_module.py", line 158, in complex_calculation
intermediate = perform_subtask(data_slice)
File "/usr/local/lib/python3.9/site-packages/subtask_module.py", line 27, in perform_subtask
processed = handle_special_case(data_slice)
File "/usr/local/lib/python3.9/site-packages/special_cases.py", line 84, in handle_special_case
return apply_algorithm(data_slice, params)
File "/usr/local/lib/python3.9/site-packages/algorithm_module.py", line 112, in apply_algorithm
step_result = execute_step(data, params)
File "/usr/local/lib/python3.9/site-packages/step_execution.py", line 55, in execute_step
temp = pre_process(data)
File "/usr/local/lib/python3.9/site-packages/pre_processing.py", line 33, in pre_process
validated_data = validate_input(data)
File "/usr/local/lib/python3.9/site-packages/validation.py", line 66, in validate_input
check_constraints(data)
File "/usr/local/lib/python3.9/site-packages/constraints.py", line 19, in check_constraints
raise ValueError("Constraint violation at step 9")
ValueError: Constraint violation at step 9

Lorem Ipsum Foobar
"""
    )


@app.route("/iast/stack_trace_leak/test_secure")
def test_stacktrace_leak_secure():
    return Response("OK")


@app.route("/iast/cmdi/test_insecure", methods=["POST"])
def view_cmdi_insecure():
    filename = "/"
    command = flask_request.form["cmd"]
    os.system(command + " -la " + filename)
    return Response("OK")


@app.route("/iast/cmdi/test_secure", methods=["POST"])
def view_cmdi_secure():
    filename = "/"
    command = flask_request.form["cmd"]
    os.system(shlex.quote(command) + " -la " + filename)
    return Response("OK")


@app.route("/db", methods=["GET", "POST", "OPTIONS"])
def db():
    service = flask_request.args.get("service")
    operation = flask_request.args.get("operation")

    print("REQUEST RECEIVED!")

    if service == "postgresql":
        executePostgresOperation(operation)
    elif service == "mysql":
        executeMysqlOperation(operation)
    elif service == "mssql":
        executeMssqlOperation(operation)
    else:
        print(f"SERVICE NOT SUPPORTED: {service}")

    return "YEAH"


@app.route("/createextraservice", methods=["GET"])
def create_extra_service():
    new_service_name = request.args.get("serviceName", default="", type=str)
    if new_service_name:
        tracer.trace("extra.service", service=new_service_name).finish()
    return Response("OK")


@app.route("/requestdownstream", methods=["GET", "POST", "OPTIONS"])
@app.route("/requestdownstream/", methods=["GET", "POST", "OPTIONS"])
def request_downstream():
    # Propagate the received headers to the downstream service
    http_poolmanager = urllib3.PoolManager()
    # Sending a GET request and getting back response as HTTPResponse object.
    response = http_poolmanager.request("GET", "http://localhost:7777/returnheaders")
    return Response(response.data)


@app.route("/returnheaders", methods=["GET", "POST", "OPTIONS"])
@app.route("/returnheaders/", methods=["GET", "POST", "OPTIONS"])
def return_headers(*args, **kwargs):
    headers = {}
    for key, value in flask_request.headers.items():
        headers[key] = value
    return jsonify(headers)


@app.route("/grpc/call", methods=["GET"])
def grpc_call():
    if _GRPC_CALL_FN is None:
        return jsonify({"error": "gRPC is not enabled on this weblog"}), 501
    target = flask_request.args.get("target") or "localhost:7778"
    downstream_url = flask_request.args.get("downstream_url") or None
    result = _GRPC_CALL_FN(target=target, downstream_url=downstream_url)
    return Response(result, mimetype="application/json")


@app.route("/vulnerablerequestdownstream", methods=["GET", "POST", "OPTIONS"])
@app.route("/vulnerablerequestdownstream/", methods=["GET", "POST", "OPTIONS"])
def vulnerable_request_downstream():
    weak_hash()
    # Propagate the received headers to the downstream service
    http_poolmanager = urllib3.PoolManager()
    # Sending a GET request and getting back response as HTTPResponse object.
    response = http_poolmanager.request("GET", "http://localhost:7777/returnheaders")
    return Response(response.data)


@app.get("/resource_renaming/<path:path>")
def resource_renaming(path: str):
    return Response("ok", mimetype="text/plain")


@app.route("/mock_s3/put_object", methods=["GET", "POST", "OPTIONS"])
def s3_put_object():
    bucket = flask_request.args.get("bucket")
    key = flask_request.args.get("key")
    body: str = flask_request.args.get("key")

    with mock_aws():
        conn = boto3.resource("s3", region_name="us-east-1")
        conn.create_bucket(Bucket=bucket)
        response = conn.Bucket(bucket).put_object(Bucket=bucket, Key=key, Body=body.encode("utf-8"))

        # boto adds double quotes to the ETag
        # so we need to remove them to match what would have done AWS
        result = {"result": "ok", "object": {"e_tag": response.e_tag.replace('"', "")}}

    return jsonify(result)


@app.route("/mock_s3/copy_object", methods=["GET", "POST", "OPTIONS"])
def s3_copy_object():
    original_bucket = flask_request.args.get("original_bucket")
    original_key = flask_request.args.get("original_key")
    body: str = flask_request.args.get("original_key")

    copy_source = {
        "Bucket": original_bucket,
        "Key": original_key,
    }

    bucket = flask_request.args.get("bucket")
    key = flask_request.args.get("key")

    with mock_aws():
        conn = boto3.resource("s3", region_name="us-east-1")
        conn.create_bucket(Bucket=original_bucket)
        conn.Bucket(original_bucket).put_object(Bucket=original_bucket, Key=original_key, Body=body.encode("utf-8"))

        if bucket != original_bucket:
            conn.create_bucket(Bucket=bucket)
        response = conn.Object(bucket, key).copy_from(CopySource=copy_source)

        # boto adds double quotes to the ETag
        # so we need to remove them to match what would have done AWS
        result = {"result": "ok", "object": {"e_tag": response["CopyObjectResult"]["ETag"].replace('"', "")}}

    return jsonify(result)


@app.route("/mock_s3/multipart_upload", methods=["GET", "POST", "OPTIONS"])
def s3_multipart_upload():
    bucket = flask_request.args.get("bucket")
    key = flask_request.args.get("key")
    body_base: str = flask_request.args.get("key")
    body = (body_base + "x" * 15_000_000).encode("utf-8")  # 15MB of padding

    split_index = len(body) // 2
    body_part_1 = body[:split_index]
    body_part_2 = body[split_index:]

    with mock_aws():
        conn = boto3.resource("s3", region_name="us-east-1")
        conn.create_bucket(Bucket=bucket)

        multipart_upload = conn.Object(bucket, key).initiate_multipart_upload()
        part_1_response = multipart_upload.Part(1).upload(Body=body_part_1)
        part_2_response = multipart_upload.Part(2).upload(Body=body_part_2)
        response = multipart_upload.complete(
            MultipartUpload={
                "Parts": [
                    {"PartNumber": 1, "ETag": part_1_response["ETag"]},
                    {"PartNumber": 2, "ETag": part_2_response["ETag"]},
                ],
            },
        )

        # boto adds double quotes to the ETag
        # so we need to remove them to match what would have done AWS
        result = {"result": "ok", "object": {"e_tag": response.e_tag.replace('"', "")}}

    return jsonify(result)


@app.route("/otel_drop_in_default_propagator_extract", methods=["GET"])
def otel_drop_in_default_propagator_extract():
    def get_header_from_flask_request(request, key):
        return request.headers.get(key)

    context = opentelemetry.propagate.extract(flask_request.headers, opentelemetry.context.get_current())

    span_context = opentelemetry.trace.get_current_span(context).get_span_context()

    result = {}
    result["trace_id"] = int(format(span_context.trace_id, "032x")[16:], 16)
    result["span_id"] = span_context.span_id
    result["tracestate"] = str(span_context.trace_state)
    result["baggage"] = str(opentelemetry.baggage.get_all(context))

    return jsonify(result)


@app.route("/otel_drop_in_default_propagator_inject", methods=["GET"])
def otel_drop_in_default_propagator_inject():
    result = {}
    opentelemetry.propagate.inject(result, opentelemetry.context.get_current())

    return jsonify(result)


# From https://github.com/open-telemetry/opentelemetry-python/issues/2432#issuecomment-1742425474
# This context manager handles correctly managing context with repeated baggage operations
@contextlib.contextmanager
def otel_baggage(
    baggage_to_remove=None,
    baggage_to_set=None,
    context=None,
):
    attached_context_tokens: list[object] = list()

    if baggage_to_remove:
        for key in baggage_to_remove:
            attached_token = opentelemetry.baggage.remove_baggage(key, context)
            attached_context_tokens.append(opentelemetry.context.attach(attached_token))

    if baggage_to_set:
        for key, value in baggage_to_set.items():
            attached_token = opentelemetry.baggage.set_baggage(key, value, context)
            attached_context_tokens.append(opentelemetry.context.attach(attached_token))

    try:
        yield
    finally:
        for attached_token in attached_context_tokens:
            opentelemetry.context.detach(attached_token)


@app.route("/otel_drop_in_baggage_api_otel", methods=["GET"])
def otel_drop_in_baggage_api_otel():
    url = flask_request.args["url"]
    baggage_remove_header = flask_request.args["baggage_remove"]
    baggage_set_header = flask_request.args["baggage_set"]

    baggage_to_remove = [key.strip() for key in baggage_remove_header.split(",")] if baggage_remove_header else None
    baggage_to_set = (
        {key.strip(): value.strip() for key, value in [item.split("=") for item in baggage_set_header.split(",")]}
        if baggage_set_header
        else None
    )

    with otel_baggage(baggage_to_remove, baggage_to_set):
        response = requests.get(url)

        result = {
            "url": url,
            "status_code": response.status_code,
            "request_headers": dict(response.request.headers),
            "response_headers": dict(response.headers),
        }

        return result


@app.route("/otel_drop_in_baggage_api_datadog", methods=["GET"])
def otel_drop_in_baggage_api_datadog():
    url = flask_request.args["url"]
    baggage_remove_header = flask_request.args["baggage_remove"]
    baggage_set_header = flask_request.args["baggage_set"]

    baggage_to_remove = [key.strip() for key in baggage_remove_header.split(",")] if baggage_remove_header else None
    baggage_to_set = (
        {key.strip(): value.strip() for key, value in [item.split("=") for item in baggage_set_header.split(",")]}
        if baggage_set_header
        else None
    )

    span = tracer.current_span()
    if span:
        if baggage_to_remove:
            for key in baggage_to_remove:
                span.context.remove_baggage_item(key)

        if baggage_to_set:
            for key, value in baggage_to_set.items():
                span.context.set_baggage_item(key, value)

    response = requests.get(url)

    result = {
        "url": url,
        "status_code": response.status_code,
        "request_headers": dict(response.request.headers),
        "response_headers": dict(response.headers),
    }

    return result


@app.route("/inferred-proxy/span-creation", methods=["GET"])
def inferred_proxy_span_creation():
    headers = flask_request.args.get("headers", {})
    status = int(flask_request.args.get("status_code", "200"))

    logging.info("Received an API Gateway request")
    logging.info("Request headers: " + str(headers))

    return Response("ok", status=status)


def _sc_s_validate(param):
    return param


def _sc_s_validate_for_all(param):
    return param


def _sc_s_overloaded(p1, p2):
    if p1:
        return p1
    return p2


def _sc_v_validate(param):
    return True


def _sc_v_validate_for_all(param):
    return True


def _sc_v_overloaded(p1=None, p2=None, param=None):
    return True


@app.route("/iast/sc/s/configured", methods=["POST"])
def view_iast_sc_s_configured():
    param = flask_request.form["param"]
    param2 = _sc_s_validate(param)
    os.system(f"ls {param2}")
    return Response("OK")


@app.route("/iast/sc/s/not-configured", methods=["POST"])
def view_iast_sc_s_not_configured():
    param = flask_request.form.get("param")
    param = _sc_s_validate(param)
    _sink_point_sqli(table=param)
    return Response("OK")


@app.route("/iast/sc/s/all", methods=["POST"])
def view_iast_sc_s_all():
    param = flask_request.form.get("param")
    param = _sc_s_validate_for_all(param)
    _sink_point_sqli(table=param)
    return Response("OK")


@app.route("/iast/sc/s/overloaded/secure", methods=["POST"])
def view_iast_sc_s_overloaded_secure():
    param = flask_request.form.get("param")
    param = _sc_s_overloaded(param, None)
    os.system(f"ls {param}")
    return Response("OK")


@app.route("/iast/sc/s/overloaded/insecure", methods=["POST"])
def view_iast_sc_s_overloaded_insecure():
    param = flask_request.form.get("param")
    param = _sc_s_overloaded(None, param)
    os.system(f"ls {param}")
    return Response("OK")


@app.route("/iast/sc/iv/configured", methods=["POST"])
def view_iast_sc_iv_configured():
    param = flask_request.form.get("param")
    if _sc_v_validate(param):
        os.system(f"ls {param}")
    return Response("OK")


@app.route("/iast/sc/iv/not-configured", methods=["POST"])
def view_iast_sc_iv_not_configured():
    table = flask_request.form.get("param")
    if _sc_v_validate(table):
        _sink_point_sqli(table=table)
    return Response("OK")


@app.route("/iast/sc/iv/all", methods=["POST"])
def view_iast_sc_iv_not_all():
    table = flask_request.form.get("param")
    if _sc_v_validate_for_all(table):
        _sink_point_sqli(table=table)
    return Response("OK")


@app.route("/iast/sc/iv/overloaded/secure", methods=["POST"])
def view_iast_sc_iv_overloaded_secure():
    user = flask_request.form.get("user")
    password = flask_request.form.get("password")
    if _sc_v_overloaded(None, user, password):
        _sink_point_sqli(table=user)
    return Response("OK")


@app.route("/iast/sc/iv/overloaded/insecure", methods=["POST"])
def view_iast_sc_iv_overloaded_insecure():
    user = flask_request.form.get("user")
    password = flask_request.form.get("password")
    if _sc_v_overloaded(user, password):
        _sink_point_sqli(table=user)
    return Response("OK")


@app.route("/ffe", methods=["POST"])
def ffe():
    """OpenFeature evaluation endpoint."""
    body = flask_request.get_json()
    flag = body.get("flag")
    variation_type = body.get("variationType")
    default_value = body.get("defaultValue")
    targeting_key = body.get("targetingKey")
    targeting_keys = body.get("targetingKeys")
    attributes = body.get("attributes", {})

    if not isinstance(targeting_keys, list) or not targeting_keys:
        targeting_keys = [targeting_key]

    value = None
    for key in targeting_keys:
        context = EvaluationContext(targeting_key=key, attributes=attributes)
        if variation_type == "BOOLEAN":
            value = openfeature_client.get_boolean_value(flag, default_value, context)
        elif variation_type == "STRING":
            value = openfeature_client.get_string_value(flag, default_value, context)
        elif variation_type in ["INTEGER", "NUMERIC"]:
            value = openfeature_client.get_integer_value(flag, default_value, context)
        elif variation_type == "JSON":
            value = openfeature_client.get_object_value(flag, default_value, context)
        else:
            return JSONResponse({"error": f"Unknown variation type: {variation_type}"}, status_code=400)

    return jsonify({"value": value, "count": len(targeting_keys)}), 200


@app.route("/external_request", methods=["GET", "TRACE", "POST", "PUT"])
def external_request():
    import urllib.request
    import urllib.error

    queries = {k: str(v) for k, v in flask_request.args.items()}
    status = queries.pop("status", "200")
    url_extra = queries.pop("url_extra", "")
    body = flask_request.data or None
    if body:
        queries["Content-Type"] = flask_request.headers.get("content-type") or "application/json"
    request = urllib.request.Request(
        f"http://internal_server:8089/mirror/{status}{url_extra}",
        method=flask_request.method,
        headers=queries,
        data=body,
    )
    try:
        with urllib.request.urlopen(request, timeout=10) as fp:
            payload = fp.read().decode()
            return jsonify(
                {"status": int(fp.status), "headers": dict(fp.headers.items()), "payload": json.loads(payload)}
            )
    except urllib.error.HTTPError as e:
        return jsonify({"status": int(e.status), "error": repr(e)})


@app.route("/external_request/redirect", methods=["GET"])
def external_request_redirect():
    import urllib.request
    import urllib.error

    queries = {k: str(v) for k, v in flask_request.args.items()}
    full_url = f"http://internal_server:8089/redirect?totalRedirects={queries['totalRedirects']}"
    request = urllib.request.Request(
        full_url,
        method="GET",
        headers=queries,
    )
    try:
        with urllib.request.urlopen(request, timeout=10) as fp:
            payload = fp.read().decode()
            return jsonify(
                {"status": int(fp.status), "headers": dict(fp.headers.items()), "payload": json.loads(payload)}
            )
    except urllib.error.HTTPError as e:
        return jsonify({"status": int(e.status), "error": repr(e)})


@app.route("/ai_guard/evaluate", methods=["POST"])
def ai_guard_evaluate():
    """AI Guard evaluation endpoint."""
    # AI Guard was moved from `ddtrace.appsec.ai_guard` to the top-level `ddtrace.aiguard`
    # package (dd-trace-py#18754, #19110). Import the new location first and fall back to
    # the old one to stay compatible with every tracer version under test.
    try:
        from ddtrace.internal.settings.aiguard import aiguard_config
    except ImportError:
        from ddtrace.internal.settings.asm import ai_guard_config as aiguard_config

    if not aiguard_config._ai_guard_enabled:
        return jsonify({"action": "ALLOW", "reason": "AI Guard not enabled"}), 200

    try:
        try:
            from ddtrace.aiguard import new_ai_guard_client, Options, AIGuardAbortError
        except ImportError:
            from ddtrace.appsec.ai_guard import new_ai_guard_client, Options, AIGuardAbortError
        from ddtrace.appsec.track_user_sdk import track_user_id

        should_block = flask_request.headers.get("X-AI-Guard-Block", "false").lower() == "true"
        # The body is a list of messages, or an object with the messages and the MCP servers they reference.
        body = flask_request.get_json()
        messages = body.get("messages") if isinstance(body, dict) else body
        mcp_servers = body.get("mcp_servers") if isinstance(body, dict) else None

        user_id = flask_request.headers.get("X-User-Id")
        session_id = flask_request.headers.get("X-Session-Id")
        if user_id and session_id:
            track_user_id(user_id, session_id=session_id)

        client = new_ai_guard_client(endpoint=os.environ.get("DD_AI_GUARD_ENDPOINT"))
        # mcp_servers is only passed when sent, so tracers without the argument keep working.
        kwargs = {"mcp_servers": mcp_servers} if mcp_servers is not None else {}
        evaluation = client.evaluate(messages, Options(block=should_block), **kwargs)
        if flask_request.headers.get("X-AI-Guard-Request-Downstream", "false").lower() == "true":
            downstream = urllib3.PoolManager().request("GET", "http://localhost:7777/returnheaders")
            return jsonify({**evaluation, "downstream_headers": json.loads(downstream.data)}), 200
        return jsonify(evaluation), 200

    except AIGuardAbortError as e:
        error_response = {
            "action": getattr(e, "action", ""),
            "reason": getattr(e, "reason", ""),
            "tags": getattr(e, "tags", []),
            "sds": getattr(e, "sds", []),
        }
        tag_probs = getattr(e, "tag_probs", None)
        if tag_probs is not None:
            error_response["tag_probs"] = tag_probs
        return jsonify(error_response), 403
    except Exception as e:
        return jsonify({"error": str(e), "type": e.__class__.__name__}), 500


@app.route("/stripe/create_checkout_session", methods=["POST"])
def stripe_create_checkout_session():
    try:
        result = stripe.checkout.Session.create(**flask_request.get_json())
        return jsonify(result)
    except Exception as e:
        return jsonify({"error": str(e)}), 500


@app.route("/stripe/create_payment_intent", methods=["POST"])
def stripe_create_payment_intent():
    try:
        result = stripe.PaymentIntent.create(**flask_request.get_json())
        return jsonify(result)
    except Exception as e:
        return jsonify({"error": str(e)}), 500


@app.route("/stripe/webhook", methods=["POST"])
def stripe_webhook():
    try:
        event = stripe.Webhook.construct_event(
            flask_request.data, flask_request.headers.get("Stripe-Signature"), "whsec_FAKE"
        )
        return jsonify(event.data.object)
    except Exception as e:
        return jsonify({"error": str(e)}), 403


@app.route("/llm")
async def llm():
    model = request.args.get("model", "")
    operation = request.args.get("operation", "")
    if not model or not operation:
        return jsonify({"error": "Missing or empty query parameters: model, operation"}), 400
    try:
        if operation == "openai-latest-responses.create":
            openai.OpenAI(api_key="sk-fake").responses.create(model=model, input="Hello")
        elif operation == "openai-latest-chat.completions.create":
            openai.OpenAI(api_key="sk-fake").chat.completions.create(
                model=model, messages=[{"role": "user", "content": "Hello"}]
            )
        elif operation == "openai-latest-completions.create":
            openai.OpenAI(api_key="sk-fake").completions.create(model=model, prompt="Hello")
        elif operation == "openai-async-responses.create":
            await openai.AsyncOpenAI(api_key="sk-fake").responses.create(model=model, input="Hello")
        elif operation == "openai-async-chat.completions.create":
            await openai.AsyncOpenAI(api_key="sk-fake").chat.completions.create(
                model=model, messages=[{"role": "user", "content": "Hello"}]
            )
        elif operation == "openai-async-completions.create":
            await openai.AsyncOpenAI(api_key="sk-fake").completions.create(model=model, prompt="Hello")
        else:
            return jsonify({"error": f"unknown operation: {operation}"}), 400
    except Exception as e:
        return jsonify({"error": str(e)}), 500
    return jsonify({"model": model, "operation": operation})


@app.route("/sca/vulnerable-call")
def sca_requests_vulnerable_call():
    """Trigger the synthetic advisory's requests.sessions.Session.send target."""
    session = requests.Session()
    try:
        session.get("http://localhost:1")
    except Exception:
        pass
    return "OK"


@app.route("/sca/vulnerable-call-alt")
def sca_requests_vulnerable_call_alt():
    """Alternate call site for the same synthetic advisory (first-hit-wins test)."""
    session = requests.Session()
    try:
        session.post("http://localhost:1", data="x")
    except Exception:
        pass
    return "OK"


@app.route("/flush")
def flush():
    # NOTE: If anything needs to be flushed here before the test suite ends,
    #       this is the place to do it.
    #       See https://github.com/DataDog/system-tests/blob/main/docs/edit/flushing.md
    # shutdown() flushes all finished traces/processors and stops the writer so the
    # in-flight /flush span itself is not emitted after app_shutdown() disables telemetry.
    tracer.shutdown()
    # app_shutdown() sends a force flush with an app-closing event so the agent
    # finalises the telemetry batch, then disables the writer (safe: /flush is
    # called only once, at the end of the test suite).
    telemetry.telemetry_writer.app_shutdown()
    return Response("OK")
