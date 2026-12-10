# -*- coding: utf-8 -*-
"""崩坏3 3.0 单机版 APK 构建脚本（从零复现）

前置（均需自备，见 doc/构建手册）：
  apk/input/base.apk                     原始 3.0 客户端
  zipassets/py_x86_64.zip                CPython 运行时（模拟器）
  zipassets/py_aarch64.zip               CPython 运行时（真机）
  zipassets/server.zip                   服务端 + ab 静态包 + 存档种子
  apk/sign/bh3test.keystore              签名证书
  build/sdk/build-tools/34.0.0           含 d8 / apksigner
  build/sdk/platforms/android-33/android.jar
  apktool.jar（或 --apktool 指定）

用法：
  python build.py                 # 全流程
  python build.py --skip-decode   # work/ 已存在时跳过解包
"""
import argparse
import os
import shutil
import subprocess
import sys
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent          # build/launcher
BUILD = ROOT.parent                             # build
WORK = ROOT / "work"
PATCH = ROOT / "patch"
SRC = ROOT / "src"
OBJ = ROOT / "obj"
DEXDIR = ROOT / "dex"
OUTDIR = ROOT / "out"

BASE_APK = BUILD / "apk" / "input" / "base.apk"
KEYSTORE = BUILD / "apk" / "sign" / "bh3test.keystore"
BT = BUILD / "sdk" / "build-tools" / "34.0.0"
ANDROID_JAR = BUILD / "sdk" / "platforms" / "android-33" / "android.jar"
ZIPASSETS = BUILD / "zipassets"
APKTOOL = ROOT / "apktool.jar"

OUT_APK = OUTDIR / "bh3_3.0.apk"
PKG = "com.bh3.local"


def run(cmd, **kw):
    print("  $", " ".join(str(c) for c in cmd))
    subprocess.run([str(c) for c in cmd], check=True, **kw)


def check_inputs():
    need = [BASE_APK, KEYSTORE, ANDROID_JAR,
            ZIPASSETS / "py_x86_64.zip", ZIPASSETS / "py_aarch64.zip", ZIPASSETS / "server.zip"]
    missing = [p for p in need if not p.exists()]
    if missing:
        print("缺少必要文件：")
        for m in missing:
            print("  -", m)
        sys.exit(1)
    if not (BT / "d8.bat").exists() and not (BT / "d8").exists():
        print("缺少 build-tools:", BT)
        sys.exit(1)


def decode():
    if WORK.exists():
        shutil.rmtree(WORK)
    print("[1/6] apktool d base.apk")
    run(["java", "-jar", APKTOOL, "d", BASE_APK, "-o", WORK, "-f"])


def apply_patch():
    print("[2/6] 打补丁（manifest / strings / 启动页 / dispatch 地址 / 运行时 zip）")
    shutil.copy2(PATCH / "AndroidManifest.xml", WORK / "AndroidManifest.xml")
    (WORK / "res" / "values").mkdir(parents=True, exist_ok=True)
    shutil.copy2(PATCH / "res" / "values" / "strings.xml", WORK / "res" / "values" / "strings.xml")
    (WORK / "assets" / "boot").mkdir(parents=True, exist_ok=True)
    shutil.copy2(PATCH / "index.html", WORK / "assets" / "boot" / "index.html")
    shutil.copy2(PATCH / "sharedassets0.assets", WORK / "assets" / "bin" / "Data" / "sharedassets0.assets")
    for z in ("py_x86_64.zip", "py_aarch64.zip", "server.zip"):
        shutil.copy2(ZIPASSETS / z, WORK / "assets" / z)


def build_dex():
    print("[3/6] 编译启动器（javac → d8）")
    for d in (OBJ, DEXDIR):
        if d.exists():
            shutil.rmtree(d)
        d.mkdir(parents=True)
    classes = sorted(SRC.rglob("*.java"))
    run(["javac", "-encoding", "UTF-8", "-source", "8", "-target", "8", "-nowarn",
         "-bootclasspath", ANDROID_JAR, "-d", OBJ] + classes)
    class_files = sorted(OBJ.rglob("*.class"))
    d8 = BT / ("d8.bat" if (BT / "d8.bat").exists() else "d8")
    run([d8, "--lib", ANDROID_JAR, "--min-api", "21", "--output", DEXDIR] + class_files)


def rebuild():
    print("[4/6] apktool b")
    raw = OUTDIR / "_unsigned.apk"
    OUTDIR.mkdir(parents=True, exist_ok=True)
    run(["java", "-jar", APKTOOL, "b", WORK, "-o", raw])
    return raw


def inject_and_sign(raw: Path):
    print("[5/6] 注入 classes2.dex")
    dex = (DEXDIR / "classes.dex").read_bytes()
    tmp = OUTDIR / "_patched.apk"
    zin = zipfile.ZipFile(raw)
    zout = zipfile.ZipFile(tmp, "w", allowZip64=True)
    for info in zin.infolist():
        name = info.filename
        if name.startswith("META-INF/") and name.upper().endswith((".RSA", ".SF", ".MF", ".DSA", ".EC")):
            continue
        if name == "classes2.dex":
            continue
        data = zin.read(name)
        zi = zipfile.ZipInfo(name, date_time=info.date_time)
        zi.compress_type = info.compress_type
        zi.external_attr = info.external_attr
        zout.writestr(zi, data)
    zi = zipfile.ZipInfo("classes2.dex")
    zi.compress_type = zipfile.ZIP_DEFLATED
    zout.writestr(zi, dex)
    zout.close()
    zin.close()

    print("[6/6] 签名")
    ks_pass = os.environ.get("KS_PASS")
    if not ks_pass:
        raise SystemExit("请先设置 KS_PASS 环境变量（签名口令不入库）")
    signer = BT / ("apksigner.bat" if (BT / "apksigner.bat").exists() else "apksigner")
    run([signer, "sign", "--ks", KEYSTORE, "--ks-pass", f"pass:{ks_pass}", "--key-pass", f"pass:{ks_pass}",
         "--ks-key-alias", "bh3", "--v1-signing-enabled", "true", "--v2-signing-enabled", "true",
         "--out", OUT_APK, tmp])
    tmp.unlink(missing_ok=True)
    raw.unlink(missing_ok=True)
    print("\n完成：", OUT_APK, "%.1f MB" % (OUT_APK.stat().st_size / 1048576))
    print("安装：adb install -r", OUT_APK)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--skip-decode", action="store_true", help="复用已有 work/ 目录")
    a = ap.parse_args()
    check_inputs()
    if not a.skip_decode:
        decode()
    apply_patch()
    build_dex()
    inject_and_sign(rebuild())


if __name__ == "__main__":
    main()
