"""guard_mock30.py — 由计划任务每 2 分钟调用一次。

若 80 端口已被占用（说明 mock30 还活着），直接退出；
否则拉起 mock30.py。这样服务被杀/崩溃后最多 2 分钟自愈。
"""
import os
import socket
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))


def port_free(port=80):
    s = socket.socket()
    try:
        s.bind(("0.0.0.0", port))
        return True
    except OSError:
        return False
    finally:
        s.close()


if __name__ == "__main__":
    if not port_free():
        sys.exit(0)
    subprocess.Popen(
        [sys.executable, "-u", "mock30.py"],
        cwd=HERE,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )
