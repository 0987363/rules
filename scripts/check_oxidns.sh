#!/bin/sh
# 在无外网的 OxiDNS 容器里实际加载文件，静态 check 无法发现所有正则编译错误。
set -eu
cat >/tmp/check.yaml <<'YAML'
include:
  - /etc/oxidns/rules/rules.yaml
plugins:
  - tag: routing
    type: sequence
    args:
      - exec: "jump rules_dns"
      - matches: "mark 10001"
        exec: "reject NXDOMAIN"
      - matches: "mark 10002"
        exec: "reject REFUSED"
      - exec: "reject SERVFAIL"
  - tag: test_dns
    type: udp_server
    args:
      listen: "127.0.0.1:53"
      entry: routing
YAML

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
