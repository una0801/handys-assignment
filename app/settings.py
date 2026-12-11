import os


def is_demo_enabled() -> bool:
    # 요청 시점에 확인, "1"일 때만 데모 동작
    return os.environ.get("DEMO_ENABLED") == "1"
