# 数据字典（DATA-DICTIONARY）

## 1. 线路原始与标准化字段（`TrailCandidateSignal`）

| 字段名 | 类型 | 取值范围 / 约束 | 说明 |
| :--- | :--- | :--- | :--- |
| `trail_id` | string | 非空唯一标识 | 徒步线路主键编号，如 `TRL-101` |
| `name` | string | 非空字符串 | 线路展示名称 |
| `region` | string | 区域标识符 | 所属山系或行政保护区，如 `west_sichuan` |
| `terrain` | string | `canyon \| alpine_meadow \| forest_trail \| danxia \| coastline` | 规范化地貌分类；异常输入回落至 `forest_trail` |
| `distance_km` | float | `[0.5, 250.0]` | 线路总里程（公里） |
| `cumulative_climb_m` | float | `[0.0, 12000.0]` | 累计爬升高度（米） |
| `max_elevation_m` | float | `[0.0, 8848.0]` | 线路最高海拔（米） |
| `elevation_band` | string | `lowland_leisure \| mid_ridge \| high_alpine \| extreme_ascent` | 依据最高海拔与累计爬升划分的难度档位 |
| `effort_index` | float | `>= 0.5` | 综合里程、爬升与高海拔折算的体力消耗指数 |
| `completion_rate` | float | `[0.05, 1.0]` | 历史徒步完走率 |
| `logged_exposure_pos` | int | `>= 1` | 历史榜单曝光位置 |
| `propensity_score` | float | `[0.01, 1.0]` | 历史曝光倾向度估计值，用于 IPS 纠偏 |
| `last_surveyed_at` | string | ISO-8601 UTC 或空串 | 最近一次管护路况复勘时间；空串视为无复勘记录（`NEVER_SURVEYED`） |
| `storm_after_survey` | bool | `true / false` | 最近复勘之后是否发生暴雨且尚未再次复勘；为 `true` 时触发暴雨后未复勘降权 |

### 1.1 路况复勘降权状态（`condition_review_ranker`）

| 状态常量 | 触发条件 | 默认扣分系数 |
| :--- | :--- | :--- |
| `FRESH` | 复勘时间在 TTL（默认 48h）内且无暴雨后未复勘标记 | `1.0`（不扣分） |
| `STALE_SURVEY` | 复勘时间早于 TTL | `0.92` |
| `STORM_AFTER_SURVEY` | `storm_after_survey=true`（暴雨后未复勘） | `0.78` |
| `NEVER_SURVEYED` | 缺失或无法解析复勘时间 | `0.78` |

- 长距离线路（里程 ≥ `long_route_distance_km`，默认 25km）仅承担 `long_route_penalty_share`（默认 0.25）比例的扣分，系数计算公式为 `1 - (1 - 基础系数) × long_route_penalty_share`，且不低于 `combined_factor_floor`（默认 0.6），避免经典长线被埋没同时保留风险提示。
- 复勘完成（更新 `last_surveyed_at` 并清除 `storm_after_survey`）后，状态回到 `FRESH`、系数恢复 `1.0`，旧扣分失效并重算名次。

### 1.2 傍晚日落过滤（`daylight_window_filter`）

| 字段名 | 类型 | 说明 |
| :--- | :--- | :--- |
| `departure_time` | string | 预计出发时间（ISO-8601 UTC），与 `sunset_time` 同时提供时激活过滤 |
| `sunset_time` | string | 当日日落时间；早于出发时间则视为无效窗口，过滤不激活 |
| `estimated_hours` | float | 由里程与累计爬升按体能等级（Naismith 规则 + 休息缓冲）估算的徒步时长 |
| `feasibility_state` | string | `DAYLIGHT_FEASIBLE` / `EXCEEDS_DAYLIGHT_WINDOW` / `DAYLIGHT_FILTER_INACTIVE` |

## 2. 封山预警字段（`StormClosureAlert`）

| 字段名 | 类型 | 取值范围 / 约束 | 说明 |
| :--- | :--- | :--- | :--- |
| `alert_id` | string | 非空字符串 | 气象或管护站预警编号 |
| `trail_id` | string | 线路编号或 `*` | `*` 表示匹配整个 `region` 区域 |
| `region` | string | 区域标识符 | 预警覆盖的山区范围 |
| `rule_code` | string | `P1_MUDSLIDE_EVACUATION \| P2_OFFICIAL_CLOSURE \| P3_RAINFALL_SURGE_CUTOFF \| P4_FLASH_FLOOD_DECAY \| P5_ADVISORY_CAUTION` | 显式优先级裁决规则代码 |
| `priority_rank` | int | `100 / 80 / 60 / 40 / 20` | 裁决优先级分值，数值越大优先级越高 |
| `rainfall_mm_24h` | float | `>= 0.0` | 24 小时累计降水量（毫米） |
| `issued_at` | string | ISO-8601 UTC | 预警发布时间 |
| `expires_at` | string | ISO-8601 UTC | 预警失效时间，早于或等于 `reference_time` 则忽略 |

## 3. SQLite WAL 表结构

### 3.1 `trail_policy_state`

- `slot_id` (`INTEGER PRIMARY KEY CHECK (slot_id = 1)`): 单活策略槽位约束。
- `policy_version` (`TEXT`): 策略版本标签。
- `revision` (`INTEGER`): 单调递增乐观锁版本号。
- `config_hash` (`TEXT`): 规范化策略载荷的 SHA-256 前 16 位十六进制摘要。
- `terrain_weights_json` (`TEXT`): 五类地貌配额权重 JSON。
- `closures_json` (`TEXT`): 当前生效封山预警列表 JSON。
- `rule_priorities_json` (`TEXT`): 规则优先级映射 JSON。

### 3.2 `trail_policy_history`

- `revision` (`INTEGER PRIMARY KEY`): 历史修订号。
- `config_hash` (`TEXT`): 对应修订版的策略哈希。
- `change_note` (`TEXT`): 变更或回滚备注。
- `recorded_at` (`TEXT`): 提交时间戳。

### 3.3 `hike_decision_records`

- `decision_id` (`TEXT PRIMARY KEY`): 决策审计编号，如 `DEC-...`。
- `query_id` (`TEXT`): 请求查询编号。
- `config_hash` (`TEXT`): 该次决策生效的策略哈希，用于链路可追溯对齐。
- `ood_rejected` (`INTEGER`): 是否触发非户外查询拒识（`0/1`）。
- `selected_trails_json` (`TEXT`): 终排输出列表 JSON。
- `eliminated_trails_json` (`TEXT`): 封山剔除清单 JSON。
- `quota_voucher_json` (`TEXT`): 地貌配额分配与守恒验证凭证 JSON。
