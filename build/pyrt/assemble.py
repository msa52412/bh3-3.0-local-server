# -*- coding: utf-8 -*-
"""从 Termux deb 组装可嵌入 APK 的 Python 运行时分包。

产物：build/pyrt/payload/<abi>/
        bin/python3.14
        lib/libpython3.14.so
        lib/libandroid-support.so
        lib/python3.14/...        （标准库）
"""
import shutil
import subprocess
import tarfile
from pathlib import Path

BUILD = Path(r"D:/BH3/3.0/build")
AR = r"C:/bin/mingw64/bin/ar.exe"
TERMUX_ROOT = "data/data/com.termux/files/usr"


def unpack(deb: Path, out: Path):
    out.mkdir(parents=True, exist_ok=True)
    subprocess.run([AR, "x", str(deb)], cwd=out, check=True)
    with tarfile.open(out / "data.tar.xz") as tf:
        tf.extractall(out / "root")
    return out / "root" / TERMUX_ROOT


def build_abi(abi: str):
    dst = BUILD / "pyrt" / "payload" / abi
    if dst.exists():
        shutil.rmtree(dst)
    (dst / "bin").mkdir(parents=True)
    (dst / "lib").mkdir(parents=True)

    py = unpack(BUILD / f"python_3.14.10-2_{abi}.deb", BUILD / "pyrt" / f"tmp_py_{abi}")
    sup = unpack(BUILD / f"libandroid-support_29-1_{abi}.deb", BUILD / "pyrt" / f"tmp_sup_{abi}")

    shutil.copy2(py / "bin/python3.14", dst / "bin/python3.14")
    shutil.copy2(py / "lib/libpython3.14.so", dst / "lib/libpython3.14.so")
    sup_so = sup / "lib/libandroid-support.so"
    if sup_so.exists():
        shutil.copy2(sup_so, dst / "lib/libandroid-support.so")
    else:
        print("  ! libandroid-support.so 未找到，检查:", list((sup / "lib").iterdir())[:5])

    # openssl（_ssl / _hashlib 需要 libssl.so.3 + libcrypto.so.3）
    try:
        ossl = unpack(BUILD / f"openssl_3.6.5_{abi}.deb", BUILD / "pyrt" / f"tmp_ossl_{abi}")
        for so in ("libssl.so.3", "libcrypto.so.3"):
            src = ossl / "lib" / so
            if src.exists():
                shutil.copy2(src, dst / "lib" / so)
            else:
                print("  ! 缺", so)
    except Exception as e:
        print("  ! openssl 解包失败:", e)

    # zlib（binascii 等需要 libz.so.1）
    try:
        zl = unpack(BUILD / f"zlib_1.4_{abi}.deb", BUILD / "pyrt" / f"tmp_zlib_{abi}")
        for f in zl.glob("lib/libz.so*"):
            shutil.copy2(f, dst / "lib" / f.name)
    except Exception as e:
        print("  ! zlib 解包失败:", e)

    shutil.copytree(py / "lib/python3.14", dst / "lib/python3.14",
                    ignore=shutil.ignore_patterns("test", "__pycache__", "config-*", "idlelib"))
    size = sum(f.stat().st_size for f in dst.rglob("*") if f.is_file())
    files = sum(1 for f in dst.rglob("*") if f.is_file())
    print(f"{abi}: {files} 文件 / {size/2**20:.1f} MB -> {dst}")
    return dst


if __name__ == "__main__":
    for abi in ("x86_64", "aarch64"):
        build_abi(abi)
