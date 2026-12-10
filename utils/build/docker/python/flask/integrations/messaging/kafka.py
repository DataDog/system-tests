import json
import logging
import time
import urllib3

from confluent_kafka import Producer, Consumer


def kafka_produce(topic, message, callback=None, headers=None):
    producer = Producer({"bootstrap.servers": "kafka:9092", "client.id": "python-producer"})
    kwargs = {"value": message}
    if callback:
        kwargs["callback"] = callback
    if headers:
        kwargs["headers"] = [(k, v.encode("utf-8") if isinstance(v, str) else v) for k, v in headers.items()]
    producer.produce(topic, **kwargs)
    producer.flush()
    return {"result": "ok"}


def kafka_consume(topic, group_id, timeout=120, downstream_url=None):
    consumer = Consumer(
        {
            "bootstrap.servers": "kafka:9092",
            "group.id": group_id,
            "enable.auto.commit": True,
            "auto.offset.reset": "earliest",
        }
    )
    consumer.subscribe([topic])

    msg = None
    start_time = time.time()

    while not msg and time.time() - start_time < timeout:
        msg = consumer.poll(1)
        if msg is None:
            logging.info("[kafka] Message not found, still polling.")
        elif msg.error():
            logging.info("[kafka] Consumed message but got error " + msg.error().str())
            msg = None
        else:
            logging.info("[kafka] Consumed message")

    if msg is None:
        consumer.close()
        return {"error": "message not found"}

    raw_headers = {}
    for k, v in msg.headers() or []:
        if v is not None:
            raw_headers[k] = v.decode("utf-8", errors="replace") if isinstance(v, (bytes, bytearray)) else str(v)

    result = {"message": msg.value().decode("utf-8"), "headers": raw_headers}
    try:
        if downstream_url:
            http = urllib3.PoolManager()
            resp = http.request("GET", downstream_url, timeout=urllib3.Timeout(total=10))
            result["downstream_headers"] = json.loads(resp.data.decode("utf-8"))
    finally:
        consumer.close()
    return result
