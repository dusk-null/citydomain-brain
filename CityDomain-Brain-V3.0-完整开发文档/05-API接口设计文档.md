# 05 API 接口设计文档

- API 前缀：`/api/v1`
- 格式：JSON / UTF-8；时间：ISO 8601 UTC；坐标：必须显式声明。
- 本文示例用于定义字段契约，示例 ID 和数值不代表真实数据。

## 1. 通用响应

成功：
```json
{
  "success": true,
  "data": {},
  "requestId": "req_xxx"
}
```

失败：
```json
{
  "success": false,
  "code": "INVALID_REQUEST",
  "message": "请求参数不合法",
  "details": {},
  "requestId": "req_xxx"
}
```

ID 统一按字符串传输。GeoJSON 坐标顺序遵循 `[longitude, latitude]`。所有坐标对象或图层必须声明 `coordinateSystem` / `coordinateSemantic`。

## 2. 健康检查

### GET `/health`

返回服务基本状态、版本和运行环境标识。不得在健康检查响应中泄露密钥或内部敏感配置。

## 3. 区域接口

### POST `/regions/geocode`
地址地理编码。

请求：
```json
{"address":"深圳大学","city":"深圳市"}
```
响应 data：
```json
{
  "longitude":113.93,
  "latitude":22.53,
  "coordinateSystem":"GCJ02",
  "formattedAddress":"示例地址",
  "provider":"AMAP"
}
```

### POST `/regions/administrative`

请求：
```json
{"name":"南山区","city":"深圳市","level":"DISTRICT"}
```
响应 data：
```json
{
  "regionId":"region_xxx",
  "regionType":"ADMINISTRATIVE",
  "geometryType":"MultiPolygon",
  "geometry":{"type":"MultiPolygon","coordinates":[]},
  "source":"AMAP",
  "sourceCoordinateSystem":"GCJ02"
}
```

### POST `/regions/address-buffer`

请求：
```json
{"address":"深圳大学","city":"深圳市","radiusMeters":3000}
```
后端先地理编码，再在适当米制 CRS 中构造 buffer，返回标准 Polygon/MultiPolygon 及转换元数据。

### POST `/regions/drawing`

请求：
```json
{
  "geometry":{"type":"Polygon","coordinates":[[[113.9,22.5],[113.91,22.5],[113.91,22.51],[113.9,22.5]]]},
  "coordinateSystem":"GCJ02"
}
```
后端校验坐标体系和几何合法性；矩形也必须转换为 Polygon。内部不得保留独立 Rectangle 几何类型。

## 4. 分析任务接口

### POST `/analyses`
创建分析任务，立即返回 `taskId`，不在 HTTP 请求中同步执行完整 GIS 分析。

请求：
```json
{
  "sessionId":"session_xxx",
  "region":{"regionId":"region_xxx"},
  "applicationType":"PHARMACY",
  "userPrompt":"分析当前药店覆盖情况，并推荐 3 个候选位置",
  "analysisConfig":{
    "newFacilityCount":{"value":3,"source":"USER_EXPLICIT","userConfirmed":true},
    "serviceThresholdMeters":{"value":800,"source":"USER_EXPLICIT","userConfirmed":true}
  },
  "dataMode":"REAL"
}
```

响应：
```json
{"taskId":"task_xxx","status":"QUEUED","createdAt":"2026-12-07T10:00:00Z"}
```

`analysisConfig` 允许部分参数。后端按用户显式 > LLM 解析 > 行业默认合并，并在任务详情/结果中返回来源追踪。

### GET `/tasks/{taskId}`

返回：
```json
{
  "taskId":"task_xxx",
  "status":"RUNNING",
  "currentStage":"COVERAGE_ANALYSIS",
  "progress":null,
  "updatedAt":"2026-12-07T10:01:00Z",
  "requestedDataMode":"REAL",
  "effectiveDataMode":"REAL"
}
```

无法可靠计算百分比时 `progress` 必须为 null，不得伪造进度。

### GET `/tasks/{taskId}/events`
SSE 事件流。统一 envelope：
```json
{
  "eventId":"evt_xxx",
  "taskId":"task_xxx",
  "eventType":"environment_detected",
  "timestamp":"2026-12-07T10:00:00Z",
  "data":{}
}
```

事件注册表至少包括：
`task_started`、`region_resolved`、`parameter_resolution_completed`、`clarification_required`、`data_acquisition_started`、`data_acquisition_completed`、`spatial_data_normalized`、`environment_detected`、`algorithm_selected`、`coverage_analysis_completed`、`candidates_generated`、`optimization_completed`、`layer_ready`、`task_completed`、`task_failed`、`task_cancelled`、`data_mode_fallback`。

后端 publisher、前端 parser、测试必须使用同一事件清单。未知事件兼容；重复 `eventId` 去重；SSE 断线不影响后台任务。重连后先查询任务状态，再按需拉取结果和图层。

### POST `/tasks/{taskId}/clarifications`
提交澄清答案并恢复任务。若 MVP 尚未实现 interrupt/resume，应明确返回能力未启用，不得假装支持。

请求示例：
```json
{"answers":{"newFacilityCount":3}}
```

### POST `/tasks/{taskId}/cancel`
成功：
```json
{"taskId":"task_xxx","status":"CANCELLED"}
```
终态不可取消：
```json
{
  "success":false,
  "code":"TASK_NOT_CANCELLABLE",
  "message":"当前任务处于终态，无法取消",
  "details":{},
  "requestId":"req_xxx"
}
```
禁止使用 `TASK_NOT_CANCELLED`。

## 5. 结果接口

### GET `/tasks/{taskId}/result`
返回摘要、指标、参数来源、数据模式、数据质量、算法信息、限制和报告内容。

### GET `/tasks/{taskId}/candidates`

响应 data：
```json
{
  "items":[
    {
      "candidateId":"candidate_01",
      "longitude":113.92,
      "latitude":22.54,
      "coordinateSystem":"GCJ02",
      "score":0.82,
      "rank":1,
      "reasons":["现有服务覆盖较弱","需求代理指标较高"],
      "limitations":["缺少土地用途数据"]
    }
  ],
  "selectionMethod":"MCLP",
  "algorithmVersion":"1.0.0"
}
```
若只是单点评分排序，`selectionMethod` 必须明确标注为排序方法，不能伪称 MCLP。

### GET `/tasks/{taskId}/layers`
返回图层元数据与资源引用。大图层建议使用独立下载 URL 或分页接口，不通过 SSE 推送完整 GeoJSON。

建议图层：`region`、`facilities`、`roads`、`waterways`、`bridges`、`coverage`、`uncovered_areas`、`demand_proxy`、`candidates`。

### GET `/tasks/{taskId}/layers/{layerId}`
按图层 ID 获取 GeoJSON 或约定的数据格式。响应必须声明坐标语义、要素数量、数据来源和质量状态。

## 6. 参数对象

```json
{
  "value":800,
  "source":"USER_EXPLICIT",
  "userConfirmed":true,
  "validationStatus":"VALID",
  "effectiveValue":800
}
```

`source`：`USER_EXPLICIT`、`LLM_PARSED`、`APPLICATION_DEFAULT`。`validationStatus`：`PENDING`、`VALID`、`INVALID`、`NEEDS_CONFIRMATION`。

## 7. 错误码

| 错误码 | 含义 |
|---|---|
| `INVALID_REQUEST` | 请求参数非法 |
| `REGION_NOT_FOUND` | 区域无法解析 |
| `INVALID_GEOMETRY` | 几何无效 |
| `UNSUPPORTED_COORDINATE_SYSTEM` | 坐标体系不支持 |
| `COORDINATE_TRANSFORM_FAILED` | 坐标转换失败 |
| `DATA_PROVIDER_ERROR` | 外部数据源异常 |
| `DATA_INSUFFICIENT` | 数据不足以支持目标分析 |
| `ANALYSIS_CONFIG_INVALID` | 分析参数不合法 |
| `TASK_NOT_FOUND` | 任务不存在 |
| `TASK_NOT_CANCELLABLE` | 当前任务不可取消 |
| `AGENT_EXECUTION_FAILED` | Agent 工作流失败 |
| `SPATIAL_ANALYSIS_FAILED` | 空间分析失败 |
| `OPTIMIZATION_FAILED` | 优化求解失败 |
| `INTERNAL_ERROR` | 未预期内部错误 |

## 8. API 安全与性能约束

- 限制请求体、区域面积、几何顶点数、半径和候选点数量。
- 长耗时任务异步执行并返回 taskId。
- 任务接口检查任务存在性和访问权限（如启用用户身份）。
- 对外部 Provider 设置超时、限流和有限重试。
- 大 GeoJSON 需要压缩、分页、文件引用或视口查询。
- 所有接口返回 `requestId`，日志可关联。
- 任何破坏性接口字段变更必须同步前端类型和契约测试。
