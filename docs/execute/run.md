`run.sh` accepts several options:

## Run all tests using the DEFAULT scenario

```bash
./run.sh
```

## Run only one file

```bash
./run.sh tests/test_waf.py
```

If the test contains `@scenarios.SCENARIO_NAME` such as `@scenarios.integrations`, then the `./run.sh` needs to be adjusted to the following:

```bash
./run.sh SCENARIO_NAME tests/path_to_test.py

# Example: for @scenarios.integrations in tests/integrations/test_sql.py
./run.sh INTEGRATIONS tests/integrations/test_sql.py
```

## Run only one class, or one method

```bash
./run.sh tests/parametric/test_waf.py::Test_WAFAddresses

# and one method:
./run.sh tests/parametric/test_waf.py::Test_WAFAddresses::test_post_json_value
```

## Run a scenario

Without providing a scenario argument, only the tests without any `@scenario` decorator will be executed. We provide a scenario name to `run.sh` to run tests decorated with the given scenario.

```bash
./run.sh <SCENARIO_NAME>
# e.g, "LIBRARY_CONF_CUSTOM_HEADER_TAGS" to run the LIBRARY_CONF_CUSTOM_HEADER_TAGS scenario
```

## Run a scenario group

You can run a group of scenarios as they are defined in `scenario_groups.yml`

```bash
./run.sh <SCENARIO_GROUP_NAME>
# e.g, "APPSEC_SCENARIOS" to run most of APPSEC scenarios
```

## Force execute disabled tests

Test items are skipped (or not) based on declarations in tests class, using manifest, or @bug/flaky/missing_feature decorators.

You can force a disabled test to execute using the `-F` option, e.g.
`./run.sh MY_SCENARIO -F tests/feature.py::Test_Feature -F tests/feature.py::Test_FeatureEdgeCase`

 A common use-case is if a feature covered by a test is currently in progress for your library. Once progress is complete, follow the [enable-test.md](../edit/enable-test.md) doc to enable the test in CI.

## Skip empty scenarios

The `--skip-empty-scenario` option will deselect all tests if the current scenario contains only disabled tests (see [glossary](../glossary.md) for terminology).

This option can also be activated with the environment variable `SYSTEM_TESTS_SKIP_EMPTY_SCENARIO=True`

## Collect tests and generate reports

With the Python 3.12 runner installed, use `--collect-only` to select tests without configuring
or starting scenario infrastructure. Collection uses the same scenario filtering and manifest
processing as a test run. Reports contain only the selected items, including disabled tests
unless `--skip-empty-scenario` removes the scenario.

```bash
./run.sh DEFAULT --collect-only --scenario-report
./run.sh DEFAULT --collect-only --declaration-report
```

The reports are written to the scenario's log folder as `scenarios.json` and `declarations.json`.
Scenario reports map nodeids to the current scenario. To build a complete map, collect every
registered scenario and merge their reports:

```bash
source venv/bin/activate
python -m utils.scenario_reports
```

This writes `logs_collection/scenarios.json` and fails if any scenario cannot be collected.
Declaration reports remain separate for each scenario because their context can differ.

## Spawn components, but do nothing

```bash
./run.sh <SCENARIO_NAME> --sleep

# play with the weblog, and look inside logs_<scenario_name>/interfaces/ what's happening
```
