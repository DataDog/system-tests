System tests allow developers define scenarios and ensure datadog libraries produce consistent telemetry (that is, traces, metrics, profiles, etc...). This "edit" section addresses the following use-cases:

1. Adding a new test (maybe to support a new or existing feature)
2. Modifying an existing test, whether that's modifying the test client (test*.py files) or the weblog and/or parametric apps that serve the test client requests)
3. Enabling/disabling tests for libraries under various conditions

**Note: Anytime you make changes and open a PR, re-run the linter**: [format.md](./format.md)

To make changes, you must be able to run tests locally. Instructions for running **end-to-end** tests can be found [here](../execute/README.md#run-tests) and for **parametric**, [here](../understand/scenarios/parametric.md#running-the-tests).

**Note**

For information on contributing to specifically **parametric** scenario, see [parametric contributing](./parametric_contributing.md).

**Callout**

You'll commonly need to run unmerged changes to your library against system tests (e.g. to ensure the feature is up to spec). Instructions for testing against unmerged changes can be found in [enable-test.md](./enable-test.md).

## Index

**Start here:** [components-api.md](./components-api.md): what a test imports (`utils.components`) and how to use it.

1. [add-new-test.md](./add-new-test.md): Add a new test
2. [scenarios.md](./scenarios.md): Add a new scenario
3. [format.md](./format.md): Use the linter
4. [features.md](./features.md): Mark tests for the feature parity dashboard
5. [enable-test.md](./enable-test.md): Enable a test
6. [skip-tests.md](./skip-tests.md): Disable tests
7. [manifest.md](./manifest.md): How tests are marked as enabled or disabled for libraries
8. [Troubleshooting](../execute/troubleshooting.md): Tips for debugging
9. [Logging](#using-logger): Adding log output to tests
10. [iast-validations.md](./iast-validations.md): Mark tests with vulnerabilities
10. [update-docker-images.md](./update-docker-images.md): Modify test app docker images
12. [remote-config.md](./remote-config.md): Write remote config tests
13. [versions.md](./versions.md): Version specification guidelines
15. [flushing.md](./flushing.md): How data flushing works and implementing `/flush`

### Interface validation API reference

These documents cover the APIs you use in test assertions. Tests reach them through `utils.components` (see [components-api.md](./components-api.md#if-you-know-the-previous-api)):

- [library-interface-validation-methods.md](./library-interface-validation-methods.md): Validating tracer-to-agent traces
- [mocked-backend-interface-validation-methods.md](./mocked-backend-interface-validation-methods.md): Validating what is sent to the backend

## Using `logger`

When a test fails, having the good information in the output makes all the difference. There is a sweet spot between no info and too much info, use your common sense!

```python
from utils import logger

...

logger.debug("Try to find span with ...")
logger.info("Found span with ...")
logger.error("Span is missing ...")
```

You can change log level in `pytest.ini`. About levels, here is the key principle:

* INFO => useful to understand what's happening on agent, backend ...
* DEBUG => useful to understand what's happening on test itself.

---

## See also

- [Running tests](../execute/README.md) -- how to build and run scenarios
- [Scenarios](../understand/scenarios/README.md) -- understanding the different scenario types
- [Weblogs](../understand/weblogs/README.md) -- the test applications and their endpoints
- [Manifests](./manifest.md) -- the primary mechanism for test activation per library
- [Back to documentation index](../README.md)
