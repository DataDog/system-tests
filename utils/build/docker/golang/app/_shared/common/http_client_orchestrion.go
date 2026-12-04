// Unless explicitly stated otherwise all files in this repository are licensed
// under the Apache License Version 2.0.
// This product includes software developed at Datadog (https://www.datadoghq.com/).
// Copyright 2024 Datadog, Inc.

//go:build orchestrion

package common

import (
	"net/http"
	"time"
)

func httpClient() *http.Client {
	return http.DefaultClient
}

func downstreamClient() *http.Client {
	return &http.Client{Timeout: 10 * time.Second}
}
