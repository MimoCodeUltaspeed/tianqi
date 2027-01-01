"""天启 · 推理强度档位（Low / Medium / High / Max / Ultra）。

桌面端输入区上方的滑块与「⚡ 模型 · 档位」胶囊使用本模块；
档位会注入系统提示，实际影响回答风格：
  Low    ：简洁直接、先给结论、少展开
  Medium ：默认（不追加提示，保持原有行为）
  High   ：深入严谨：拆解关键点/前提、给推理与验证方式、覆盖边界条件
  Max    ：系统深度：问题结构/关键假设、多方案比较、反例与风险、完整结论
  Ultra  ：极致深度：多角度穷尽可能、交叉验证、明确不确定性、详尽结论与验证清单
"""
from __future__ import annotations

EFFORT_LEVELS = ("Low", "Medium", "High", "Max", "Ultra")
DEFAULT_EFFORT = "Medium"
LEGACY_MAP = {"低": "Low", "中": "Medium", "高": "High"}

EFFORT_HINTS = {
    "Low": "【推理强度：Low】回答简洁直接、先给结论，少展开细节，尽量一步到位。",
    "Medium": "",
    "High": ("【推理强度：High】请深入思考后再回答：拆解关键点与前提，给出严谨推理、"
             "验证方式与边界条件，力求完整周全。"),
    "Max": ("【推理强度：Max】请做最高推理深度的系统思考：先列出问题结构与关键假设，"
            "比较多种可能方案，逐一验证并指出反例/风险/边界条件，给出完整可靠的结论。"),
    "Ultra": ("【推理强度：Ultra】请以极限推理强度做极致深度思考：多角度拆解与穷尽可能的方案，"
              "交叉验证每一步推理与数据，明确不确定性来源与反例，"
              "给出最严谨详尽的结论与可执行的验证清单（必要时分节展开）。"),
}


def effort_hint(level: str | None) -> str:
    """档位 → 系统提示增强文本（Medium/未知返回空串）。"""
    lv = normalize_effort(level) if str(level or "").strip() else ""
    if not lv:
        return ""
    return EFFORT_HINTS.get(lv, "") if lv != DEFAULT_EFFORT else ""


def normalize_effort(level: str | None) -> str:
    """规范档位：支持大小写不敏感匹配，以及旧版中文档位（低/中/高）自动迁移。"""
    s = str(level or "").strip()
    if s in EFFORT_LEVELS:
        return s
    for lv in EFFORT_LEVELS:
        if s.lower() == lv.lower():
            return lv
    return LEGACY_MAP.get(s, DEFAULT_EFFORT)
