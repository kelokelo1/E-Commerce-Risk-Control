"""JSON 安全转换。

PostgreSQL 的 jsonb 不接受 NaN / Infinity（会报 invalid input syntax for type json），
而模型指标里这类值很常见（例如测试集只有单一类别时 roc_auc 返回 NaN）。
所有写入 JSONB 的浮点数据都必须先经过这里，避免把"数学上无定义"变成"写入失败"。
"""
from __future__ import annotations

import math
from datetime import date, datetime, time
from decimal import Decimal
from typing import Any

try:  # numpy 是可选依赖，缺失时不影响纯 Python 调用
    import numpy as _np
except Exception:  # noqa: BLE001
    _np = None


def json_safe(obj: Any) -> Any:
    """递归地把对象转换成可安全写入 JSON / JSONB 的结构。

    - NaN / +Inf / -Inf → None（并在调用方可视化时显示为"不可计算"）
    - Decimal → float；datetime/date/time → ISO 字符串
    - numpy 标量 → Python 原生类型
    """
    if obj is None or isinstance(obj, (str, bool, int)):
        return obj
    if isinstance(obj, float):
        return obj if math.isfinite(obj) else None
    if isinstance(obj, Decimal):
        return float(obj)
    if isinstance(obj, (datetime, date, time)):
        return obj.isoformat()
    if isinstance(obj, dict):
        return {str(k): json_safe(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple, set)):
        return [json_safe(v) for v in obj]
    if _np is not None:
        if isinstance(obj, _np.integer):
            return int(obj)
        if isinstance(obj, _np.floating):
            v = float(obj)
            return v if math.isfinite(v) else None
        if isinstance(obj, _np.bool_):
            return bool(obj)
        if isinstance(obj, _np.ndarray):
            return [json_safe(v) for v in obj.tolist()]
    return obj
