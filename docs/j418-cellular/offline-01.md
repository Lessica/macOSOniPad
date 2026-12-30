# 第一轮离线调查 · 2026-12-29

基于 `34a18a2`，只读取开发机已有文件。未连接 iPad，未运行构建、安装或启动流程。**结论是暂缓上机。** 当前最有价值的下一份证据是匹配构建号的系统组件和启动服务清单。

<a id="o1"></a>

## O1　构建基线

[版本表](../../source/profiles/releases.json)和[板型表](../../source/patcher/boards.py)给出 J418、iPad8,10、DeviceTree.j418ap、iBoot 标签 j417，iPadOS 27.3.1（24C101）配 macOS 27.3.1（26C91）。共享 j417 引导文件符合项目设定，设备树仍须选 j418ap。

| 类别 | 本次结果 | 影响 |
|---|---|---|
| 主机 | arm64，macOS 26.6.2（25G83），活动 SDK 26.5，另有 Xcode 27.3 | 通过路径单独读取 27.3 SDK，未切换全局 Xcode |
| 工具 | Python 3.15.0、ipsw 3.1.739、irecovery、clang、xcrun 可见 | 当前 Python 缺 capstone、pyserial 和 pyusb，项目虚拟环境未建立。后两项主要用于设备操作 |
| 固件 | 项目路径未检出两份目标 IPSW、24C101 解包内核、设备树、BuildManifest、iBoot、图形及 SmartIO 固件、26C91 trustcache | O2 可用目标系统的离线提取物先行。O3 需要原始内核，不能用已改写镜像代替 |
| 构建 | 未找到匹配 KDK、符号映射、原构建清单 | 无法复现移植驱动的实际大小和剩余空间。KDK 同系列回退不能直接算精确复现 |
| 引导 | 未找到项目目录下的 macvdmtool、22G100 备用引导文件。未读取票据或核验设备卷布局 | 不影响本轮分析。后续需确认原安装时的构建参数和可用的恢复路径 |

**发现并修正板型验证偏差。** [rebuild](../../source/run.sh#L982) 原先没有将 BOARD 交给 [verify_static](../../source/patcher/verify_static.py#L33)，后者默认使用 J417。现显式传递板型。用独立临时目录、模拟的构建脚本和参数回显验证 J417、J418 两条路径。仅验证参数，未运行实际固件检查。检查器使用示例分区，且[实际构建脚本](../../source/scripts/build-bootset.sh#L69)可能优先选 22G100 引导文件，静态检查通过也不能替代最终镜像核对。

<a id="o2"></a>

## O2　通信栈对照

四组证据须分开使用。Mac SDK 26C57 与 iPhoneOS SDK 24C60 提供链接桩。开发机 25G83 可以查本机 dyld 缓存和磁盘。iPad8,10 的 23A355 和 iPhone15,4 的 24A446 只提供历史 DeviceSupport 库快照。没有一组等同于目标 24C101 / 26C91。

| 抽查对象（省略 lib 前缀） | iPhoneOS SDK | Mac SDK | 主机 25G83 同路径 |
|---|---|---|---|
| CommCenterBase、TelephonyIOKitDynamic | 有 | 有 | dyld 缓存 |
| CommCenterCommandDrivers | 有 | 有 | 独立文件 |
| CommCenterKCommandDrivers、CommCenterMCommandDrivers | 有 | 未见 | 未见 |
| BasebandManager、BasebandManagerICE | 有 | 未见 | 未见 |
| BasebandCommandDrivers、其 ARI 和 MIPC 变体 | 有 | 未见 | 未见 |
| TelephonyBasebandDynamic、ICEClient、ARI、ARIServer | 有 | 未见 | 未见 |

两个历史快照中均可见下列 arm64e 强链接依赖（仅列关键子集）。箭头表示 Mach-O 的 LC_LOAD_DYLIB，不能推出进程启动顺序或实机选择的驱动。

- CommCenterKCommandDrivers → CommCenterCommandDrivers、ICEClient、ARI
- CommCenterMCommandDrivers → CommCenterCommandDrivers、QMIParserDynamic
- BasebandManagerICE → AppleBasebandManager、ARI、ARIServer、TelephonyBasebandDynamic、TelephonyIOKitDynamic
- BasebandCommandDriversARI → ICEClient、ARI、BasebandCommandDrivers

**优先验证 ICE / ARI 这一组。** 两个快照中多种驱动并存，仅凭文件名不能判定 I19 实际走哪条路径。通用 CommCenterCommandDrivers 存在，仍不能证明有对应的硬件实现。SDK 可能省略私有库，固定路径未命中也不能排除合并、改名或动态加载。

拿到目标版本后的核对次序如下。

1. 对照两套系统的 launchd 服务、实际可执行文件、dyld 缓存和独立库，找出哪个进程选择并加载具体驱动。单列直接依赖、弱链接、运行时选择和未确认项。
2. 查 24C101 的 J418 BuildIdentity、基带固件条目、数据卷及启动服务关系。项目的[票据脚本](../../source/tools/fetch_tss_ticket.py#L214)跳过 BasebandFirmware，[设备树处理](../../source/patcher/devicetree_patch.py#L405)关闭启动时 SEP 固件加载。两者都不能单独证明基带是否能初始化。
3. 核对 SIM、注册、数据会话分别由哪些服务负责。若关键依赖无法从当前环境获得，记录首个缺失环节，先不引导。若仅剩运行时选择无法判断，为该问题设计一次被动采集。

<a id="o3"></a>

## O3　源码中的空间预算

[内核补丁](../../source/patcher/kernel_patches.py)对 AppleConvergedIPCBBControl 有以下固定位置的预留。部分受符号及功能开关影响。下表按源码预算计算，未测量实机占用。

| 用途 | 段内偏移 | KiB |
|---|---:|---:|
| VOLFS | 0x3000 | 3 |
| 指令扩展 | 0x4000 | 4 |
| XML | 0x5000 | 7 |
| EL0 fast | 0x7000 | 2 |
| DBT | 0x7800 | 10 |
| nullfs / NVRAM | 0xA000 | 4 |
| FHM | 0xF000 | 24 |

七项合计 54 KiB。另有 Rosetta、审计会话和 SysV SHM 在常规分配失败时寻找动态位置，调试功能另计。[驱动分配器](../../source/patcher/kextport.py#L1681)会扣除已预留区间，二者不能重复相加。下一步对比基线与禁用基带回收后的分配结果，分别记录总空闲量、最大连续块、对齐损耗和首个放不下的对象。

## 复核方式

在仓库根目录执行，SDK 和 Symbols 为可选项。默认使用项目路径解析器和已导出的环境变量，不执行 config.env 中的 shell 命令。可用 `--scratch` 指向既有构建目录。清单工具成功退出只表示完成盘点。

```bash
python3 -B source/tools/j418_inventory.py --host \
  --xcode /Applications/Xcode-27.3.0.app \
  --symbols "$HOME/Library/Developer/Xcode/iOS DeviceSupport/iPad8,10 26.0.1 (23A355)/Symbols"
python3 -B source/tests/test_j418_offline.py
bash -n source/run.sh
```
