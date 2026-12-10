# 崩坏3 3.0 本地服务端（单机版）

> 目标客户端：崩坏3 国服企业版 `3.0.0_gf_android`（包名 `com.miHoYo.enterprise.NGHSoD`）
> 服务端：纯 Python 实现，模拟官方 dispatch / gateway / 游戏主协议四类端口
> 运行环境：MuMu 模拟器（x86）或 arm64 真机 + `adb reverse` 端口转发

一个可以离线跑通崩坏3 3.0 客户端的本地服务端实现。核心思路是**用 protobuf 手写回包**：客户端发的每条 cmd 请求，由服务端按协议结构逐字段拼出应答字节，绕开官方服务器。

项目最大的经验结论一句话概括：

> **所有"看起来像资源问题"的现象，根因基本都是服务端少字段 / 少协议。**

---

## 一、架构

```
Windows ─┬─ MuMu 模拟器（x86）/ arm64 真机 ─ 崩坏3 3.0.0_gf ─┐
         │                                                    │ adb reverse（4 端口）
         ├─ mock30.py（Python 服务端，模拟官方 4 类端口）        │
         │   └─ gm30web.py（GM 网页，挂在 80 端口）            │
         │                                                    │
         └─ IDA 9.4 + HTTP 桥（31339）← 反编译查 protobuf tag  ┘
```

### 服务端监听的四类端口

| 端口 | 协议 | 作用 |
|---|---|---|
| **80** | HTTP | dispatch / query_gateway（告诉客户端服务器地址）；GM 网页；资源分发 |
| **443** | HTTPS | 同上（部分请求走 https） |
| **8899** | TCP | 代理层（客户端先连这里） |
| **21019** | TCP | **游戏主协议**（protobuf，所有 cmd 号都在这里） |

---

## 二、目录结构

```
honkai 3.0/
├── doc/                                  21 篇链路文档 + 2 篇归档
│   ├── 2026-12-09_打通总结.md            ★ 总览，建议先读这篇
│   ├── 基础环境_2026-12-09.md            ★ 换机器照着起环境
│   ├── 真机部署_arm64_2026-12-09.md      APK 改地址 / 重签 / 推资源 / root
│   ├── GM网页_2026-12-09.md              GM 页面能力与 API
│   ├── 无尽深渊链路_2026-12-09.md        607 行，含附录 A~D
│   ├── 迪拉克之海链路_2026-12-09.md      509/511/528/1166（转圈未通）
│   ├── 商店补给链路_2026-12-09.md        Store 已通 / Gacha 卡在 63 包
│   ├── 神之键链路_2026-12-09.md          GrandKey 506/507/759/760
│   ├── 家园链路_2026-12-09.md            Dormitory 602
│   ├── 配置表读取_3.0_2026-12-08.md      读表原理与口径
│   ├── 表文件分析_从密文到映射重建.md    excel_output 解密与表重建
│   ├── 资源下发形式与当前卡点.md          资源链路卡点
│   ├── 资源链路_3.0端到端.md             端到端资源下发
│   ├── 资源推送与映射_3.0.md             资源推送与映射
│   ├── 缺失资源清单_3.0.md               缺失资源记录
│   ├── 世界地图页面问题.md                世界地图排查与更正
│   ├── 索引注入_实验结论.md               索引注入实验
│   ├── 状态冻结_2026-12-08_1321.md       某次卡死状态快照
│   ├── 迪拉克线_转圈排查.md               frida 读数排查
│   └── _archive/                         早期路线文档（2 篇）
├── build/
│   ├── apk/                              APK 构建输入（原始包 / 补丁资源 / 签名）
│   ├── launcher/                         启动器（Java + Python 引导）
│   │   ├── build.py                      一体化构建：换资源 → 剥签名 → 重签
│   │   ├── patch/                        AndroidManifest / index.html / strings.xml
│   │   └── src/com/bh3/boot/ImportActivity.java   资源 zip 导入页
│   ├── pyrt/assemble.py                  从 Termux deb 组装嵌入式 Python 运行时
│   └── server/                           ★ 服务端（含 50MB 资源包与存档）
│       ├── mock30.py                     主程序：4 端口监听 / cmd 分发 / 日志
│       ├── acct30.py                     账号数据 + 各 Rsp 的 protobuf 字节构造
│       ├── gm30.py / gm30web.py          GM 接口 / GM 网页
│       ├── guard_mock30.py               守护进程
│       ├── cmdid30.json                  cmd 映射：req_to_rsp / by_id / notify
│       ├── config30.json                 dispatch / gateway 应答
│       ├── region30.py / region30.json   区服信息
│       ├── shop30_goods.json             商店上架商品（由 ShopGoodsData 导出）
│       ├── stage30_main.json             主线关卡数据
│       ├── users/10001.json              当前存档（武器 / 圣痕 / 角色 / 材料）
│       ├── backups/                      存档备份
│       └── ab/                           下发给客户端的资源包（50MB）
│           ├── data/android_compressed/  excel_output / setting / miscdata
│           ├── event/android_compressed/ ResourceVersion
│           └── resource/android_compressed/
└── .gitignore
```

---

## 三、已打通的功能

| 系统 | 协议 / cmd | 关键点 |
|---|---|---|
| 世界地图（出击页四卡） | `1012 → 1013` | `world_map_list` 必须下发 |
| 无尽深渊入口 | `1133 → 1134` | `status_list` 含 `endless_type=1` |
| 无尽深渊数据 | `140` | 缺 `sin_type`(21) / `group_level`(3) / 时间窗 / `endless_data_list`(7) 任一都会 NRE 或全灰 |
| 无尽深渊查询 | `139` | 应答必须复用同一构造，否则先 `ClearData()` 把正确数据清掉 |
| 关卡进战斗 | `111` `GetConfigRsp` | 必须补 **tag 85** 空子消息（`AntiCheatStageCheckConfig`） |
| 关卡数据 | `42` | 加 `Stage{10111, is_done=1}` 才解锁圣痕系统 |
| 任务数据 | `113` | 技能 tab 需任务 `10009`（`UnlockUIData[2].unlockByMission`） |
| 角色数据 | `25` | 增幅核心靠 `Avatar.avatar_artifact`(tag 18) |
| 增幅核心（Artifact） | `25` | 强袭 203 / 山吹 302，`is_artifact_switch_on=1` 预置为开 |
| 神之键（GrandKey） | `506 → 507`，技能 `759 → 760` | `level` / `breach_level` / `activate_level` 三个都要给满 |
| 人偶（Elf） | `2100 → 2101` | 解锁判定是 `Level > 0`；`elf_list` 与 `elf_talent_list` 都不能为空 |
| 商店（Store） | `201 → 202`，`203 → 204` | 表里没有 shop→goods 映射，服务端自由决定上架 |
| 家园（Dormitory） | `602` | — |
| 勋章 | `450` / `452` | — |
| 资源下发 | HTTP | `ab/` 静态包按 `asset_bundle` 路径直出 |

### 关键字段速查

```
GetEndlessDataRsp(140):  retcode=1 / group_id=2 / group_level=3 / begin_time=4
                         end_time=5 / sin_type=21 / endless_data_list=7
GetConfigRsp(111):       anti_cheat_stage_check_config = tag 85（空子消息 aa 05 00 即可）
GetStageDataRsp(42):     stage_list=2 → Stage.id=1 / Stage.is_done=16
GetMissionDataRsp(113):  mission_list=2 → Mission.mission_id=1 / status=2 / is_all=7
GetAvatarDataRsp(25):    Avatar.avatar_artifact=18
                         AvatarArtifactDetail: artifact_id=1 / artifact_level=2 / is_artifact_switch_on=3
GetGachaDisplayRsp(63):  retcode=1 / hcoin_gacha_data=2 / gacha_random=8 / is_all=11 / type=15（非声明序）
```

---

## 四、尚未打通

| 项 | 现状 | 下一步 |
|---|---|---|
| **补给（Gacha）** | `63` 包里一出现 `hcoin_gacha_data` 客户端就反序列化失败返回 null → `PlayerModule.OnGetGachaDisplayInfoRsp` NRE（探针实测 rsp=0x0） | 需定位 `HcoinGachaData` 的真实结构 |
| **迪拉克之海** | `508/509/510/511` handler 已写但 `ENABLE_EXBOSS=False`（打开则登录 NRE） | `a1[21]`(BossInfoList) 为空，需查懒初始化 |
| 无尽深渊主题 | 淫欲/懒惰/傲慢/暴食/焚心 的 lua 部分缺失或未验证 | 只有 `sin_type=1`（普通）稳定可用 |
| `GetConfigRsp` 其余子消息 | 13/31/35/50/51/63/68/83 均未下发 | 按"是否被无空检查访问"逐个评估 |
| 战斗结算 / 下一层 | 未跑通 | 待验 |
| 红莲深渊"核心温度" | prefab 静态文本，服务端无此字段 | 只能改 UI 资源 |

---

## 五、快速开始

### 5.1 启动服务端

```bash
cd build/server
python -u mock30.py > mock30.log 2>&1 &
```

启动后应有 4 条 LISTENING（同一个 PID）：`80 / 443 / 8899 / 21019`。

> **注意**：不要 `import mock30` 做检查 —— 导入即执行，会再起一套监听。
> 查包体请在独立脚本里 `import acct30`（它没有副作用）。

停止（按端口杀，避免杀错进程）：

```powershell
$pids = (Get-NetTCPConnection -LocalPort 80,443,8899,21019 -State Listen).OwningProcess | Sort-Object -Unique
foreach ($p in $pids) { Stop-Process -Id $p -Force }
```

### 5.2 端口转发

客户端跑在模拟器里，`127.0.0.1` 指向模拟器自身，所以**每次重启模拟器或客户端后**都要重建转发：

```bash
ADB=/d/nor/MuMuPlayer/nx_main/adb.exe
E=127.0.0.1:7555
for p in 80 443 8899 21019; do "$ADB" -s $E reverse tcp:$p tcp:$p; done
```

> 服务端重启**不需要**重做转发；模拟器重启必须重做。

### 5.3 冷启动客户端

```bash
P=com.miHoYo.enterprise.NGHSoD
A=com.miHoYo.overridenativeactivity.OverrideNativeActivity
"$ADB" -s $E logcat -c
"$ADB" -s $E shell am force-stop $P && sleep 2
"$ADB" -s $E shell am start -n $P/$A && sleep 12
"$ADB" -s $E shell input tap 1280 720 && sleep 22   # 分辨率 2560×1440
```

### 5.4 判据

```bash
"$ADB" -s $E logcat -d | grep -cE "NullReferenceException|KeyNotFound"   # 期望 0
```

正常形态：出击页四卡齐全 → 无尽深渊可选红莲、排行榜 10001~10006、可进战斗 → 女武神三 tab 全解锁。

---

## 六、GM 网页

地址 `http://127.0.0.1/gm`，实现见 `build/server/gm30web.py`，挂在 80 端口与资源分发共存。

| 能力 | 说明 |
|---|---|
| 状态 | 显示 uid / 深渊层数 / 主题 / 段位 |
| 无尽深渊 | 清空进度、切主题（1/3/5/6/7/8）、切段位（11/21/31/34） |
| 重启客户端 | 自动 `adb devices` 取序列号、重建 4 条 reverse、force-stop 后拉起 |

主要 API：

```
GET  /gm/api/state
POST /gm/api/endless/reset     {"uid":10001}
POST /gm/api/endless/config    {"uid":10001,"sin_type":1,"group_level":34}
POST /gm/api/client/restart
```

> 改完 `acct30.py` / `mock30.py` **一定重启服务**，否则会出现"请求收不到回包"的假故障。

---

## 七、构建

### 7.1 启动器 / APK（`build/launcher/build.py`）

一体化流程：换资源 → 剥签名 → 重签。

```bash
python build/launcher/build.py                # 全流程
python build/launcher/build.py --skip-decode  # work/ 已存在时跳过解包
```

前置（均需自备）：

| 依赖 | 说明 |
|---|---|
| `build/apk/input/base.apk` | 原始 3.0 客户端 |
| `build/apk/input/sharedassets0_*.assets` | 已把 DispatchUrls 改成 `127.0.0.1` 的资源 |
| `build/apk/sign/bh3test.keystore` | 签名证书（**不入库**，需自行生成） |
| `build/sdk/build-tools/34.0.0` | 含 d8 / apksigner |
| `build/sdk/platforms/android-33/android.jar` | — |
| `apktool.jar` | 或 `--apktool` 指定 |

签名口令通过环境变量传入：

```bash
export KS_PASS=<你的口令>
```

自签证书：

```bash
keytool -genkeypair -keystore build/apk/sign/bh3test.keystore -alias bh3 \
        -keyalg RSA -keysize 2048 -validity 10000 -dname "CN=BH3Local, O=Test, C=CN"
```

### 7.2 Python 运行时（`build/pyrt/assemble.py`）

从 Termux deb 组装可嵌入 APK 的 Python 运行时分包，产物 `build/pyrt/payload/<abi>/`。

### 7.3 真机部署（arm64）

要点（详见 `doc/真机部署_arm64_2026-12-09.md`）：

1. 客户端地址**不在** `global-metadata.dat` 也不在 `libil2cpp.so`，而在 `assets/bin/Data/sharedassets0.assets`（JSON 文本，每条 URL 38 字节，等长替换）
2. 换签名必须先 `uninstall`（会清空 `files/`），装完要重推资源并 `chown` 到设备 uid
3. 连通性三件套缺一不可：`adb root` → `setenforce 0` → `adb reverse`
4. `adb root` 会清空已有 reverse 映射，**root 之后再建**

---

## 八、依赖工具

| 工具 | 用途 |
|---|---|
| Python 3.11+ | 跑服务端与构建脚本 |
| UnityPy / Pillow / requests | 解析 unity3d 资源、截图处理 |
| IDA Pro 9.4 + HTTP 桥 | 反编译 `libil2cpp`，按 `case N` 与 `set_field` 对齐取 protobuf tag |
| Il2CppInspector / Il2CppDumper | 生成 `dump.cs`（`CMD_ID` 常量最可靠） |
| apktool / apksigner / d8 | APK 解包重打包与签名 |
| Android SDK build-tools 34.0.0 | 同上 |
| adb | 设备操作与端口转发 |
| frida | 运行时探针（可选） |

---

## 九、踩坑记录（节选）

| 坑 | 表现 | 教训 |
|---|---|---|
| `KEYCODE_BACK` 返回 | 弹「真的要退出游戏」挡住后续点击，探针零命中 | 状态重置用 `force-stop`，别用 BACK |
| 探针挂太晚 | 进页面后才 attach，抓不到异常 | 冷启动就挂，或用模块加载轮询版 |
| 包体长度算错 | `1208` 应为 `1209` → 整包解析失败 → NRE | 改 repeated 长度必须逐字节复核 |
| 星级当解锁钥匙 | 6★ → `MaxFragment` NRE → 主界面崩 | 先查表门槛上限（`unlockStar ≤ 5`） |
| 空 140 覆盖数据 | frida 看到 `group_level=0`，误判"模块被重置" | 查自己的 139 应答 |
| 任务 id 抄错 | 技能 tab 一直锁 | 以表里的 `unlockByMission` 为准 |
| SELinux Enforcing | root 后 reverse 成功但游戏报网络失败、服务端零日志 | `setenforce 0` 后重建 reverse |

---

## 十、免责声明

本项目仅用于**逆向工程学习、协议分析与单机研究**，不提供任何在线服务、不做商业用途、不分发游戏本体。

仓库内 `build/server/ab/` 下的资源包为研究过程中生成的构建产物；游戏客户端与原始资源的著作权归 miHoYo 所有。使用者需自行合法持有游戏客户端，并自行承担使用风险。若权利人认为内容不当，请联系删除。

签名密钥与 TLS 私钥**不在仓库内**，请自行生成。
