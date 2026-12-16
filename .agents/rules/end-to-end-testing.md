# End-to-End

* To run the tests associated to an end to end scenario use the document [run the tests](../../docs/execute/run.md).
* In system-tests scenario lifecycles: once components are ready, the test setup_* methods run to trigger trace generation via the weblog. Traces are captured by validation interfaces. Then containers shut down, and test methods run to validate the captured traces.
* You can find information about the end-to-end weblogs in the [end-to-end weblog specification](../../docs/understand/weblogs/end-to-end_weblog.md).
* All new weblog endpoints MUST be listed in the "Endpoints" section of the [end-to-end weblog specification](../../docs/understand/weblogs/end-to-end_weblog.md).
* To know about all the end-to-end weblogs available on system-tests, list all docker files in the folder [weblog folder](../../utils/build/docker). This is the pattern to discover them: "utils/build/docker/<language>/<weblog_name>.Dockerfile".
* A new end-to-end weblog must be referenced in the document [build script documentation](../../docs/execute/build.md).
* A new weblog must put OS packages and fixed app dependencies in a `<weblog>.base.Dockerfile`. Add a target in the library `docker-bake.hcl`. The weblog Dockerfile must start with `FROM system_tests_base_`. Read [Update Docker images](../../docs/edit/update-docker-images.md).
* if you create a new end to end weblog, create it always with one example endpoint and the MANDATORY endpoint '/healthcheck'. Check other weblogs to know the reponse format for the healthcheck endpoint. You don't need to validate this endpoint on any tests, the validation is performed by the core, to know if the scenario is ready.
* if you craete a new end to end weblog you always must to show a list of the end to end endpoints that are registered on system-tests, reading the section "Endpoints" of the [end-to-end weblog specification](../../docs/understand/weblogs/end-to-end_weblog.md). Ask to the user if he wants to implement one or more endpoints of the list in the new weblog.
* After creating a new end to end weblog ALWAYS check the compatible scenarios on [workflow datada](../../utils/scripts/ci_orchestrators/workflow_data.py) using the method "_is_supported".
* The end to end scenario test cases use the "weblog" object defined in the python file [weblog object](../../utils/_weblog.py) to make request to the endpoints (weblog.request, weblog.get, weblog.post, etc).
* To know how to add a new end to end tests case use the document [how to add a new end to end test](../../docs/edit/add-new-test.md).
* The logs folder structure for the end to end scenarios is explained in the document [logs folder structure end to end scenarios](../../docs/execute/logs.md).
* CRITICAL BUILD COMMAND: When providing build commands for end-to-end weblogs, ALWAYS use the correct format: `./build.sh <language> -w <weblog-variant>` (e.g., `./build.sh java -w spring-boot`, `./build.sh python -w flask-poc`, `./build.sh nodejs -w express4`). NEVER use `./build.sh <weblog-variant>` without the language parameter. The language parameter is MANDATORY. The correct syntax is documented in [build script documentation](../../docs/execute/build.md).
* End to End scenarios store and validate messages:
  * Intercepted between instrumented application (instrumented by library/datadog tracer) and datadog agent. these messages are stored as json files in the logs folder: logs_<scenario_name>/interfaces/library. These intercepted json messages are parsed and validated using the "library interface" implemented as class "LibraryInterfaceValidator" in the [Libray interface core implementation](../../utils/interfaces/_library/core.py). For details use the [library interface](../../docs/edit/library-interface-validation-methods.md) documentation.
  * Sent to the datadog backend (by the agent, or by an agentless library), received by the mocked backend. These messages are stored as json files in the logs folder: logs_<scenario_name>/interfaces/mocked_backend. They are parsed and validated using the "mocked backend interface" implemented as class "_MockedBackendInterfaceValidator" in the [mocked backend interface implementation](../../utils/interfaces/_mocked_backend.py). For details use the [mocked backend interface](../../docs/edit/mocked-backend-interface-validation-methods.md) documentation.
* The library interface and mocked backend interface are instantiated as singleton in [validation interfaces](../../utils/interfaces/__init__.py) and they can be used by the end to end test cases as following example:

```python
from utils import interfaces, weblog, scenarios

@scenarios.scenario
class my_test_class:
    def setup_mytestcase(self):
        # The system-tests framework will execute the setup method before the test method
        weblog.request("/url_that_perform_and_action_and_generate_traces_to_be_intercepted")

    def test_mytestcase(self):
        # The traces/messages should be generated in the setup method and intercepted by the library or mocked backend interfaces and stored in the log folder
        # Use the interfaces instances to validate the json intercepted messages
        interfaces.library.<validation method>
        interfaces.mocked_backend.<validation method>
```

* The `SchemaValidator` class from the [schema validators](../../tests/schemas/utils/schemas_validators.py) can help validate messages under `logs_<scenario_name>/interfaces`.
* BEST PRACTICE: When using interface validation methods, store the response object from the setup method (e.g., `self.response = weblog.get("/")`) and pass it as the request parameter (e.g., `interfaces.library.get_traces(request=self.response)`) to filter validation to that specific request, making tests more precise and reliable.
* if the user wants to create a new scenario, you MUST validate or ask to the user the context if this scenario is for: end to end, parametric, kubernetes or ssi.
* If the user wants to create a new end-to-end scenario or you are going to plan a new end-to-scenario creation, you MUST first search for existing scenarios in [scenario modules](../../utils/_context/_scenarios) with similar configurations (same or similar weblog_env, agent_env, or app_env variables). If an existing scenario matches the user's wanted configurations, ALWAYS suggest using it first.
* A new scenario is a class defined in a file of [scenario modules](../../utils/_context/_scenarios), instantiated without arguments in the `_Scenarios` class of [scenarios](../../utils/_context/_scenarios/__init__.py). After adding it, verify that the scenario has been properly registered.
* After adding a new end to end scenario ask to the user if needs help to include the scenario in the CI GitHub Workflow.
* A new end to end scenario gets its step in [github end to end ci](../../.github/workflows/run-end-to-end.yml) when you run `./format.sh`: this file is generated from `.github/workflows/run-end-to-end.template`, never edit it by hand. Use [workflow datada](../../utils/scripts/ci_orchestrators/workflow_data.py) to check where the new scenario runs on Github CI.

### Debugging/Troubleshooting end-to-end tests/scenarios

The different choices to debug the tests/scenario are documented on these docuemnts:

* [sleep mode](../../docs/execute/run.md): Use the '--sleep' parameter to spawn components (start containers), but do nothing (keep the components alive without launching the tests).
* [replay mode](../../docs/execute/replay.md): The replay mode reuses a previously executed test scenario to skip environment setup and rerun only the test methods, drastically speeding up iterations during system test development.
* [run individual tests](../../docs/understand/architecture.md): Run individual tests
* [user logger](../../docs/edit/README.md#using-logger): How to add more log traces in your code.
* [troubleshooting](../../docs/execute/troubleshooting.md): Activate tracer debug, change pytest log level, common issues.
* [log folder structure](../../docs/execute/logs.md): Understand the log folder structure.

#### Common steps to debug a test failure
1. if failure is in CI, the user should get the log folder and extract it into system-tests root folder (with the name 'logs_<scenario_name>')
2. Run in 'replay mode': './run.sh <SCENARIO_NAME> --replay to reproduce locally'
3. Add more traces, using 'user logger'.
4. Dig inside the logs folder, check 'log folder structure'
5. 'activate tracer debug'

### Testing custom version of the tracer (binaries folder)
* If you need how to test custom version of the tracer or how the binaries folder works read this documentation: [binaries folder](../../docs/execute/binaries.md)

### the chicken or the egg dilemma: Troubleshooting end-to-end tests/scenarios between a branch in the tracer and system-tests (main or specific branch)
* If the user has a branch in tracer that would break the main system-tests branch, you can use this documentation to guide the user: [enable test](../../docs/edit/enable-test.md#alternative-approaches) and [target branch selection](../../docs/CI/system-tests-ci.md#target-branch-selection)