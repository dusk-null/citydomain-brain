"""兼容导入路径；确定性面积配额规则已移至 app.domain.facility_count。"""

from app.domain.facility_count import (
    AUTO_FACILITY_MAX,
    AUTO_FACILITY_MIN,
    AUTO_FACILITY_RULE,
    AUTO_FACILITY_RULE_VERSION,
    AUTO_FACILITY_TARGET_RATIO,
    estimate_new_facility_count,
)

__all__ = [
    "AUTO_FACILITY_RULE",
    "AUTO_FACILITY_RULE_VERSION",
    "AUTO_FACILITY_TARGET_RATIO",
    "AUTO_FACILITY_MIN",
    "AUTO_FACILITY_MAX",
    "estimate_new_facility_count",
]
