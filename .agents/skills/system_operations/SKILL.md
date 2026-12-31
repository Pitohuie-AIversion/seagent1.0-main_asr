---
name: system_operations
description: Procedures for executing unit tests, starting the local dialogue server, simulating robot telemetry updates via curl, and verifying system artifacts.
---

# System Operations & Verification Skill

This skill explains how to test, run, and update the subsea dialogue application in `/home/muzhaoyang/hs-mzy/SEAgent/seagent1.0-20260831`.

## 1. Environment & Running Tests
* **Python Runtime**: Always use `/home/muzhaoyang/.venvs/seagent1.0/bin/python -B` (read-only virtualenv; never run `pip`/`uv` install or uninstall).
* **Testing Command**: The project uses **pytest** as its primary test runner:
  ```bash
  /home/muzhaoyang/.venvs/seagent1.0/bin/python -B -m pytest -q
  ```
  For a targeted test file or case:
  ```bash
  /home/muzhaoyang/.venvs/seagent1.0/bin/python -B -m pytest path/to/test_file.py::test_specific_case -q
  ```
  > [!NOTE]
  > New `tests/test_*.py` files must be registered in `regression/seagent1/test_scope.yaml` and verified with:
  > `/home/muzhaoyang/.venvs/seagent1.0/bin/python -B -m pytest --collect-only -q tests regression/seagent1 --check-human-reports`
* **Offline Execution**: Keep `TRANSFORMERS_OFFLINE=1` and `HF_HUB_OFFLINE=1` active so local model loading stays offline.

## 2. Running the Server & Port Forwarding
1. Navigate to the project root:
   ```bash
   cd /home/muzhaoyang/hs-mzy/SEAgent/seagent1.0-20260831
   ```
2. Launch the backend (defaults to `PORT=8890`, listening on `http://localhost:8890`):
   ```bash
   /home/muzhaoyang/.venvs/seagent1.0/bin/python -B run.py
   ```
3. To forward the local port for external Web access, run:
   ```bash
   /home/muzhaoyang/.venvs/seagent1.0/bin/python -B port_forward.py
   ```

## 3. Robot State Updates, Telemetry & Curl Operations

There is **no** HTTP `GET /state` or `/api/dev/world-model/snapshot` route on this codebase; `config/state.yaml` is persisted atomically on the server and inspected via the HTTP endpoints below.

### 3.1 Supported HTTP Endpoints
| Route | Method | Auth / Gating | Purpose |
|---|---|---|---|
| `/api/robot/set-state-info` | `POST` | Live ROS mode requires `X-ROS-Telemetry-Token` (`SEAGENT_ROS_TELEMETRY_TOKEN`); `INTERNAL_BETA` returns `403` | Atomic merge update of one robot's state in `config/state.yaml` |
| `/api/telemetry` | `GET` | Public read | Live ROS bridge runtime telemetry (`bridge.runtime_snapshot()`) |
| `/api/dev/gateway/telemetry` | `GET` | Live ROS mode requires `X-ROS-Operator-Token` (`SEAGENT_ROS_OPERATOR_TOKEN`); `INTERNAL_BETA` returns `403` | `RobotGateway.poll_fleet_telemetry()` aggregated view |
| `/api/dev/gateway/drivers` | `GET` | Same as above | Registered robot drivers in `RobotGateway` |
| `/api/time/current` | `GET` | Public read | Server simulated/system current time (`current_time`, `timestamp`) |

### 3.2 `POST /api/robot/set-state-info` Contract & Validation Rules
* **Single-unit resolution (`robot_name` / `status_ref`)**: Resolves via `config/robot_fleet.yaml` (`fleet_units` -> `model_variants` -> `robot_families`). Ambiguous or unknown selectors fail closed with HTTP `400` (`StateSelectorError`). In live ROS mode (`strict_unit=True`), `robot_name` must match an exact `unit_id`.
* **Per-unit optimistic lock (`expected_version`)**: Optional non-negative integer compared against `robots[status_ref].version` (not `store_version`). Mismatch returns HTTP `409` (`StateVersionConflict`, `retryable: true`) without modifying `config/state.yaml`.
* **Server-owned fields (`_SYSTEM_OWNED_FIELDS`)**: `version`, `store_version`, `updated_at`, `update_timestamp`, `_telemetry_source`, and `_observations` are managed by the server and ignored if included in `params`. Timestamps are always stamped from the server clock (`GET /api/time/current`).
* **Physical units & field aliases**:
  * `current_velocity` / `water_current_velocity`: sea current velocity in **`m/s`** (persisted under `water_current_velocity`).
  * `turbidity` / `water_turbidity`: water turbidity (persisted under `water_turbidity`).
  * `overall_status` / `status`: unit availability status (persisted under `overall_status`).
* **Write-time `*_status` enum validation** (invalid, non-string, or explicit `None` values fail with `ValueError` -> HTTP `400`; accepted values are normalized to lowercase):
  * `overall_status` / `status`: `available`, `idle`, `ready`, `busy`, `working`, `operating`, `executing`, `unavailable`, `maintenance`, `fault`, `offline`, `disconnected`.
  * `tether_connection_status`: `normal`, `abnormal`, `weak` (`weak` represents degraded tether communication per `src/validator.py`).
  * `survival_status`, `thruster_status`, `depth_keeping_status`, `sonar_status`, `vision_status`, `arm_status`, `end_effector_status`, `acoustic_comms_status`: `normal`, `abnormal` (typos such as `"bnormal"` are rejected with HTTP `400`).

### 3.3 Curl Examples & `scripts/state_curl_ops.sh`
Direct curl update (replace `X-ROS-Telemetry-Token` when running in authenticated live ROS mode):
```shell
curl -sS -X POST http://localhost:8890/api/robot/set-state-info \
  -H "Content-Type: application/json" \
  -d '{
    "robot_name": "OBSROV-75-001",
    "params": {
      "current_velocity": 0.3,
      "turbidity": 3,
      "obstacle_density": "low",
      "mothership_support": "strong",
      "confidence": 0.95,
      "overall_status": "available",
      "survival_status": "normal",
      "thruster_status": "normal",
      "depth_keeping_status": "normal",
      "sonar_status": "normal",
      "vision_status": "normal",
      "arm_status": "normal",
      "end_effector_status": "normal",
      "acoustic_comms_status": "normal",
      "tether_connection_status": "normal"
    }
  }'
```

Using the helper script `scripts/state_curl_ops.sh`:
```bash
export SEAGENT_URL="http://localhost:8890"
# Optional tokens for live ROS mode:
# export SEAGENT_ROS_TELEMETRY_TOKEN="..."
# export SEAGENT_ROS_OPERATOR_TOKEN="..."

bash scripts/state_curl_ops.sh telemetry
bash scripts/state_curl_ops.sh gateway
bash scripts/state_curl_ops.sh drivers
bash scripts/state_curl_ops.sh time
bash scripts/state_curl_ops.sh set OBSROV-75-001 '{"vision_status":"normal","water_turbidity":2.5}'
bash scripts/state_curl_ops.sh set-safe LROV-150-002 1439 '{"vision_status":"normal"}'
```

### 3.4 Live Constraint Refresh & Hazard Pause Semantics (`I13`)
* Every successful `POST /api/robot/set-state-info` triggers `DialogueManager.refresh_external_state_constraints(status_ref)` on active sessions referencing that unit and returns `refreshed_sessions` (`session_id`, `phase`, `hard_violations`, `soft_violations`).
* If an operator reports a现场/field hazard or sensor anomaly in chat (`_field_anomaly_report`), task publication is paused (`确认发布` is blocked) until the operator verifies live sensor telemetry (e.g., `"已核实以实时遥测为准"`) or clears the reported anomaly.
* State snapshots older than the configured freshness window relative to server time (`src/simulated_time.py`) trigger `STATE_EXPIRED` / constraint warnings during validation.

## 4. Verifying Saved Output Artifacts
Output paths are configured by `src/result_paths.py` (defaulting to `/root/autodl-tmp/result`, overridable via `SEAGENT_RESULT_DIR` / `SEAGENT_TASK_DIR` / `SEAGENT_HISTORY_DIR`, and falling back to `<repo>/result` if the default path is not writable):
- Published TaskIntent JSON: `task/task_intent_TI<YYYYMMDD><seq>.json`
- Archived chat session history: `history/history_<intent_id>.json`
