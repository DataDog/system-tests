package rabbitmq

import (
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"net/http"
	"strconv"
	"time"

	amqp "github.com/rabbitmq/amqp091-go"

	"systemtests.weblog/_shared/common"
)

const (
	amqpURL        = "amqp://rabbitmq:5672"
	defaultTimeout = 60
	message        = "Hello from Go RabbitMQ Context Propagation Test"
)

var errNoMessage = errors.New("message not received")

func ProduceHandler(w http.ResponseWriter, r *http.Request) {
	queue, exchange, routingKey, ok := requiredParams(w, r)
	if !ok {
		return
	}

	var headers map[string]string
	if raw := r.URL.Query().Get("headers"); raw != "" {
		if err := json.Unmarshal([]byte(raw), &headers); err != nil {
			writeJSON(w, http.StatusBadRequest, map[string]any{"error": err.Error()})
			return
		}
	}

	if err := produce(r.Context(), queue, exchange, routingKey, headers); err != nil {
		writeJSON(w, http.StatusInternalServerError, map[string]any{"error": err.Error()})
		return
	}
	writeJSON(w, http.StatusOK, map[string]any{"result": "ok"})
}

func ConsumeHandler(w http.ResponseWriter, r *http.Request) {
	queue, exchange, routingKey, ok := requiredParams(w, r)
	if !ok {
		return
	}
	q := r.URL.Query()
	timeout, err := strconv.Atoi(q.Get("timeout"))
	if err != nil || timeout <= 0 {
		timeout = defaultTimeout
	}

	result, err := consume(r.Context(), queue, exchange, routingKey, time.Duration(timeout)*time.Second, q.Get("downstream_url"))
	switch {
	case errors.Is(err, errNoMessage):
		writeJSON(w, http.StatusBadRequest, map[string]any{"error": err.Error()})
	case err != nil:
		writeJSON(w, http.StatusInternalServerError, map[string]any{"error": err.Error()})
	default:
		writeJSON(w, http.StatusOK, result)
	}
}

func requiredParams(w http.ResponseWriter, r *http.Request) (queue, exchange, routingKey string, ok bool) {
	q := r.URL.Query()
	queue, exchange, routingKey = q.Get("queue"), q.Get("exchange"), q.Get("routing_key")
	if queue == "" || exchange == "" || routingKey == "" {
		writeJSON(w, http.StatusBadRequest, map[string]any{"error": "missing param 'queue', 'exchange' or 'routing_key'"})
		return "", "", "", false
	}
	return queue, exchange, routingKey, true
}

func openChannel(queue, exchange, routingKey string) (*amqp.Connection, *amqp.Channel, error) {
	conn, err := amqp.Dial(amqpURL)
	if err != nil {
		return nil, nil, fmt.Errorf("dial: %w", err)
	}
	ch, err := conn.Channel()
	if err != nil {
		conn.Close()
		return nil, nil, fmt.Errorf("channel: %w", err)
	}
	if err := ch.ExchangeDeclare(exchange, amqp.ExchangeDirect, true, false, false, false, nil); err != nil {
		conn.Close()
		return nil, nil, fmt.Errorf("exchange declare: %w", err)
	}
	if _, err := ch.QueueDeclare(queue, true, false, false, false, nil); err != nil {
		conn.Close()
		return nil, nil, fmt.Errorf("queue declare: %w", err)
	}
	if err := ch.QueueBind(queue, routingKey, exchange, false, nil); err != nil {
		conn.Close()
		return nil, nil, fmt.Errorf("queue bind: %w", err)
	}
	return conn, ch, nil
}

func produce(ctx context.Context, queue, exchange, routingKey string, headers map[string]string) error {
	conn, ch, err := openChannel(queue, exchange, routingKey)
	if err != nil {
		return err
	}
	defer conn.Close()
	defer ch.Close()

	table := amqp.Table{}
	for k, v := range headers {
		table[k] = v
	}
	return ch.PublishWithContext(ctx, exchange, routingKey, false, false, amqp.Publishing{
		Headers:     table,
		ContentType: "text/plain",
		Body:        []byte(message),
	})
}

func consume(ctx context.Context, queue, exchange, routingKey string, timeout time.Duration, downstreamURL string) (map[string]any, error) {
	conn, ch, err := openChannel(queue, exchange, routingKey)
	if err != nil {
		return nil, err
	}
	defer conn.Close()
	defer ch.Close()

	if err := ch.Qos(1, 0, false); err != nil {
		return nil, fmt.Errorf("qos: %w", err)
	}
	deliveries, err := ch.Consume(queue, "", false, false, false, false, nil)
	if err != nil {
		return nil, fmt.Errorf("consume: %w", err)
	}

	select {
	case d, ok := <-deliveries:
		if !ok {
			return nil, fmt.Errorf("delivery channel closed")
		}
		rawHeaders := make(map[string]string, len(d.Headers))
		for k, v := range d.Headers {
			switch val := v.(type) {
			case nil:
			case string:
				rawHeaders[k] = val
			case []byte:
				rawHeaders[k] = string(val)
			default:
				rawHeaders[k] = fmt.Sprint(val)
			}
		}
		result := map[string]any{
			"message": string(d.Body),
			"headers": rawHeaders,
		}
		if downstreamURL != "" {
			if downstream := common.FetchDownstream(ctx, downstreamURL); downstream != nil {
				result["downstream_headers"] = downstream
			}
		}
		if err := d.Ack(false); err != nil {
			return nil, fmt.Errorf("ack: %w", err)
		}
		return result, nil
	case <-time.After(timeout):
		return nil, errNoMessage
	case <-ctx.Done():
		return nil, ctx.Err()
	}
}

func writeJSON(w http.ResponseWriter, status int, body any) {
	w.Header().Set("Content-Type", "application/json")
	w.WriteHeader(status)
	json.NewEncoder(w).Encode(body)
}
