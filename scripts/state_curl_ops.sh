#!/usr/bin/env bash
# ==============================================================================
# SEAgent 1.0 机器人状态与遥测 curl 运维快捷脚本
#
# 环境变量（可选）：
#   export SEAGENT_URL="http://localhost:8890"
#   export SEAGENT_ROS_TELEMETRY_TOKEN="实机 ROS 模式下启用遥测鉴权时填此处 (X-ROS-Telemetry-Token)"
#   export SEAGENT_ROS_OPERATOR_TOKEN="实机 ROS 模式下访问 /api/dev/gateway/* 时填此处 (X-ROS-Operator-Token)"
#
# 注意：
#   - INTERNAL_BETA 模式下，后端会以 HTTP 403 锁定 POST /api/robot/set-state-info 与 /api/dev/*。
#
# 用法示例：
#   bash scripts/state_curl_ops.sh telemetry
#   bash scripts/state_curl_ops.sh gateway
#   bash scripts/state_curl_ops.sh drivers
#   bash scripts/state_curl_ops.sh time
#   bash scripts/state_curl_ops.sh set OBSROV-75-001 '{"vision_status":"normal","water_turbidity":2.5}'
#   bash scripts/state_curl_ops.sh set-safe LROV-150-002 1439 '{"vision_status":"normal"}'
# ==============================================================================
set -euo pipefail

BASE_URL="${SEAGENT_URL:-http://localhost:8890}"
PYTHON_BIN="${SEAGENT_PYTHON:-/home/muzhaoyang/.venvs/seagent1.0/bin/python}"
if [[ ! -x "${PYTHON_BIN}" ]]; then
  PYTHON_BIN="$(command -v python3 || command -v python)"
fi

TELEMETRY_AUTH_ARGS=()
if [[ -n "${SEAGENT_ROS_TELEMETRY_TOKEN:-}" ]]; then
  TELEMETRY_AUTH_ARGS=(-H "X-ROS-Telemetry-Token: ${SEAGENT_ROS_TELEMETRY_TOKEN}")
fi

OPERATOR_AUTH_ARGS=()
if [[ -n "${SEAGENT_ROS_OPERATOR_TOKEN:-}" ]]; then
  OPERATOR_AUTH_ARGS=(-H "X-ROS-Operator-Token: ${SEAGENT_ROS_OPERATOR_TOKEN}")
fi

build_set_payload() {
  local robot_id="$1"
  local params_json="$2"
  local expected_version="${3:-}"
  "${PYTHON_BIN}" -B -c '
import json, sys

robot_id = sys.argv[1]
params_raw = sys.argv[2]
expected_raw = sys.argv[3] if len(sys.argv) > 3 else ""

try:
    params = json.loads(params_raw)
except json.JSONDecodeError as exc:
    raise SystemExit(f"PARAMS_JSON 解析失败: {exc}")
if not isinstance(params, dict) or not params:
    raise SystemExit("PARAMS_JSON 必须为非空 JSON 对象")

payload = {"robot_name": robot_id, "params": params}
if expected_raw != "":
    try:
        expected_version = int(expected_raw)
    except ValueError:
        raise SystemExit("EXPECTED_VERSION 必须是非负整数")
    if expected_version < 0:
        raise SystemExit("EXPECTED_VERSION 必须是非负整数")
    payload["expected_version"] = expected_version

print(json.dumps(payload, ensure_ascii=False))
' "${robot_id}" "${params_json}" "${expected_version}"
}

CMD="${1:-help}"

case "${CMD}" in
  telemetry)
    curl -sS "${BASE_URL}/api/telemetry"
    echo
    ;;
  gateway)
    curl -sS ${OPERATOR_AUTH_ARGS[@]+"${OPERATOR_AUTH_ARGS[@]}"} "${BASE_URL}/api/dev/gateway/telemetry"
    echo
    ;;
  drivers)
    curl -sS ${OPERATOR_AUTH_ARGS[@]+"${OPERATOR_AUTH_ARGS[@]}"} "${BASE_URL}/api/dev/gateway/drivers"
    echo
    ;;
  time)
    curl -sS "${BASE_URL}/api/time/current"
    echo
    ;;
  set)
    ROBOT_ID="${2:?请传入机器人单机编号，如 OBSROV-75-001}"
    PARAMS_JSON="${3:?请传入 JSON 格式的 params，如 '{\"vision_status\":\"normal\"}'}"
    PAYLOAD="$(build_set_payload "${ROBOT_ID}" "${PARAMS_JSON}")"
    curl -sS -X POST "${BASE_URL}/api/robot/set-state-info" \
      -H "Content-Type: application/json" \
      ${TELEMETRY_AUTH_ARGS[@]+"${TELEMETRY_AUTH_ARGS[@]}"} \
      -d "${PAYLOAD}"
    echo
    ;;
  set-safe)
    ROBOT_ID="${2:?请传入机器人单机编号，如 LROV-150-002}"
    EXPECTED_VER="${3:?请传入该机器人当前的单机整数版本号 version，如 1439}"
    PARAMS_JSON="${4:?请传入 JSON 格式的 params，如 '{\"vision_status\":\"normal\"}'}"
    PAYLOAD="$(build_set_payload "${ROBOT_ID}" "${PARAMS_JSON}" "${EXPECTED_VER}")"
    curl -sS -X POST "${BASE_URL}/api/robot/set-state-info" \
      -H "Content-Type: application/json" \
      ${TELEMETRY_AUTH_ARGS[@]+"${TELEMETRY_AUTH_ARGS[@]}"} \
      -d "${PAYLOAD}"
    echo
    ;;
  *)
    echo "用法:"
    echo "  bash $0 telemetry                                      # 查看 ROS 实时遥测快照 (GET /api/telemetry)"
    echo "  bash $0 gateway                                        # 查看网关集群遥测 (GET /api/dev/gateway/telemetry)"
    echo "  bash $0 drivers                                        # 查看已注册机器人驱动 (GET /api/dev/gateway/drivers)"
    echo "  bash $0 time                                           # 查看系统当前时间 (GET /api/time/current)"
    echo "  bash $0 set <ROBOT_ID> '<PARAMS_JSON>'                 # 增量更新某台机器人状态 (POST /api/robot/set-state-info)"
    echo "  bash $0 set-safe <ROBOT_ID> <VERSION> '<PARAMS_JSON>'  # 带单机乐观锁版本号安全更新"
    ;;
esac
