import json
import kombu
import urllib3


def rabbitmq_produce(queue, exchange, routing_key, message, headers=None):
    conn = kombu.Connection("amqp://rabbitmq:5672")
    conn.connect()
    producer = conn.Producer()

    task_queue = kombu.Queue(queue, kombu.Exchange(exchange), routing_key=routing_key)
    to_publish = {"message": message}
    publish_kwargs = {
        "exchange": task_queue.exchange,
        "routing_key": task_queue.routing_key,
        "declare": [task_queue],
    }
    if headers:
        publish_kwargs["headers"] = headers
    producer.publish(to_publish, **publish_kwargs)
    conn.close()
    return {"result": "ok"}


def rabbitmq_consume(queue, exchange, routing_key, timeout=60, downstream_url=None):
    conn = kombu.Connection("amqp://rabbitmq:5672")
    task_queue = kombu.Queue(queue, kombu.Exchange(exchange), routing_key=routing_key)
    messages = []
    raw_headers = {}
    downstream_headers = None

    def process_message(body, message):
        nonlocal downstream_headers
        for k, v in (message.headers or {}).items():
            if v is not None:
                raw_headers[k] = v.decode("utf-8", errors="replace") if isinstance(v, (bytes, bytearray)) else str(v)
        if downstream_url:
            http = urllib3.PoolManager()
            resp = http.request("GET", downstream_url, timeout=urllib3.Timeout(total=10))
            downstream_headers = json.loads(resp.data.decode("utf-8"))
        message.ack()
        messages.append(message.payload)

    try:
        with kombu.Consumer(conn, [task_queue], accept=["json"], callbacks=[process_message]):
            conn.drain_events(timeout=timeout)
    finally:
        conn.close()

    if messages:
        result = {"message": messages[0], "result": messages, "headers": raw_headers}
        if downstream_headers is not None:
            result["downstream_headers"] = downstream_headers
        return result
    else:
        return {"error": "Message not received"}
