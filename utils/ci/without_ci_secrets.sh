#!/usr/bin/env bash
# Run a command without the secrets that the CI platform puts in the environment of every job.
#
# In CI, the test runner fails if a secret is present in its environment (see utils/proxy/scrubber.py).
# Wrap system-tests commands with this script, e.g. utils/ci/without_ci_secrets.sh ./run.sh DEFAULT
#
# Only list here secrets that the CI platform injects on its own, or that the job needs for something else
# than system-tests. Secrets set on purpose for a job must be removed from that job instead.
# * GitLab: CI_JOB_TOKEN, CI_JOB_JWT*, CI_*_PASSWORD, CI_RUNNER_SHORT_TOKEN (set by GitLab), DD_STS_OIDC_TOKEN
#   (id_tokens, for dd-sts), DD_API_KEY (from dd-sts, for datadog-ci, see utils/ci/gitlab/templates.yml)
# * DDCI (GitLab runners of Datadog): every DDCI_* variable, e.g. DDCI_TOKEN_REGISTRY, DDCI_TOKEN_GITRETRIEVER,
#   DDCI_CONVERT_TO_TICINO_TOKENS. system-tests reads none of them.
# * GitHub: ACTIONS_ID_TOKEN_REQUEST_TOKEN/_URL (jobs with id-token: write, for the datadog_ci action)
#
# DDCI_TOKEN_REGISTRY is the only one still needed by the command: the docker credential helper "ci" reads it
# from the environment of the docker client (docker pull/buildx in run.sh) to authenticate to registry.ddbuild.io.
# So when the docker config uses this helper, the command gets a private copy of the docker config, where the
# registries of this helper use the same credentials as a static "auths" entry instead. Everything else in the
# docker config folder (buildx builders, contexts...) is shared with the caller through symlinks. The copy is
# removed when the command ends, whatever the way it ends.

set -eu

unset_args=(
    -u CI_JOB_TOKEN
    -u CI_JOB_JWT
    -u CI_JOB_JWT_V1
    -u CI_JOB_JWT_V2
    -u CI_REGISTRY_PASSWORD
    -u CI_DEPENDENCY_PROXY_PASSWORD
    -u CI_DEPLOY_PASSWORD
    -u CI_RUNNER_SHORT_TOKEN
    -u DD_STS_OIDC_TOKEN
    -u DD_API_KEY
    -u ACTIONS_ID_TOKEN_REQUEST_TOKEN
    -u ACTIONS_ID_TOKEN_REQUEST_URL
)

for name in $(compgen -e); do
    case "${name}" in
        DDCI_*) unset_args+=(-u "${name}") ;;
    esac
done

# name of the docker credential helper that reads DDCI_TOKEN_REGISTRY (docker-credential-ci)
DDCI_CREDENTIAL_HELPER="ci"

source_docker_config="${DOCKER_CONFIG:-${HOME:-}/.docker}"

uses_ddci_helper() {
    [[ -n "${DDCI_TOKEN_REGISTRY:-}" ]] || return 1
    [[ -f "${source_docker_config}/config.json" ]] || return 1
    python3 -I - "${source_docker_config}/config.json" "${DDCI_CREDENTIAL_HELPER}" <<'PY'
import json, sys
with open(sys.argv[1], encoding="utf-8") as f:
    helpers = json.load(f).get("credHelpers") or {}
sys.exit(0 if sys.argv[2] in helpers.values() else 1)
PY
}

if ! uses_ddci_helper; then
    exec env "${unset_args[@]}" "$@"
fi

private_docker_config="$(mktemp -d)"  # mode 0700
trap 'rm -rf "${private_docker_config}"' EXIT

# share everything but config.json. buildx and contexts are created first if missing, so that what the command
# adds there is kept
mkdir -p "${source_docker_config}/buildx" "${source_docker_config}/contexts" 2>/dev/null || true
for entry in "${source_docker_config}"/* "${source_docker_config}"/.[!.]*; do
    [[ -e "${entry}" && "$(basename "${entry}")" != "config.json" ]] || continue
    ln -s "${entry}" "${private_docker_config}/$(basename "${entry}")"
done

# The token is passed through the environment, never on a command line
(
    umask 077
    python3 -I - "${source_docker_config}/config.json" "${private_docker_config}/config.json" \
        "${DDCI_CREDENTIAL_HELPER}" <<'PY'
import base64, json, os, sys

source, target, helper = sys.argv[1:4]
with open(source, encoding="utf-8") as f:
    config = json.load(f)

# same credentials as docker-credential-ci: username "Bearer", the token as secret
auth = base64.b64encode(f"Bearer:{os.environ['DDCI_TOKEN_REGISTRY']}".encode()).decode()
helpers = config.get("credHelpers") or {}
auths = config.setdefault("auths", {})
for registry in [registry for registry, name in helpers.items() if name == helper]:
    del helpers[registry]
    auths[registry] = {"auth": auth}

with open(target, "w", encoding="utf-8") as f:
    json.dump(config, f, indent=2)
PY
)

# The command runs in the background, so that signals received by this script are forwarded to it. Bash makes
# background commands ignore INT and QUIT: restore them. This script exits with the exit code of the command, once
# it has ended, and the private docker config is then removed (EXIT trap).
(
    export DOCKER_CONFIG="${private_docker_config}"
    trap - INT QUIT
    exec env "${unset_args[@]}" "$@"
) &
child=$!
interrupted=0
trap 'interrupted=1; kill -INT "${child}" 2>/dev/null || true' INT
trap 'interrupted=1; kill -TERM "${child}" 2>/dev/null || true' TERM
trap 'interrupted=1; kill -HUP "${child}" 2>/dev/null || true' HUP

set +e
while true; do
    wait "${child}"
    status=$?
    # wait also returns when a trapped signal is received: then wait again, to get the exit code of the command
    [[ "${interrupted}" -eq 1 ]] || break
    interrupted=0
done
exit "${status}"
