Whether it's adding a new test or modifying an existing test, a moderate amount of effort will be required. The instructions below cater to end-to-end tests, refer to [the parametric contributing doc](/docs/edit/parametric_contributing.md)for parametric-specific instructions.

Once the changes are complete, post them in a PR.

#### Notes
* Each test class tests only one feature (see [the doc on features](./features.md))
* A test class can have several tests
* If an RFC for the feature exists, you must use the decorator `rfc` decorator:
```python
from utils import rfc


@rfc("http://www.claymath.org/millennium-problems")
class Test_Millenium:
    """ Test on small details """
```

In most cases, you'll only need to add a new test class or function. But if you need to add a new scenario, refer to [scenarios.md](./scenarios.md).

---

Tests live under the `tests/` folder. You may need to add a new file to this folder, or a new directory + file to this folder. Alternatively, you may add a test to an existing file, if it makes sense. Tests are structured like so, e.g. `tests/test_some_feature.py`:

```python
class Test_Feature():
    def optional_test_setup(self):
        my_var = 1
    def test_feature_detail(self):
        assert my_var + 1 == 2
```

## Weblog Requests and Interface Validation

The weblog apps are responsible for generating instrumentation. Your test should send a request to the weblog and inspect the response. There are various endpoints on weblogs for performing dedicated behaviors (e.g, starting a span, etc). When writing a new test, you might use one of the existing endpoints or create a new one if needed.

To validate the response from the weblog and ensure data flows correctly through the system, system-tests records the data at different stages of the pipeline. Tests import the components their scenario starts from `utils.components`: requests go through `weblog.live` in `setup_*` methods, and `test_*` methods read the records. See [components-api.md](./components-api.md) for the full picture.

### Records Overview

```python
from utils.components import weblog, agent

class Test_Feature():
    def setup_feature_detail(self):
        self.r = weblog.live.get("/url")

    def test_feature_detail(self):
        """ tests an awesome feature """
        # Validate data at tracer-to-agent level
        weblog.record.traces.validate_spans(self.r, validator=lambda span: span["meta"]["http.method"] == "GET")

        # Validate data at agent-to-backend level
        agent.record.assert_trace_exists(self.r)
```

### Available Records

1. **Weblog record (`weblog.record`)** - What the weblog's library sent to the Datadog Agent, grouped by product (`traces`, `appsec`, `telemetry`, `remote_config`, `profiling`)
   - Intercepts raw tracer output before agent processing
   - Perfect for validating span content, AppSec events, telemetry, and remote configuration
   - See detailed methods: [Library Interface Validation Methods](./library-interface-validation-methods.md)

2. **Agent record (`agent.record`)** - What the agent sent to the Datadog Backend (raw requests from any sender: `mocked_backend.record`)
   - Receives data after agent processing (sampling, aggregation, transformation)
   - Ideal for validating metrics, stats, processed traces, and agent forwarding behavior
   - See detailed methods: [Mocked Backend Interface Validation Methods](./mocked-backend-interface-validation-methods.md)


### Common Validation Patterns

#### Basic Trace Validation
```python
def test_basic_tracing(self):
    r = weblog.live.get("/")

    # Ensure trace exists at library level
    weblog.record.traces.assert_trace_exists(r)

    # Validate specific span tags
    weblog.record.traces.add_span_tag_validation(r, tags={"http.method": "GET"})
```

#### AppSec Event Validation
```python
def test_waf_attack_detection(self):
    r = weblog.live.get("/", headers={"X-Attack": "' OR 1=1--"})

    # Validate WAF attack detection at library level
    weblog.record.appsec.assert_waf_attack(r, rule="sqli-detection")

    # Ensure AppSec data reaches agent
    def appsec_validator(span, appsec_data):
        return "triggers" in appsec_data

    weblog.record.appsec.validate_one_appsec(r, appsec_validator)
```

#### Custom Validation with Validators
```python
def test_custom_span_validation(self):
    r = weblog.live.get("/custom-endpoint")

    def service_validator(span):
        return span.get("service") == "my-custom-service"

    weblog.record.traces.validate_spans(r, validator=service_validator)
```

### Data Flow Understanding

Understanding where each record captures data helps you choose the right one:

```
[Tracer] → [Agent] → [Backend] → [APIs]
    ↑          ↑          ↑
weblog     agent     mocked_backend
.record    .record   .record
```

- **`weblog.record`**: Raw tracer output, before any agent processing
- **`agent.record`**: Processed data being sent to backend (sampled, aggregated)
- **`mocked_backend.record`**: Every request the backend received

Sometimes you need to [skip a test](./skip-tests.md):

```python
from utils import context, bug
from utils.components import weblog


class Test_Feature():

    def setup_feature_detail(self):
        self.r = weblog.live.get("/url")

    @bug(library="ruby", reason="APPSEC-123")
    def test_feature_detail(self):
        """ tests an awesome feature """
        weblog.record.traces.validate_spans(self.r, validator=lambda span: span["meta"]["http.method"] == "GET")
```

You'll need to build the images at least once, so if you haven't yet, run the `build` command. After the first build, you can just re-run the tests using the `run` command.

- build: `build.sh <library_name> [options...]`, see [build documentation](../execute/build.md) for more info
- run: `./run.sh tests/test_some_feature.py::Test_Feature::test_feature_detail`, see [run documentation](../execute/run.md) for more info

You now have the basics. Expect to dive into the test internals, but feel free to ask for help on slack at [#apm-shared-testing](https://dd.slack.com/archives/C025TJ4RZ8X)
