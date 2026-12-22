#!/bin/sh
# 在无外网的 OxiDNS 容器里实际加载文件，静态 check 无法发现所有正则编译错误。
set -eu
{
    echo "plugins:"
    for route in bulk cn fast; do
        echo "  - tag: $route"
        echo "    type: sequence"
        echo '    args: [{exec: "reject NXDOMAIN"}]'
    done
    cat <<'YAML'
  - tag: routing
    type: sequence
    args:
YAML
    sed 's/^/      /' /etc/oxidns/rules/sequence.yaml
    cat <<'YAML'
      - exec: "reject NXDOMAIN"
  - tag: test_dns
    type: udp_server
    args:
      listen: "127.0.0.1:53"
      entry: routing
YAML
} >/tmp/check.yaml

oxidns start -c /tmp/check.yaml -d /tmp >/tmp/check.log 2>&1 &
pid=$!
trap 'kill "$pid" 2>/dev/null || true; wait "$pid" || true' EXIT
for attempt in $(seq 1 50); do
    if grep -q 'OxiDNS server started successfully' /tmp/check.log; then
        exit 0
    fi
    kill -0 "$pid" 2>/dev/null || break
    sleep 0.2
done
cat /tmp/check.log
exit 1
