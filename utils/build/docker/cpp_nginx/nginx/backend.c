#include <curl/curl.h>
#include <fcntl.h>
#include <microhttpd.h>
#include <stdbool.h>
#include <stdlib.h>
#include <string.h>
#include <strings.h>
#include <signal.h>
#include <stdio.h>
#include <sys/stat.h>
#include <sys/wait.h>
#include <unistd.h>

#define PORT 7778
#define MAX_JSON_SIZE 8192

static struct MHD_Daemon *daemon_;

// Structure to hold header data for JSON construction
struct header_data {
    char *json_buffer;
    size_t buffer_size;
    size_t current_pos;
    bool first_header;
};

// Structure to hold POST data
struct post_data {
    char *data;
    size_t size;
    size_t pos;
    struct MHD_PostProcessor *pp;
};

static ssize_t read_data(void *cls, uint64_t pos, char *buf, size_t max) {
    int fd = (int)(uintptr_t)cls;
    ssize_t num_read = read(fd, buf, max);
    if (num_read == 0) {
        return -1;
    }
    if (num_read < 0) {
        return -2;
    }
    return num_read;
}

static void close_fd(void *cls) {
    close((int)(uintptr_t)cls);
}

// Helper function to escape JSON strings
static void escape_json_string(const char *src, char *dest, size_t dest_size) {
    size_t dest_pos = 0;
    size_t src_len = strlen(src);

    for (size_t i = 0; i < src_len && dest_pos < dest_size - 1; i++) {
        switch (src[i]) {
            case '"':
                if (dest_pos < dest_size - 2) {
                    dest[dest_pos++] = '\\';
                    dest[dest_pos++] = '"';
                }
                break;
            case '\\':
                if (dest_pos < dest_size - 2) {
                    dest[dest_pos++] = '\\';
                    dest[dest_pos++] = '\\';
                }
                break;
            case '\n':
                if (dest_pos < dest_size - 2) {
                    dest[dest_pos++] = '\\';
                    dest[dest_pos++] = 'n';
                }
                break;
            case '\r':
                if (dest_pos < dest_size - 2) {
                    dest[dest_pos++] = '\\';
                    dest[dest_pos++] = 'r';
                }
                break;
            case '\t':
                if (dest_pos < dest_size - 2) {
                    dest[dest_pos++] = '\\';
                    dest[dest_pos++] = 't';
                }
                break;
            default:
                dest[dest_pos++] = src[i];
                break;
        }
    }
    dest[dest_pos] = '\0';
}

static enum MHD_Result header_iterator(void *cls, enum MHD_ValueKind kind,
                                     const char *key, const char *value) {
    struct header_data *data = (struct header_data *)cls;

    char escaped_key[512];
    char escaped_value[1024];

    escape_json_string(key, escaped_key, sizeof(escaped_key));
    escape_json_string(value ? value : "", escaped_value, sizeof(escaped_value));

    // Skip the header unless the full entry, the closing '}' and the NUL
    // terminator all fit in the remaining space, so the buffer is never
    // partially written and current_pos stays consistent.
    size_t needed = strlen(escaped_key) + strlen(escaped_value) + 4;  // "key":"value"
    if (!data->first_header) {
        needed += 1;  // ','
    }
    if (data->current_pos + needed + 2 > data->buffer_size) {
        return MHD_YES;
    }

    data->current_pos += snprintf(data->json_buffer + data->current_pos,
                                data->buffer_size - data->current_pos,
                                "%s\"%s\":\"%s\"",
                                data->first_header ? "" : ",",
                                escaped_key, escaped_value);
    data->first_header = false;

    return MHD_YES;
}

// State for /make_distant_call: headers to forward and the JSON objects reported back.
struct distant_call {
    struct curl_slist *forwarded_headers;
    struct header_data request_json;
    struct header_data response_json;
};

static enum MHD_Result collect_forwarded_header(void *cls, enum MHD_ValueKind kind,
                                                const char *key, const char *value) {
    struct distant_call *call = (struct distant_call *)cls;

    // These describe the nginx -> backend hop, not the outbound call.
    if (strcasecmp(key, "Host") == 0 || strcasecmp(key, "Connection") == 0 ||
        strcasecmp(key, "Content-Length") == 0) {
        return MHD_YES;
    }

    char line[2048];
    snprintf(line, sizeof(line), "%s: %s", key, value ? value : "");
    call->forwarded_headers = curl_slist_append(call->forwarded_headers, line);

    return header_iterator(&call->request_json, kind, key, value);
}

static size_t collect_response_header(char *buffer, size_t size, size_t nitems, void *userdata) {
    size_t len = size * nitems;
    char line[2048];
    size_t n = len < sizeof(line) - 1 ? len : sizeof(line) - 1;
    memcpy(line, buffer, n);
    line[n] = '\0';
    line[strcspn(line, "\r\n")] = '\0';

    // The status line and the final blank line have no colon.
    char *colon = strchr(line, ':');
    if (colon) {
        *colon = '\0';
        char *value = colon + 1;
        while (*value == ' ' || *value == '\t') {
            value++;
        }
        header_iterator(userdata, MHD_HEADER_KIND, line, value);
    }
    return len;
}

static size_t discard_body(char *ptr, size_t size, size_t nmemb, void *userdata) {
    return size * nmemb;
}

static enum MHD_Result queue_text(struct MHD_Connection *connection, unsigned int status, const char *msg) {
    struct MHD_Response *response = MHD_create_response_from_buffer(
        strlen(msg), (void *)msg, MHD_RESPMEM_MUST_COPY);
    enum MHD_Result ret = MHD_queue_response(connection, status, response);
    MHD_destroy_response(response);
    return ret;
}

static enum MHD_Result make_distant_call(struct MHD_Connection *connection) {
    const char *target = MHD_lookup_connection_value(connection, MHD_GET_ARGUMENT_KIND, "url");
    const char *method = MHD_lookup_connection_value(connection, MHD_GET_ARGUMENT_KIND, "method");
    if (!target) {
        return queue_text(connection, 400, "url parameter required");
    }

    struct distant_call call = {
        .forwarded_headers = NULL,
        .request_json = {malloc(MAX_JSON_SIZE), MAX_JSON_SIZE, 0, true},
        .response_json = {malloc(MAX_JSON_SIZE), MAX_JSON_SIZE, 0, true},
    };
    char *body = malloc(3 * MAX_JSON_SIZE);
    if (!call.request_json.json_buffer || !call.response_json.json_buffer || !body) {
        free(call.request_json.json_buffer);
        free(call.response_json.json_buffer);
        free(body);
        return MHD_NO;
    }
    call.request_json.current_pos = snprintf(call.request_json.json_buffer, MAX_JSON_SIZE, "{");
    call.response_json.current_pos = snprintf(call.response_json.json_buffer, MAX_JSON_SIZE, "{");

    MHD_get_connection_values(connection, MHD_HEADER_KIND, collect_forwarded_header, &call);

    long status_code = 0;
    CURLcode res = CURLE_FAILED_INIT;
    CURL *curl = curl_easy_init();
    if (curl) {
        curl_easy_setopt(curl, CURLOPT_URL, target);
        if (method) {
            curl_easy_setopt(curl, CURLOPT_CUSTOMREQUEST, method);
        }
        curl_easy_setopt(curl, CURLOPT_HTTPHEADER, call.forwarded_headers);
        curl_easy_setopt(curl, CURLOPT_HEADERFUNCTION, collect_response_header);
        curl_easy_setopt(curl, CURLOPT_HEADERDATA, &call.response_json);
        curl_easy_setopt(curl, CURLOPT_WRITEFUNCTION, discard_body);
        curl_easy_setopt(curl, CURLOPT_NOSIGNAL, 1L);
        curl_easy_setopt(curl, CURLOPT_TIMEOUT, 10L);
        res = curl_easy_perform(curl);
        curl_easy_getinfo(curl, CURLINFO_RESPONSE_CODE, &status_code);
        curl_easy_cleanup(curl);
    }
    curl_slist_free_all(call.forwarded_headers);

    snprintf(call.request_json.json_buffer + call.request_json.current_pos,
             MAX_JSON_SIZE - call.request_json.current_pos, "}");
    snprintf(call.response_json.json_buffer + call.response_json.current_pos,
             MAX_JSON_SIZE - call.response_json.current_pos, "}");

    char escaped_url[1024];
    escape_json_string(target, escaped_url, sizeof(escaped_url));
    snprintf(body, 3 * MAX_JSON_SIZE,
             "{\"url\":\"%s\",\"status_code\":%ld,\"request_headers\":%s,\"response_headers\":%s}",
             escaped_url, status_code, call.request_json.json_buffer, call.response_json.json_buffer);
    free(call.request_json.json_buffer);
    free(call.response_json.json_buffer);

    if (res != CURLE_OK) {
        free(body);
        return queue_text(connection, 502, curl_easy_strerror(res));
    }

    struct MHD_Response *response = MHD_create_response_from_buffer(
        strlen(body), body, MHD_RESPMEM_MUST_FREE);
    MHD_add_response_header(response, "Content-Type", "application/json");
    enum MHD_Result ret = MHD_queue_response(connection, 200, response);
    MHD_destroy_response(response);
    return ret;
}

static void parse_form_data_to_json(const char *form_data, char *json_buffer, size_t json_size) {
    if (!form_data || !json_buffer || json_size < 50) return;

    size_t json_pos = 0;
    int ret = snprintf(json_buffer, json_size, "{\"payload\":{");
    if (ret < 0 || (size_t)ret >= json_size) {
        json_buffer[0] = '\0';
        return;
    }
    json_pos += ret;

    char *form_copy = strdup(form_data);
    if (!form_copy) {
        snprintf(json_buffer, json_size, "{\"payload\":{}}");
        return;
    }

    char *pair = strtok(form_copy, "&");
    bool first_pair = true;

    while (pair && json_pos < json_size - 10) {
        char *eq = strchr(pair, '=');
        if (eq) {
            *eq = '\0';
            char *key = pair;
            char *value = eq + 1;

            // URL decode value (basic implementation for + and %XX)
            // key should technically be decoded too
            char decoded_value[256];
            size_t i = 0, j = 0;
            while (i < strlen(value) && j < sizeof(decoded_value) - 1) {
                if (value[i] == '+') {
                    decoded_value[j] = ' ';
                } else if (value[i] == '%' && i + 2 < strlen(value)) {
                    // Simple hex decode for %XX
                    char hex[3] = {value[i+1], value[i+2], '\0'};
                    decoded_value[j] = (char)strtol(hex, NULL, 16);
                    i += 2;
                } else {
                    decoded_value[j] = value[i];
                }
                i++;
                j++;
            }
            decoded_value[j] = '\0';

            if (!first_pair) {
                ret = snprintf(json_buffer + json_pos, json_size - json_pos, ",");
                if (ret < 0 || (size_t)ret >= json_size - json_pos) break;
                json_pos += ret;
            }
            first_pair = false;

            // Determine if value is numeric (VERY roughly) or boolean
            if (strcmp(decoded_value, "true") == 0 || strcmp(decoded_value, "false") == 0) {
                ret = snprintf(json_buffer + json_pos, json_size - json_pos,
                              "\"%s\":%s", key, decoded_value);
            } else if (strspn(decoded_value, "0123456789.-") == strlen(decoded_value) && strlen(decoded_value) > 0) {
                ret = snprintf(json_buffer + json_pos, json_size - json_pos,
                              "\"%s\":%s", key, decoded_value);
            } else {
                // should escape quotes too
                ret = snprintf(json_buffer + json_pos, json_size - json_pos,
                              "\"%s\":\"%s\"", key, decoded_value);
            }

            if (ret < 0 || (size_t)ret >= json_size - json_pos) break;
            json_pos += ret;
        }
        pair = strtok(NULL, "&");
    }

    ret = snprintf(json_buffer + json_pos, json_size - json_pos, "}}");
    if (ret < 0 || (size_t)ret >= json_size - json_pos) {
        // Ensure null termination if truncated
        json_buffer[json_size - 1] = '\0';
    }

    free(form_copy);
}

// POST processor iterator callback: just append data
static enum MHD_Result post_iterator(void *cls, enum MHD_ValueKind kind,
                                    const char *key, const char *filename,
                                    const char *content_type,
                                    const char *transfer_encoding,
                                    const char *data, uint64_t off, size_t size) {
    struct post_data *post_info = (struct post_data *)cls;

    if (size == 0) return MHD_YES;

    // Append form field to our data buffer
    size_t needed = post_info->pos + 1 + strlen(key) + 1 + size; // &key=<data>
    if (needed >= post_info->size) {
        return MHD_YES; // Buffer full
    }

    if (post_info->pos > 0) {
        post_info->pos += snprintf(post_info->data + post_info->pos,
                                  post_info->size - post_info->pos, "&");
    }

    post_info->pos += snprintf(post_info->data + post_info->pos,
                              post_info->size - post_info->pos,
                              "%s=", key);

    post_info->pos += snprintf(post_info->data + post_info->pos,
                              post_info->size - post_info->pos, "%.*s", (int)size, data);

    if (post_info->pos >= post_info->size - 1) {
        post_info->pos = post_info->size - 1;
    }
    post_info->data[post_info->pos] = '\0';

    return MHD_YES;
}

static enum MHD_Result answer_to_connection(void *cls, struct MHD_Connection *connection,
                         const char *url, const char *method,
                         const char *version, const char *upload_data,
                         size_t *upload_data_size, void **con_cls)
{
    int ret;
    const char *status_str = MHD_lookup_connection_value(connection, MHD_GET_ARGUMENT_KIND, "status");
    const char *value = MHD_lookup_connection_value(connection, MHD_GET_ARGUMENT_KIND, "value");

    if (strcmp(url, "/read_file") == 0) {
        const char *val = MHD_lookup_connection_value (connection, MHD_GET_ARGUMENT_KIND, "file");
        if (!val) {
            return MHD_NO;
        }

        const int fd = open(val, O_RDONLY);
        if (fd < 0) {
            return MHD_NO;
        }

        struct stat st;
        if (fstat(fd, &st) != 0) {
            close(fd);
            return MHD_NO;
        }
        const size_t file_size = st.st_size;

        struct MHD_Response *response;
        if (file_size == 0) {
            response = MHD_create_response_from_callback(-1, 512, read_data, (void*)(uintptr_t)fd, close_fd);
        } else {
            response = MHD_create_response_from_fd((uint64_t)file_size, fd);
        }

        MHD_add_response_header(response, "Content-Type", "application/octet-stream");
        int ret = MHD_queue_response(connection, 200, response);
        MHD_destroy_response(response);
        return ret;
    }

    if (strcmp(url, "/returnheaders") == 0) {
        char *json_buffer = malloc(MAX_JSON_SIZE);
        if (!json_buffer) {
            return MHD_NO;
        }

        struct header_data data = {
            .json_buffer = json_buffer,
            .buffer_size = MAX_JSON_SIZE,
            .current_pos = 0,
            .first_header = true
        };

        data.current_pos += snprintf(json_buffer, MAX_JSON_SIZE, "{");

        MHD_get_connection_values(connection, MHD_HEADER_KIND, header_iterator, &data);

        data.current_pos += snprintf(json_buffer + data.current_pos,
                                   MAX_JSON_SIZE - data.current_pos, "}");

        struct MHD_Response *response = MHD_create_response_from_buffer(
            data.current_pos, json_buffer, MHD_RESPMEM_MUST_FREE);
        MHD_add_response_header(response, "Content-Type", "application/json");

        int ret = MHD_queue_response(connection, 200, response);
        MHD_destroy_response(response);
        return ret;
    }

    if (strcmp(url, "/make_distant_call") == 0) {
        return make_distant_call(connection);
    }

    if (strcmp(url, "/spawn_child") == 0) {
        const char *sleep_str = MHD_lookup_connection_value(connection, MHD_GET_ARGUMENT_KIND, "sleep");
        const char *crash_str = MHD_lookup_connection_value(connection, MHD_GET_ARGUMENT_KIND, "crash");
        const char *fork_str = MHD_lookup_connection_value(connection, MHD_GET_ARGUMENT_KIND, "fork");

        if (!sleep_str || !crash_str || !fork_str) {
            const char *msg = "sleep, crash, and fork parameters required";
            struct MHD_Response *response = MHD_create_response_from_buffer(
                strlen(msg), (void *)msg, MHD_RESPMEM_PERSISTENT);
            int ret = MHD_queue_response(connection, 400, response);
            MHD_destroy_response(response);
            return ret;
        }

        char *sleep_end = NULL;
        long sleep_val = strtol(sleep_str, &sleep_end, 10);
        if (sleep_end == sleep_str || *sleep_end != '\0' || sleep_val < 0) {
            const char *msg = "sleep must be a non-negative integer";
            struct MHD_Response *response = MHD_create_response_from_buffer(
                strlen(msg), (void *)msg, MHD_RESPMEM_PERSISTENT);
            int ret = MHD_queue_response(connection, 400, response);
            MHD_destroy_response(response);
            return ret;
        }
        int sleep_secs = (int)sleep_val;
        bool do_crash = strcasecmp(crash_str, "true") == 0;
        bool use_fork = strcasecmp(fork_str, "true") == 0;

        if (use_fork) {
            pid_t pid = fork();
            if (pid < 0) {
                const char *msg = "fork failed";
                struct MHD_Response *response = MHD_create_response_from_buffer(
                    strlen(msg), (void *)msg, MHD_RESPMEM_PERSISTENT);
                int ret = MHD_queue_response(connection, 500, response);
                MHD_destroy_response(response);
                return ret;
            }
            if (pid == 0) {
                sleep(sleep_secs);
                if (do_crash) {
                    raise(SIGSEGV);
                }
                _exit(0);
            }
            int wstatus;
            waitpid(pid, &wstatus, 0);
            char buf[128];
            snprintf(buf, sizeof(buf), "Child process %d exited with status %d", pid, WEXITSTATUS(wstatus));
            struct MHD_Response *response = MHD_create_response_from_buffer(
                strlen(buf), buf, MHD_RESPMEM_MUST_COPY);
            int ret = MHD_queue_response(connection, 200, response);
            MHD_destroy_response(response);
            return ret;
        }

        /* exec path: fork + exec a child process */
        {
            pid_t pid = fork();
            if (pid < 0) {
                const char *msg = "fork failed";
                struct MHD_Response *response = MHD_create_response_from_buffer(
                    strlen(msg), (void *)msg, MHD_RESPMEM_PERSISTENT);
                int ret = MHD_queue_response(connection, 500, response);
                MHD_destroy_response(response);
                return ret;
            }
            if (pid == 0) {
                if (do_crash) {
                    execlp("sh", "sh", "-c",
                           sleep_str[0] ? "sleep $0 && kill -SEGV $$" : "kill -SEGV $$",
                           sleep_str, (char *)NULL);
                } else {
                    execlp("sleep", "sleep", sleep_str, (char *)NULL);
                }
                _exit(1);
            }
            int wstatus;
            waitpid(pid, &wstatus, 0);
            char buf[128];
            snprintf(buf, sizeof(buf), "Child process %d exited with status %d", pid, WEXITSTATUS(wstatus));
            struct MHD_Response *response = MHD_create_response_from_buffer(
                strlen(buf), buf, MHD_RESPMEM_MUST_COPY);
            int ret = MHD_queue_response(connection, 200, response);
            MHD_destroy_response(response);
            return ret;
        }
    }

    if (strcmp(url, "/content") != 0 || !status_str || !value)
        return MHD_NO;  // Only respond to the correct URL and if all parameters are present

    int status_code = atoi(status_str);
    if (status_code <= 0)
        return MHD_NO;  // Ensure the status code is a valid positive integer

    const char *tag_value = MHD_lookup_connection_value(connection, MHD_GET_ARGUMENT_KIND, "tag_value");

    // Handle API Security specific cases
    if (tag_value) {
        // Handle payload_in_response_body case - return JSON with form data
        if (strstr(tag_value, "payload_in_response_body") && strcmp(method, "POST") == 0) {
            struct post_data *post_info = (struct post_data *)*con_cls;

            // First call - initialize POST processor
            if (post_info == NULL) {
                post_info = malloc(sizeof(struct post_data));
                if (!post_info) return MHD_NO;

                post_info->data = malloc(8192);
                if (!post_info->data) {
                    free(post_info);
                    return MHD_NO;
                }
                post_info->size = 8192;
                post_info->pos = 0;
                post_info->data[0] = '\0';

                post_info->pp = MHD_create_post_processor(connection, 8192, post_iterator, post_info);
                if (!post_info->pp) {
                    free(post_info->data);
                    free(post_info);
                    return MHD_NO;
                }

                *con_cls = post_info;
                return MHD_YES;
            }

            // Process incoming POST data
            if (*upload_data_size > 0) {
                MHD_post_process(post_info->pp, upload_data, *upload_data_size);
                *upload_data_size = 0;
                return MHD_YES;
            }

            // Final call - generate response
            char *json_response = malloc(MAX_JSON_SIZE);
            if (!json_response) {
                MHD_destroy_post_processor(post_info->pp);
                free(post_info->data);
                free(post_info);
                return MHD_NO;
            }

            parse_form_data_to_json(post_info->data, json_response, MAX_JSON_SIZE);

            struct MHD_Response *response = MHD_create_response_from_buffer(
                strlen(json_response), json_response, MHD_RESPMEM_MUST_FREE);
            MHD_add_response_header(response, "Content-Type", "application/json");

            ret = MHD_queue_response(connection, status_code, response);
            MHD_destroy_response(response);

            MHD_destroy_post_processor(post_info->pp);
            free(post_info->data);
            free(post_info);

            return ret;
        }

        // Handle api_match_AS005 case - add x-option response header
        if (strcmp(tag_value, "api_match_AS005") == 0) {
            const char *x_option = MHD_lookup_connection_value(connection, MHD_GET_ARGUMENT_KIND, "X-option");

            struct MHD_Response *response = MHD_create_response_from_buffer(
                strlen(value), (void*)value, MHD_RESPMEM_MUST_COPY);
            MHD_add_response_header(response, "Content-Type", "text/html");

            if (x_option) {
                MHD_add_response_header(response, "x-option", x_option);
            }

            ret = MHD_queue_response(connection, status_code, response);
            MHD_destroy_response(response);
            return ret;
        }
    }

    const char *page = value;
    struct MHD_Response *response = MHD_create_response_from_buffer(strlen(page), (void*)page, MHD_RESPMEM_MUST_COPY);
    MHD_add_response_header(response, "Content-Type", "text/html");

    const char *content_language = MHD_lookup_connection_value(connection, MHD_GET_ARGUMENT_KIND, "content-language");
    if (content_language) {
        MHD_add_response_header(response, "Content-Language", content_language);
    }

    ret = MHD_queue_response(connection, status_code, response);
    MHD_destroy_response(response);
    return ret;
}

void stop_server(int signum)
{
    if (daemon_)
    {
        MHD_stop_daemon(daemon_);
        daemon_ = NULL;
        printf("Server has been stopped.\n");
    }
    exit(0);
}

int main()
{
    struct sigaction action;
    memset(&action, 0, sizeof(struct sigaction));
    action.sa_handler = stop_server;
    sigaction(SIGINT, &action, NULL);  // Handle SIGINT
    sigaction(SIGTERM, &action, NULL);  // Handle SIGTERM

    curl_global_init(CURL_GLOBAL_DEFAULT);

    // One thread per connection so a slow /make_distant_call (up to a 10s
    // outbound curl) doesn't block healthchecks and other requests.
    daemon_ = MHD_start_daemon(MHD_USE_INTERNAL_POLLING_THREAD | MHD_USE_THREAD_PER_CONNECTION,
                               PORT, NULL, NULL,
                               &answer_to_connection, NULL, MHD_OPTION_END);
    if (!daemon_)
    {
        fprintf(stderr, "Failed to start the daemon.\n");
        return 1;
    }

    printf("Server running on port %d\n", PORT);
    pause();  // Wait for signals

    return 0;
}
