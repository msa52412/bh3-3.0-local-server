"""region30.py — 区服档案加载器（2.9 服务端统一取值的唯一入口）。

为什么要有这个文件：
  原服务端把包名、dispatch 域名、region_name 散落在 mock30 / gm30 / env29 里，
  换区服要改 5 处。现在只改 region30.json 的 "active"，或设环境变量 BH3_REGION。

用法：
  python region30.py                # 打印当前生效区服
  python region30.py asia           # 临时按 asia 打印
  python region30.py --set jp       # 把 active 写回 region30.json
"""
import json
import os
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
CFG = HERE / "region30.json"
ENV_KEY = "BH3_REGION"


def _load():
    with CFG.open(encoding="utf-8") as f:
        return json.load(f)


def active_name():
    """优先级：环境变量 > json 的 active > jp（保守回退到原来的日服配置）"""
    n = os.environ.get(ENV_KEY) or ""
    if n:
        return n.strip()
    try:
        return _load().get("active") or "jp"
    except Exception:
        return "jp"


def active(name=None):
    """返回当前区服档案 dict，附带 _name。"""
    data = _load()
    key = name or active_name()
    prof = data.get("profiles", {}).get(key)
    if prof is None:
        prof = data.get("profiles", {}).get("jp", {})
        key = "jp"
    out = dict(prof)
    out["_name"] = key
    return out


def get(field, default=None, name=None):
    return active(name).get(field, default)


# ---- 常用字段的模块级快捷别名（import 后直接读） ----
_P = active()
PKG = _P.get("package", "com.miHoYo.bh3rdJP")
HOST = _P.get("dispatch_host", "global1.houkai3rd.com")
REGION_NAME = _P.get("region_name", "server29-local")
ASSET_SEG = _P.get("asset_bundle_seg", "overseas01")
LANG = _P.get("language", "ja")
VERSION_CODE = _P.get("version_code", 190)


def prefs_path(pkg=None):
    p = pkg or PKG
    return "/data/data/%s/shared_prefs/%s.v2.playerprefs.xml" % (p, p)


def data_dir(pkg=None):
    p = pkg or PKG
    return "/storage/emulated/0/Android/data/%s/files" % p


def main(argv):
    if len(argv) >= 3 and argv[1] == "--set":
        data = _load()
        if argv[2] not in data.get("profiles", {}):
            print("未知区服：%s（可选 %s）" % (argv[2], ", ".join(data.get("profiles", {}))))
            return 2
        data["active"] = argv[2]
        CFG.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
        print("active -> %s" % argv[2])
        return 0
    name = argv[1] if len(argv) > 1 else None
    p = active(name)
    print("区服      : %s (%s)" % (p["_name"], p.get("label", "")))
    print("package   : %s" % p.get("package"))
    print("version   : %s / %s" % (p.get("version_name"), p.get("version_code")))
    print("dispatch  : %s" % p.get("dispatch_host"))
    print("ab_seg    : %s" % p.get("asset_bundle_seg"))
    print("region    : %s" % p.get("region_name"))
    print("language  : %s" % p.get("language"))
    print("prefs     : %s" % prefs_path(p.get("package")))
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
