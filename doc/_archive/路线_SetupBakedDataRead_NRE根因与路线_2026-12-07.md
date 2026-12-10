# apk29 · SetupBakedDataRead NRE 根因与路线（2026-12-07 IDA 深度分析）

> ⚠️ **本文第一、二节的「CommonIDModule 未创建 → NRE」根因已作废，标记为【待修订】。**
> 实测（见 7.10~7.13）：单例非空、索引为空、启动序列跳过了 `CheckAndLoadDataAsset`。
> 请以 7.13 节为准。

> 分析环境：局域网 IDA 只读查询服务 `http://192.168.0.103:31338`（libil2cpp_x86.i64，282,205 函数，亚服 2.9.0 x86）
> 方法论参考：`D:\BH3\2.9\docs\`（日服 2.9 实现归档，19 篇）
> 对应已知卡点：STATUS.md 「四、卡住的点」——`GlobalDataManager.SetupBakedDataRead` NRE

---

## 一、结论先说【待修订】

**根因已 100% 坐实，不再是猜测**：

> `Singleton<CommonIDModule>.get_Instance()`（`0x3F093C8`）在 `SetupBakedDataRead` 调用时，其托管静态字段尚未被赋值（为 null）。调用方 `Miscs.LoadResource_PackedIndexConfigContainer_`（`0x2E5802C`）对此没有做任何空检查，继续用 null 实例去调 vtable 方法，触发失败兜底分支，该分支**主动构造并 `throw` 了 `System.NullReferenceException`**——这不是"数据没读到的静默失败"，是代码本身写死的异常抛出点。

这推翻了此前「数据没问题、权限没问题，但客户端仍不认」的悬而未决状态：问题根本不在文件系统层（StringMap 文件、权限、XOR/AES 解密全部正常），而在**托管层某个全局单例的初始化时机**——`CommonIDModule` 在 `SetupBakedDataRead` 执行时还没被创建。

---

## 二、完整调用链（IDA Hex-Rays 反编译逐级验证）【待修订】

```
MoleMole_GlobalDataManager__SetupBakedDataRead                     @0x30E05D8
  → Miscs.LoadResource_PackedIndexConfigContainer_("_Baked/StringMap", a3=0, ...)   @0x2E5802C
        a3==0 分支：
        → Singleton<CommonIDModule>.get_Instance()                 @0x3F093C8
              返回 **null**（托管静态字段从未被赋值，get_Instance 本身无保护，原样返回）
        → Instance == 0 → goto LABEL_53
LABEL_53:
        → sub_449ED76()                      [void __noreturn]      @0x449ED76
              → sub_449EDA8(a1)               [void __noreturn]      @0x449EDA8
                    → sub_44AC96C()                                    // 取 TypeInfo
                    → sub_449F5D6(v1, "System", "NullReferenceException", a1)  // 构造异常对象
                    → sub_449EC4E(v2)                                   // il2cpp_raise_exception —— throw
```

**`sub_449EDA8` 反编译原文（铁证）：**
```c
void __cdecl __noreturn sub_449EDA8(int a1)
{
  int v1; // eax
  int v2; // eax

  v1 = sub_44AC96C();
  v2 = sub_449F5D6(v1, "System", "NullReferenceException", a1);
  sub_449EC4E(v2);
}
```
两层 `__noreturn` 标记（IDA 静态分析认定这两个函数绝不会返回）+ 字符串常量 `"System"` / `"NullReferenceException"` 直接写在反编译代码里——这就是 NRE 异常的构造现场，与 STATUS.md 记录的报错类型完全吻合。

`CommonIDModule.get_Instance()` 被 **27,494 处**代码引用，是整个客户端最核心的全局单例之一，但其反编译显示**没有任何 `.cctor`/懒初始化保护**，纯粹读一个静态字段后直接返回——任何在它被真正赋值之前调用它的路径都会拿到 null。

---

## 三、参考日服（D:\BH3\2.9）实现后的交叉验证

日服 2.9 项目是同一套方法论、更早完成的实现，其文档体系印证了这次分析方向：

1. **`docs/00_公共约定.md` §3 明确记录过同类坑**：
   > "`StringLiteral` 取值前先核样本；IDA 判空 `if(x==0) goto LABEL_N` 汇聚到 `sub_45A646A()` 即 raise，不是'静默跳过'"
   > "普通 `*Reader` 在资产为 null 时静默返回…… `Extend` 类对 null 全部 NRE，对空列表安全"

   —— 这条经验直接命中本次分析：**同样是"判空汇聚到一个函数"，必须先验证那个函数是不是 `__noreturn` 的异常构造点，而不能假设它是安全返回**。本次用这条经验去查 `sub_449ED76`/`sub_449EDA8`，一次性验证成功。

2. **`docs/运行时资源构成.md` 把资源分三类（A 服务端下发 / B CDN下载 / C 客户端自生成）**，日服当年的卡点是 **B 类**（`*_gal_*.unity3d` 动画包）完全缺失，表现为**静默**的 T-pose/无台词（日志无报错）。
   
   亚服当前这次卡点性质不同：**StringMap 属于 A 类**（服务端下发的 625 个 ExcelOutputAsset 之一），A 类文件本身已验证齐全可读；卡点不是"资源缺失"，而是**托管层单例未初始化**——比日服当年的坑更好定位，因为有明确异常堆栈，不是静默失败。

3. **`docs/B7_环境固化与登记表.md` 的方法论**：建议给 apk29 也建一张类似 `REGISTRY.md` 的登记表，记录 625 张自造表里哪些是真实依据（S0/S1）、哪些是瞎编占位（S2/S3），防止后续越改越乱——这条对亚服当前阶段同样适用，见下方路线第 4 项。

---

## 四、路线（按优先级）

### P0 — 定位 CommonIDModule 该在何时被创建
`get_Instance` 本身干净、无保护，说明问题在"谁、什么时候该 new 它却没 new"。下一步：
1. 查 `MoleMole_CommonIDModule___cctor`（102 字节）反编译，确认它是否只是声明静态字段、真正赋值逻辑在别处（典型 il2cpp 单例模式是在某个 `Awake`/模块初始化函数里 `new CommonIDModule()` 并赋值给单例字段）。
2. 搜索对 `CommonIDModule` 构造函数（`.ctor`）的调用点——哪个模块的启动流程负责创建它。
3. 对照客户端启动时序：`SetupBakedDataRead` 是在数据层初始化阶段调用的，如果 `CommonIDModule` 本该在**登录成功之后**才创建，而 `SetupBakedDataRead` 在登录之前就跑到了，就是**调用时机问题**，不是"缺数据"问题。

### P1 — frida hook 实测时序（验证 P0 的假设）
- hook 两点：`Singleton<CommonIDModule>.get_Instance`（`0x3F093C8`）与它对应的 `.ctor`，各打一条时间戳日志。
- 对照 `SetupBakedDataRead` 调用时刻，看 `.ctor` 是"从未被调用过"还是"调用时机晚于 SetupBakedDataRead"。
- 这步比继续静态分析更快出结论——用户已在装 frida。

### P2 — 若确认是时机问题，两种修法
| 方案 | 做法 | 风险 |
|---|---| ---|
| a. 托管层 hook | frida 在 `SetupBakedDataRead` 执行前，提前手动触发 `CommonIDModule` 的创建路径 | 低，不改 so，可随时撤 |
| b. 调用顺序回退 | 如果能确认是"缺了某个上游协议/流程没跑到"（比如某个登录后的 Rsp 没收到才创建该单例），应在 mock29 侧补上那个流程，而不是在客户端强行提前初始化 | 中，需要先用 P0/P1 查清楚上游依赖 |

**原则（抄日服 00_公共约定 §4）：一次只改一个变量，只认正向标记（某函数命中、某页面出现），不用"无异常"判定通过。**

### P3 — 降级/取消的路线
- ~~核对 `build.status`/`LocalDataVersion` 标记文件缺失~~：已有更确切的根因，文件标记路线价值降低，可延后或放弃。
- ~~清空 `files/Data` 重新下载~~：A 类资源已验证齐全，不是本次卡点原因，同样降级。
- 官方表包 AES 解密（`AB_CRYPTO.md` 的 `ENCRYPTED_KEY` 恒为 null）：已确认是死代码分支，继续维持"不是必须路径"的结论，优先级最低。

### P4 — 流程建设（借鉴日服 B7 登记表机制）
给 apk29 建一张类似日服 `REGISTRY.md` 的登记表，记录 mock29 现有 625 张自造下发表里：
- 哪些字段是真实抓包/官方真值（S0/S1）
- 哪些是从 1.9/2.4 借用、经过字段重排的参考值（S2）
- 哪些是纯占位默认值（S3，例如可能影响 `CommonIDModule` 初始化判断的某个开关字段）

这张表能帮 P0/P1 更快排查"是不是因为某张自造表的某个占位字段，导致客户端判断条件走到了不该走的分支"。

---

## 五、关键地址索引（本次新增，供后续查询复用）

| 符号 | 地址 | 说明 |
|---|---|---|
| `GlobalDataManager.SetupBakedDataRead` | `0x30E05D8` | 卡点入口（**本文地址正确**；`STATUS.md` 里的 `0x30E60D8` 是我换算错了，实测调用栈 `0x30E06BD` 就在本函数 +0xE5 处） |
| `Miscs.LoadResource_PackedIndexConfigContainer_` | `0x2E5802C` | 通用资源容器加载器 |
| `Singleton<CommonIDModule>.get_Instance` | `0x3F093C8` | 返回 null 的单例访问器（泛型共享，全类型共用这一个地址） |
| `CommonIDModule..ctor` | `0x3EA29E0` | **实测从未被调用**（见第七节） |
| `Singleton<T>.Create` | `0x3F19AD3` | 所有模块共用的泛型创建方法 |
| 模块启动函数 | `sub_33F7B61`（2305 字节） | 22 次 `Create()` 全部来自这里 |
| `sub_449ED76` | `0x449ED76` | `__noreturn`，NRE 抛出链第一层 |
| `sub_449EDA8` | `0x449EDA8` | `__noreturn`，实际构造并 throw `System.NullReferenceException` |

---

## 七、实测结论（frida 5 轮，2026-12-07 17:5x）

**手段**：设备侧 `frida-server-16.7.19-android-x86`（32 位，与 32 位游戏进程匹配），宿主 `frida 16.7.19`。
因为该设备是 64 位系统 + 32 位游戏，`dev.spawn()` 会报 `unable to handle 64-bit processes`，所以用
**「`am start` 后立刻 attach」的抢跑法**（`apk29/frida/run_race.py`，实测 0.22~0.38s 挂上 hook，早于数据初始化）。

### 7.1 NRE 路径确认（推翻我此前的“有判空所以不炸”）

`dec/load_picc.c` 第 86~122 行，`a3 == 0` 分支原文：

```c
v18 = MoleMole_Singleton_CommonIDModule___get_Instance(0, unk_58B8F6C);
if ( v18 == 0 )
  goto LABEL_53;                     // ← 判空的目的地就是抛出点
v17 = (*(*(a5+24)+8))(v18, name, a4, ...);
...
LABEL_53:
  sub_449ED76(v15, v14);             // il2cpp NRE throw
```

`SetupBakedDataRead` 调它时 `a3` 正好是 **0** ⇒ 单例为 null ⇒ **必然** goto LABEL_53 ⇒ NRE。
**本文第二节的结论成立**，我之前说“有 null 检查所以不会走到抛异常”是误判——那个检查只是把 null 导向抛出点。

### 7.2 运行时时间线（一次完整启动）

```
0.22s  attach 成功，hook 装上
...    LoadPICC("Data/_BothLocalAndAssetBundle/LocalDataVersion")   -> 非空
...    LoadPICC(".../GraphicsSettingConfig/VolatileSetting")        -> 非空
       Create × 22   （全部来自 sub_33F7B61，nGet=1363 次 get_Instance）
       SetupBaked.enter
       BT: 0x30E06BD ← 0x30ECBD4 ← 0x3D61008 ← 0x1320EC2   （确认由 SetupBakedDataRead 发起）
       LoadPICC("_Baked/StringMap") -> NULL
```

**`CommonIDModule..ctor`（`0x3EA29E0`）在整轮 20 秒里一次都没触发。**
⇒ 单例确实没被创建，且不是“晚于”，是**这一轮压根没创建**。

### 7.3 谁该创建它（已定位到槽位）

- `CommonIDModule` 没有直接 `new`：`xrefs(0x3EA29E0)` 只有 2 条 —— **但注意：`0x3EA29E0` 并不是它的 .ctor**（见 7.7 更正）。
- 22 次 `Create()` 全部来自 `sub_33F7B61`，每次传不同的 MI 槽（`unk_58C2090`、`58C2094`、`58C2098`…），4 字节一个连续排列。

### 7.7 槽位已定位 + 两条重要更正（frida 实测）

**① 槽位 = `0x58C209C`（第 4 个 Create）**

做法：从 `get_Instance` 的 MI 槽（`0x58B8F6C`）取 `MethodInfo*` → `il2cpp_method_get_class` 拿到
`Singleton<CommonIDModule>` 的 `klass` → `il2cpp_class_get_methods` 枚举出 `Create` 的 MI →
在同一次运行里把它的值与 22 个槽逐一比对：

```
SetupBaked.enter nCreate=22 cidMI=0x97460c08 cidCalledAt=3 seenN=22
CID-CALLED
```

`cidCalledAt=3` 表示 **它就是第 4 次 Create（下标 3）传进去的那个 MI**。
对应的反汇编调用点：`0x33F7EA3`（`sub_33F7B61+0x342`），压栈序列是
`lea eax,(unk_58C209C-…)[ebx] / mov eax,[eax] / mov [esp+4],eax / mov [esp],0 / call Create`。

**② 更正：`0x3EA29E0` 不是 CommonIDModule 的 .ctor**

IDB 查证该地址是 `MoleMole_ComboLevelStastics__OnLevelComboChanged`（size 709），
`dump.cs` 里给 `.ctor` 标的 `RVA 0x3EA29E0` 在这一点上不可信。
⇒ **此前“ctor 整轮从未被调用”是假阴性**，不能作为证据。

**③ 更正：Create 前面没有守卫**

`dec/module_boot.c` 第 118~123 行：

```c
if ( ... unk_58A79D8 类初始化 ... ) sub_447C7DA(unk_58A79D8);
MoleMole_Singleton_SealedPropsGamePlayMgr___Create(0, unk_58C209C);   // ← 无条件调用
```

所以“守卫为什么没放行”这个问法不成立 —— **它被调用了**，是调用之后没产生实例。

### 7.8 现在真正的问题

Create 被调用（第 4 个，无条件），但 `SetupBakedDataRead` 里 `get_Instance` 仍然是 null。
⇒ 卡点不在“有没有调用/有没有守卫”，而在 **`Singleton<T>.Create()` 执行完却没有让 `get_Instance` 读到实例**。

`Singleton<T>` 的静态字段是 `private static T _instance`，`get_Instance` 的取法是 `**(klass+0x50)`
（反编译原文 `return **(v9 + 80);`）。**但这个偏移尚未在运行时交叉验证**：

- 实测第 4 次 Create 之后读 `*(klass+0x50)` 得 `sf=0x1F2C10`、`field0=0x221B40` —— **都是低位地址，不是堆指针**，
  说明 `klass+0x50` 对“泛型实例类”并不指向 static_fields（或 `il2cpp_method_get_class` 返回的是泛型定义类）。

⇒ 下一步必须先用 **`il2cpp_field_static_get_value`**（已导出）或“在 klass 结构里扫堆指针”的办法，
把 `_instance` 的真实位置定出来，再判断 Create 到底有没有赋值。
**在这之前，P2a 的“已赋值”结论不成立**（当初 `field=0x98c620` 同样是低位可疑值）。

### 7.10 实测推翻根因：单例其实是**非空**的

按你的建议复刻取址链（`klass=*(mi+12)` → `*(klass+84)` → `*(…+80)`），在 `Create` 与 `get_Instance`
的 `onLeave` 里同时读同一地址，结果：

```
Create#4 enter  a1=0x9749cb78  klass=0x9749c9f8  sf=0x1EFC10  val=0x0
Create#4 leave  val=0x22EB40                    ← Create 写入成功
getInstance(CID) ret=2288448(0x22EB40)  sf=0x1EFC10  val=0x22EB40   ← 反复命中，非空
```

⇒ **`Singleton<CommonIDModule>.get_Instance()` 在 `SetupBakedDataRead` 期间返回的是有效对象（0x22EB40）**。

**结论修正（第三次，也是最关键的一次）**：本文第一节「单例未创建导致 NRE」**不成立**。
此前判 null 的两个来源都不可靠：

1. 早先用 `NativeFunction` 手调 `get_Instance(0, *(0x58B9008))` 得到 0 —— 传错了 MI 槽；
2. 用 `il2cpp_method_get_class` 拿到的 klass 是**泛型定义**，按 `klass+0x50` 读到的 static_fields 是错的。

### 7.11 NRE 的真正来源

`LoadPICC` 在单例非空时走的是 `a3==0` 分支里的虚调用 `(*(*(a5+24)+8))(instance, name, a4, …)`，
该调用返回 0（`_Baked/StringMap` 没被加载出来）→ `LABEL_39` 判断 `op_Inequality(v12,0)==0` → 返回 0。

回到 `SetupBakedDataRead`，容器为 0 → 跳出循环 → 落到函数尾部：

```c
  sub_449ED76();          // il2cpp raise（NRE）
  sub_30CAF46();
  return MoleMole_GlobalDataManager__LoadDataReader();
```

⇒ **NRE 是“StringMap 容器加载失败”的下游后果，不是单例缺失**。

### 7.12 下一步

hook `LoadPICC` 里那个虚调用：`fp = *( *(a5+24) + 8 )`（a5 = 第 5 个参数），
把 `fp` 反汇编/反编译出来，看它为什么对 `_Baked/StringMap` 返回 0
（是索引里没这个条目、还是 AB 打不开、还是 CRC/解密失败）。

### 7.9（已被 7.10 推翻，保留备查）

1. 定 `_instance` 真实地址：扫 `klass` 前 0x100 字节里指向堆（0x9xxxxxxx）的指针，逐个检查其首 dword 是否为合法对象
   （对象头 +0 是 klass 指针，可与 `Singleton<CommonIDModule>` 的 klass 比对）；
2. 在 Create 的 `onLeave` 里读这个地址 → 判断“Create 是否真的赋了值”；
3. 若确实没赋值 → 反编译 `Create`（`0x3F19AD3`）看它走的分支（大概率依赖 GameObject/场景就绪）；
4. 若已赋值但 `get_Instance` 仍返回 0 → 说明 `get_Instance` 读的是**另一份** static_fields（泛型实例 vs 泛型定义），
   要按 3 的方法把两边对齐。

### 7.4 下一步（P0 收尾，还没做完）

1. 把 `sub_33F7B61` 反汇编里 `call Create` 前的 `push imm32` 全部抓出来，得到 MI 槽清单；
2. 运行时读每个槽 → MI → `klass->name`（`Il2CppClass+8`）→ 找出 `CommonIDModule` 那个；
3. 对着那个调用点看守卫条件（大概率是某个 `get_Instance`/配置判断），就能定性是「数据缺失导致守卫为真跳过」还是「顺序问题」。

> 试过直接在 `Interceptor` 里读 `args[1]` 当 MI，拿到的是代码地址（`0x30EC83F0`），说明 x86 泛型共享的传参不是“最后一个是 MI”，得按 7.4-1 的办法从**调用点立即数**取槽地址，再读槽值。

### 7.5 调用点的真实形态（反汇编已抓）

```asm
033F7DB6  lea  eax, (unk_58C2090 - 57911C4h)[ebx]   ; PIC 取槽地址
033F7DBC  mov  eax, [eax]                           ; eax = *(槽)  ← 运行时是个代码地址
033F7DBE  mov  [esp+4], eax
033F7DC2  mov  dword ptr [esp], 0
033F7DC9  call MoleMole_Singleton_SealedPropsGamePlayMgr___Create   ; 实为泛型 Singleton<T>.Create
```

⇒ 每个模块的 Create 调用点传的是 `(0, *(槽))`，22 个槽在 `0x58C2090`~`0x58C20C0` 连续排列（4 字节一个）。
启动极早期读这些槽还是 0（il2cpp 元数据用法槽是懒初始化），要在 Create 已经跑过之后读才有值——
这也是本轮扫槽返回 0 条的原因。

### 7.6 P2a 的可行性（新发现，关键）

`libil2cpp.so` **导出了**这些 API（`libil2cpp.so_report.txt` 的 exports 段）：

```
il2cpp_runtime_invoke      0x04484CB8   ← 可以 invoke 任意 MethodInfo
il2cpp_method_get_class
il2cpp_class_get_methods
il2cpp_field_static_get_value
il2cpp_field_set_value
il2cpp_object_get_size
il2cpp_class_from_type
```

⇒ **可以在 frida 里直接补建这个单例**，不需要改 so、不需要重签 APK：

1. 从 `SetupBakedDataRead` 的 `get_Instance(0, unk_58B8F6C)` 槽拿到 `MethodInfo*`；
2. `klass = il2cpp_method_get_class(mi)`；
3. 用 `il2cpp_class_get_methods(klass, &iter)` 找 `.ctor` 的 `MethodInfo`；
4. `obj = il2cpp_runtime_invoke(ctor, NULL, NULL, &exc)`；
5. 静态字段写入：`sf = *(klass + 0x50)`（`get_Instance` 里的 `**(klass+80)`），`*(sf) = obj`。

这一步做完，`get_Instance` 立刻非空，`LoadPICC("_Baked/StringMap")` 就能走到真正的加载分支，
可以一次性验证「单例缺失」是不是唯一阻塞点。

### 7.13 最终根因（2026-12-07 18:5x，frida 实测）

**索引从未被灌入，因为启动序列跳过了「加载数据版本」这一步。**

| 探针 | 地址 | 18s 内是否命中 |
|---|---|---|
| `MonoGameEntry.CheckAndLoadDataAsset` | `0x2724383` | ❌ 从未 |
| `MonoGameEntry.CheckAndLoadEventAsset` | `0x2724A0F` | ❌ 从未 |
| `AssetBundleManager.LoadVersionFile` | `0x2313C5B` | ❌ 从未 |
| `AssetBundleManager.SetAssetBundleDict` | `0x2EBA7F6` | ❌ 从未 |
| `GlobalDataManager.SetupBakedDataRead` | `0x30E05D8` | ✅ 4.0s（随后 `_Baked/StringMap` 返回 0 → NRE） |

旁证：mock29 全日志 `asset_bundle` 请求 **0 次**，只有 `query_dispatch` / `query_gateway`。

`GetVersionAssetBundleInfo`（`0x2EBC5DA`）的分支（字面量已核）：
- `type == 0`（DATA_FILE）→ `DataVersion`（`0x58DAC94`）
- `type != 0`（RESOURCE_FILE）→ `ResourceVersion`（`0x58DAC98`）+ `event`（`0x58DAC9C`）

`LoadVersionFile` 的两个调用者：
- `MonoGameEntry.CheckAndLoadDataAsset`（`0x2724383`，上报 state 9）
- `MonoGameEntry.CheckAndLoadEventAsset`（`0x2724A0F`，上报 state 11）

⇒ 下一步：hook `CheckAndLoadDataAsset` 的三个调用者（`sub_2724167` / `sub_2722D88` / `sub_272A8A7`）
与 `UIUtil.TryReportGameStateForLogin` 的 state 号，定位状态机在哪一步跳过了 9。
