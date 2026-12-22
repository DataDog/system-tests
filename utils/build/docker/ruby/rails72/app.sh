#!/bin/bash

exec bundle exec puma -b tcp://0.0.0.0 -p 7777 -w "${SYSTEM_TESTS_PUMA_WORKERS:-1}"
