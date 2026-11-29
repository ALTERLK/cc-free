"""Features of cc-free that can be paused for one engine version (DESIGN 9r).

A version whose compatibility check failed only in partial features can be switched to with those features paused: the
check names them (enginecheck.FEATURES, report "pauses"), active.json keeps them ("paused") while that version is in use,
and the page hides every control marked data-cap="<id>". Switching to a version that passes brings them back.

New features that depend on something only newer engines have get an id here too, so a rollback hides them instead of
breaking them (compat.py has the rules)."""

FEATURES = {
    "rewind": "撤销文件修改",
    "tasks": "任务清单、后台子代理",
    "branches": "编辑重问、重试、版本箭头、分叉、回到这里",
    "effort": "思考强度",
    "images": "发图片",
    "connectors": "连接器",
    "computer": "电脑操控",
    "commands": "斜杠命令和 @ 文件",
    "context": "上下文用量与压缩",
}


def paused(engines):
    """-> [{"id", "label"}] of the features paused for the engine in use."""
    try:
        ids = engines.state().get("paused") or []
    except Exception:            # noqa: BLE001 - a missing / broken active.json pauses nothing
        ids = []
    return [{"id": i, "label": FEATURES[i]} for i in ids if i in FEATURES]
