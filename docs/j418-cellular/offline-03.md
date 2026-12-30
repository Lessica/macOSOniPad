# 第三轮 · 配套系统的通信栈和内核容量

2026-12-29，基于 `8a50789`。仅使用项目内 24C101、26C91 和匹配的 KDK。未连接 iPad，未生成启动镜像，未改变默认功能。

**决策**　暂不消耗硬件引导。可以优先验证一个不含 SMB 客户端的独立诊断配置。更大的未决问题是基带管理与数据会话所需的用户态服务。只恢复两个 kext 尚无证据能让现有 macOS 自动接管 LTE。

## O2　原生系统对照

从对应 BuildIdentity 选择 iPad j418ap 与 Mac j274ap 的 OS 及 Cryptex1,SystemOS，核对 OS 构建号。检查 arm64e CommCenter、launchd 配置、独立库及两份系统 dyld 缓存。[机器可读结果](telephony.json)保留依赖路径、服务名和候选图。

| 检查项 | iPadOS 24C101 | macOS 26C91 |
|---|---|---|
| 启动域 | LaunchDaemons，用户 _wireless | LaunchAgents，登录用户 |
| CommCenter 参数 | 两种配置均无附加参数 | 附加 -L，含义未验证 |
| 选择条件 | 两份 plist 以 baseband 设备树项区分 | 未见该对选择条件 |
| MachServices 数 | 蜂窝 16，非蜂窝 13 | 6 |
| 直接强依赖 / 弱依赖 | 102 / 56 | 52 / 7 |
| 在本系统未解析的直接强依赖 | 0 | 0 |

两份 iPad plist 使用同一可执行文件，且都声明 com.apple.basebandd.xpc。仅看到进程或服务名无法证明蜂窝连接已建立。iPad 镜像还包含 CommCenterRootHelper、CommCenterMobileHelper、abm-helper 配置和 Carrier Bundles/iPad。配置项不代表服务已运行。

### 三层依赖差异

1. **直接 23 项。** 对照 Mac 端时将框架 Versions/A 等目录归一化，同时查找 OS 和系统 Cryptex 下的独立文件。未匹配项包括 AppleBasebandManager、AppleBasebandServices、ApplePDPHelper、libARI、libTelephonyBasebandDynamic、libBBUpdaterDynamic 和 libCommCenterMCommandDrivers。仅移除 -L 或复制一个 CommCenter 的路线缺乏支持。
2. **间接增加 12 项，合计 35 项。** 沿 iPad 缓存中的 LC_LOAD_DYLIB 继续查，遇到 Mac 路径匹配就停止。例子是 ApplePDPHelper → libIOACIPCBB → libIOACIPC。
3. **假设 ICE 和 K 都加载，再增加 15 项，合计 50 项。** AppleBasebandManager 内出现三个管理库路径，包含 libBasebandManagerICE。libCommCenterCommandDrivers 内出现 libCommCenterKCommandDrivers 路径。后者强链接 libICEClient 和 libARI。两个候选入口仍须运行时验证。

这里统计路径差异。Mac 在其他位置含同名的 ManagedConfiguration、NanoRegistry、libprotobuf 和 libprotobuf-lite。即使路径匹配也未证明 ABI、调用约定和系统服务等价。上述计数既不代表必须移植的库数，也不覆盖所有动态加载、弱依赖、辅助进程和运行时配置。

### 能与原始内核交叉核对的观测点

| 用户态线索 | 与[原始驱动](offline-02.md)对照 | 首轮应记录 |
|---|---|---|
| libTelephonyBasebandDynamic 内有 AppleBaseband、AppleConvergedIPCICEBBControl | ICE 控制类 | IOService 是否实际绑定、提供者是谁 |
| ApplePDPHelper 内有 AppleConvergedIPCPDPManager、AppleCellularDataPlane、pdp_ip%u | PDP 管理及数据通道注册项 | 分开记录管理类、数据面服务和接口出现时间 |
| libIOACIPCBB 内有 AppleCellularDataPlaneNotification | 数据面通知线索 | 对照系统日志和接口事件，不主动启动第二套控制者 |

字符串不能证明调用发生。下一步先查明固件如何准备、Baseband Data 卷如何使用，以及 AP-only 条件下哪些依赖可能缺失。固件、持久化目录、SIM 和 SEP 状态均未在设备上验证。暂不运行 iPadOS 守护进程。

## O3　空间下限与诊断版选择

[容量明细](budget.json)读取当前默认清单中的 39 个驱动，按项目的 KDK 段尺寸算法和 4 KiB 对齐求值。保留基带后，即使计入所有其余候选区，仍有缺口。

| KiB | 只读 | 可执行 |
|---|---:|---:|
| 39 个移植驱动需求 | 900 | 3,692 |
| 全部候选区上限 | 2,292 | 3,896 |
| 完整保留两个基带驱动后 | 2,208 | 3,376 |
| 保留基带后的余额 | +1,308 | **−316** |

PRELINK 已扣除 4 KiB 桩区。只读区不能承载执行代码。这个上限尚未扣除其他补丁、重定位后的预留空间和碎片。仅重新装箱不可能填补 316 KiB。另一个限制是最大的五个执行段都超过第二大池的 316 KiB，总计 2,488 KiB，大于最大池的 2,236 KiB。

### 只改变试算输入

| 假设 | 执行空间账面余额 | 现有装箱顺序 |
|---|---:|---|
| 完整保留基带，默认包 | −316 KiB | HFS 首先放不下 |
| 另去掉 udf、cd9660、webdav_fs、PPPoE、msdosfs | +8 KiB | HFS 仍放不下 |
| 另去掉 HFS | +12 KiB | 尺寸可放下，余量不足以承担全部已知固定预留 |
| 另去掉 smbfs | +224 KiB | 尺寸可放下 |
| 去掉 smbfs，同时保留 AppleStockholmControl | +144 KiB | 尺寸可放下，剩余一块连续执行区 |

最后一项保留 ApplePearlSEPDriver 作为回收候选。其他 38 个移植驱动的 OSBundleLibraries 没有声明对 com.apple.filesystems.smbfs 的依赖。不能由此推断系统其他服务没有依赖。诊断版预计无法挂载 SMB 共享，正式版本仍应保留该功能。没有修改默认包或实机。

**下一项离线验收**　以不含 smbfs 的候选配置核算全部实际预留及对齐开销，核对是否与基带区交叠，检查注册信息和依赖，再评估启动条件。当前未执行链接、运行时验证或热加载测试。144 KiB 不是最终可用余量。

## 复核

在仓库根目录执行。通信栈工具要求四个只读挂载点位于同一目录，分别名为 ipad_24C101、ipad_24C101_sysos、mac_26C91、mac_26C91_sysos。本次已卸载，保留原始 IPSW 与 source/scratch/dmg 下四份 DMG 供复核。

```bash
source/.venv/bin/python -B source/tools/j418_telephony.py source/scratch/o2
source/.venv/bin/python -B source/tools/j418_budget.py
source/.venv/bin/python -B -m unittest discover -s source/tests
```
