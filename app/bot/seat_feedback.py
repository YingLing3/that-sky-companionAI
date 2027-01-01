"""座位查找与用户提示之间的边界。detail 只进本地日志，不拼入聊天。"""


import re


# 只防止模型把旧失败当作当前坐姿；不处理“找不到你/地图/道具”等其它话题。
_DENIAL = re.compile(
    r"(?:我|俺|小光)?(?:也|还|又|都|根本|现在|目前|刚才)?"
    r"(?:找不到|没(?:有)?(?:找到|看见|看到|认出|坐上|坐到)|认不出|找不着|没有发现|坐不上)"
    r".{0,8}(?:座位|空位|椅子|凳子|位置|空座|位子|地方坐)"
    r"|(?:我|俺|小光)?(?:的)?(?:座位|椅子|凳子|位置|空座|空位|位子).{0,6}(?:找不到|没找到|认不出|坐不上)"
    r"|(?:我|俺|小光)(?:也|还|又|都|根本|现在|刚才)?(?:没能?|没法|不能|无法|还没)坐(?:好|上|下)"
    r"|先坐一下再站起来叫我坐")


def contradicts_sitting(text):
    return bool(_DENIAL.search(text))


class SeatUnavailable(LookupError):
    def __init__(self, reason, detail):
        super().__init__(detail)
        self.reason = reason


def failure_code(reason, detail=None):
    """接近和提交都可能被同一资源门拦下，只提升已知原因。"""
    if detail in ("seat_prop_assets_unavailable", "seat_prop_changed", "seat_prop_destroyed",
                  "seat_prop_missing", "seat_room_changed", "seat_approach_geometry_missing",
                  "seat_approach_geometry_changed", "seat_approach_focus_pending"):
        return detail
    return str(reason)


def message(failure):
    """只从固定话术选一句；兼容旧版 pose.state 内的字符串和字典。"""
    reason = failure.get("reason") if isinstance(failure, dict) else failure
    if reason in ("no_seat", "seat_prop_changed", "seat_prop_destroyed", "seat_prop_missing"):
        return "还没确认可用座位，你先坐一下再站起来叫我坐吧"
    if reason in ("seat_taken", "seat_occupied"):
        return "我认得的座位有人坐了，你先让个空位再叫我坐吧"
    if reason in ("seat_too_far", "too_far", "seat_interaction_out_of_range"):
        return "椅子太远了，你靠近椅子再叫我坐吧"
    if reason in ("room_reset", "seat_room_changed", "seat_target_missing"):
        return "我还没找到你，等我们在一起了再叫我坐吧"
    if reason == "seat_prop_assets_unavailable":
        return "椅子资料没加载好，请重新安装或修复安装后再试吧"
    if reason in ("terrain_not_prepared", "snapshot_timeout", "seat_approach_geometry_missing",
                  "seat_approach_geometry_changed", "seat_approach_focus_pending"):
        return "这里还没加载好，等一会儿再叫我坐吧"
    if reason in ("air", "air_wait_timeout"):
        return "等我落地后再叫我坐吧"
    if reason == "unconfirmed":
        return "这次还没收到入座确认，请再叫我坐一次吧"
    if reason == "after_arrive_replaced":
        return "刚才被打断了，再叫我坐一次吧"
    if reason in ("walk_not_started", "walk_rejected", "unsafe_approach", "timeout"):
        return "这把椅子我走不过去，换把近点的再叫我坐吧"
    return "这次没坐好，换把椅子再叫我坐吧"
