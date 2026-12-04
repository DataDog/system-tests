#!/usr/bin/env bash
# THROWAWAY PROBE, NOT FOR MERGE: can podman run containers on this GitLab runner (no dind)?
# Runs every step, rootless (user podman) then rootful (root), and prints a summary table.
# Runs in registry.ddbuild.io/images/mirror/podman/stable:v5.8.2 (quay.io/podman/stable, Fedora).
set -u

IMG=registry.ddbuild.io/images/mirror/busybox:1.37.0
RESULTS=()

# step <mode> <name> <command...>: run, print the output, record PASS/FAIL and the last output line
step() {
    local mode=$1 name=$2 out rc
    shift 2
    echo -e "\n=== [$mode] $name: $*"
    if declare -F "$1" >/dev/null; then out=$("$@" 2>&1); else out=$(timeout 300 "$@" 2>&1); fi
    rc=$?
    echo "$out"
    if [ $rc -eq 0 ]; then
        RESULTS+=("$mode|$name|PASS|")
    else
        RESULTS+=("$mode|$name|FAIL (rc=$rc)|$(echo "$out" | grep -v '^[[:space:]]*$' | tail -n 1 | cut -c1-160)")
    fi
}

echo "=== Diagnostics"
id
uname -r
grep -E '^(CapEff|CapBnd|Seccomp|Seccomp_filters|NoNewPrivs)' /proc/self/status
for f in /proc/sys/user/max_user_namespaces /proc/sys/kernel/unprivileged_userns_clone \
    /proc/sys/kernel/apparmor_restrict_unprivileged_userns; do
    echo "$f: $(cat "$f" 2>&1)"
done
ls -l /dev/net/tun /dev/fuse 2>&1
echo "cgroup fs: $(stat -fc %T /sys/fs/cgroup)"
echo "cgroup.controllers: $(cat /sys/fs/cgroup/cgroup.controllers 2>&1)"
echo "cgroup.subtree_control: $(cat /sys/fs/cgroup/cgroup.subtree_control 2>&1)"
echo "masked/read-only /proc paths:"
grep -E ' /proc/' /proc/mounts
grep -E '^(processor|model name)' /proc/cpuinfo | sort | uniq -c | head -3
grep MemTotal /proc/meminfo
podman --version

# short names never prompt (registry.ddbuild.io only: docker.io/quay.io are blocked by the egress ACL)
cat > /etc/containers/registries.conf <<'EOF'
unqualified-search-registries = ["registry.ddbuild.io"]
short-name-mode = "permissive"
EOF

mkdir -p /tmp/ctx /tmp/xdg-podman
chown podman:podman /tmp/xdg-podman
chmod 700 /tmp/xdg-podman
printf 'FROM %s\nRUN echo built > /built.txt\n' "$IMG" > /tmp/ctx/Dockerfile
chmod -R a+rX /tmp/ctx

# rootless runs as the image's podman user (uid 1000, subuids in /etc/subuid). A script, not a function, for timeout.
printf '#!/bin/sh\nexec runuser -u podman -- env HOME=/home/podman XDG_RUNTIME_DIR=/tmp/xdg-podman "$@"\n' \
    > /usr/local/bin/as_podman
chmod 755 /usr/local/bin/as_podman

step root "unshare -Ur true" unshare -Ur true
step rootless "unshare -Ur true" as_podman unshare -Ur true
step rootless "newuidmap/newgidmap setuid" bash -c 'ls -l /usr/bin/newuidmap /usr/bin/newgidmap; getcap /usr/bin/newuidmap /usr/bin/newgidmap; grep podman /etc/subuid /etc/subgid'

net_check() {
    local p=("$@")
    "${p[@]}" network create probe-net >/dev/null || return 1
    "${p[@]}" run -d --name probe-srv --network probe-net -p 18080:8080 "$IMG" \
        sh -c 'mkdir -p /w && echo hello-from-srv > /w/index.html && exec httpd -f -p 8080 -h /w' || return 1
    sleep 3
    echo "--- by name from a second container:"
    "${p[@]}" run --rm --network probe-net "$IMG" wget -qO- -T 10 http://probe-srv:8080/ || return 1
    echo "--- published port from the job:"
    curl -fsS -m 10 http://127.0.0.1:18080/ || return 1
}

for mode in rootless rootful; do
    if [ $mode = rootless ]; then P=(as_podman podman); else P=(podman); fi
    if [ $mode = rootless ]; then
        step $mode "podman unshare cat uid_map" "${P[@]}" unshare cat /proc/self/uid_map
    fi
    step $mode "podman info" "${P[@]}" info --format \
        'rootless={{.Host.Security.Rootless}} storage={{.Store.GraphDriverName}} network={{.Host.NetworkBackend}} cgroups={{.Host.CgroupsVersion}}/{{.Host.CgroupManager}} pasta={{.Host.Pasta.Executable}} seccomp={{.Host.Security.SECCOMPEnabled}} kernel={{.Host.Kernel}}'
    step $mode "podman pull" "${P[@]}" pull -q "$IMG"
    step $mode "podman run --rm true" "${P[@]}" run --rm "$IMG" true
    step $mode "podman run --rm true (vfs storage)" "${P[@]}" --root "/tmp/vfs-$mode" --runroot "/tmp/vfs-run-$mode" \
        --storage-driver vfs run --rm "$IMG" true
    step $mode "user network + published port" net_check "${P[@]}"
    "${P[@]}" rm -f probe-srv >/dev/null 2>&1
    "${P[@]}" network rm -f probe-net >/dev/null 2>&1
    step $mode "podman build (one RUN)" "${P[@]}" build -t probe-build /tmp/ctx
done
chmod -R a+rwX /tmp/vfs-rootless 2>/dev/null  # vfs root of the podman user, so the job can clean up

echo -e "\n=== SUMMARY ($(uname -r), CI_RUNNER_DESCRIPTION=${CI_RUNNER_DESCRIPTION:-?})"
printf '%-9s | %-36s | %-12s | %s\n' mode step result error
printf '%s\n' "${RESULTS[@]}" | while IFS='|' read -r m n r e; do
    printf '%-9s | %-36s | %-12s | %s\n' "$m" "$n" "$r" "$e"
done
