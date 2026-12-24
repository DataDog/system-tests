<?php

function messaging_request_headers()
{
    if (empty($_GET['headers'])) {
        return [];
    }
    $headers = json_decode($_GET['headers'], true);
    if (!is_array($headers)) {
        throw new InvalidArgumentException('headers must be a JSON object');
    }
    return messaging_string_headers($headers);
}

function messaging_string_headers(array $headers)
{
    $strings = [];
    foreach ($headers as $name => $value) {
        if (is_scalar($value)) {
            $strings[(string)$name] = (string)$value;
        }
    }
    return $strings;
}

function messaging_call_downstream($url)
{
    $ch = curl_init($url);
    curl_setopt($ch, CURLOPT_RETURNTRANSFER, true);
    curl_setopt($ch, CURLOPT_TIMEOUT, 10);
    $body = curl_exec($ch);
    $error = curl_error($ch);
    curl_close($ch);
    if ($body === false) {
        throw new RuntimeException("Downstream call to $url failed: $error");
    }
    return json_decode($body, true);
}

function messaging_json(array $data)
{
    header('Content-Type: application/json');
    echo json_encode($data);
}

function messaging_route($prefix, array $handlers)
{
    $path = isset($_SERVER['PATH_INFO']) ? rtrim($_SERVER['PATH_INFO'], '/') : '';
    if (!isset($handlers[$path])) {
        http_response_code(404);
        echo "Not found: /$prefix$path";
        return;
    }
    try {
        $handlers[$path]();
    } catch (Throwable $e) {
        error_log("Endpoint /$prefix$path failed: $e");
        http_response_code(500);
        messaging_json(['error' => $e->getMessage()]);
    }
}
