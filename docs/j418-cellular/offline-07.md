# 第七轮 · 基带启动序列的静态还原

2026-12-29，基于 `3631b86`。对从 24C101 共享缓存取出的 iPadOS 库做反汇编和反编译，全部只读。没有运行任何一个库，没有接触 iPad，没有请求或读取任何票据。

**结论**　这块基带每次上电都要由主处理器重新装载，装载需要四类只存在于这台设备上的输入：个性化固件目录及其中的基带票据、工厂校准数据、基带的 NVM 文件、内存训练数据。四类输入在只读系统镜像里都没有。装载过程本身会创建和改写 NVM 目录里的文件。好消息是整条流程由 libBBUpdaterDynamic 的一个 C 接口驱动，iPadOS 的基带管理库只传三个选项，所有路径都能用选项改到别处。自写守护进程因此可以直接调用这个接口，不需要重写协议，也不需要让它碰真实的基带数据卷。下一步的前提变成：先在设备上只读清点这四类输入是否齐全。

## 方法

用项目的[提取脚本](../../source/tools/uncache_g9g12.sh)取出库，用 IDA 9.4 分析。新增的[摘要脚本](../../source/tools/j418_digest.py)为每个函数列出它引用的字符串和调用，并从类型信息恢复虚表。提取出的副本里指针仍是链式修正的磁盘编码，IDA 不解析，脚本自己读导入表来给桩函数和指针槽命名。

下文的函数地址以提取副本为准，镜像基址 0x100000000。

| 库 | 副本 SHA-256 前 16 位 | 函数数 | 恢复的虚表 |
|---|---|---:|---:|
| libBBUpdaterDynamic | `d154efd0218d72ff` | 4,085 | 164 |
| libBasebandManagerICE | `db5478a1eb102a76` | 9,494 | 113 |
| libTelephonyCapabilities | `48528979fa50c625` | | |
| libTelephonyBasebandDynamic | `e7ff3c54ca8c9755` | | |
| libPCITransport | `1c1b44c07018aae3` | | |

证据分三级。**读过**指看过反编译结果，调用顺序取自函数体。**摘要**指只看了函数引用的字符串和调用。**推断**指由名称或上下文推出。静态分析不能证明某个分支在这台设备上实际执行。

## 启动链

iPadOS 上由基带管理库发起，固件加载库执行。

| 步骤 | 做什么 | 依据 |
|---|---|---|
| 1 | 取个性化固件目录并检查它存在，不存在即报“Baseband Firmware Path Not Found” | 读过 `BootControllerLegacy::prepare` 0x10024d70c |
| 2 | 创建加载器对象，设置三个选项：`DisallowFusing` 为真、`BootMode` 为 1、`DebugArgs` 默认为 `-l 0xffffffff -v 0 -N`，可被偏好设置覆盖 | 读过 `BootControllerLegacy::bootModem` 0x10024d83c，键表在 0x100344db0 |
| 3 | 经内核的 `AppleBaseband` 服务给基带上电 | 读过同上，摘要 libTelephonyBasebandDynamic |
| 4 | 执行 `performBootup` 命令，输出里的 `done` 为真才算成功 | 读过同上 |
| 5 | 第一阶段：建立传输，连接基带的引导加载器，读加载器版本、芯片信息和熔丝状态 | 读过 0x100027b3c，摘要 0x100023074 |
| 6 | 发送 PSI。固件源里没有票据而基带已熔丝时在这里失败 | 摘要 0x10002621c、`BBUICE16Loader` |
| 7 | 连接编程器，向 PSI 取个性化参数：序列号、芯片号、随机数、公钥哈希、证书号 | 摘要 0x100023e4c、0x10012c40c |
| 8 | 准备工厂数据：用 libFDR 取出并校验校准、配置、PAC 三份数据，校验需要主处理器票据 | 摘要 0x10014e124 |
| 9 | 读 PSI 运行状态，做内存训练。已有训练数据且大小合法就直接用，否则重新训练并保存 | 读过 0x1001426b8、0x100143ad4，摘要 0x100141850 |
| 10 | 安全模式：把根清单（基带票据）发给基带，核对基带返回的哈希 | 读过 0x1001426b8，摘要 0x10014366c |
| 11 | 发送 EBL，随后由基带按文件名逐个索取镜像，主处理器从清单里找到并回传，直到基带报告完成 | 读过 0x1001426b8，摘要 0x100127e68、0x1001294b0 |
| 12 | 选项要求时等待并 ping 基带，确认协议栈就绪 | 读过 0x10002983c，摘要 0x100027e58 |
| 13 | 运行期间和关机时把基带的 NVM 同步回文件系统 | 摘要 `FSModuleICE::singleFlushOperation_sync` |

第 9 到 11 步读的是 `BBUICE18Programmer`。库里还有 `BBUICE16Programmer`，两者共用 22 个方法。ICE19 走哪一个由能力查询决定，选择点没有读，按代际推断是前者。

## 四类外部输入

| 输入 | 内容 | iPadOS 上的来源 | 只读系统镜像里 |
|---|---|---|---|
| 个性化固件目录 | `psi_ram.bin`、`ebl.bin`、各固件镜像、`bbticket.der` | 软件更新组件的 `lookupPathForPersonalizedData` 返回基路径，再接机型后缀 | 没有。`/usr/standalone/update/` 里只有未个性化的更新包，包内 15 个文件，不含票据 |
| 工厂数据 | 校准、配置、PAC | `/System/Library/Caches/com.apple.factorydata`，是指向 `/private/var/hardware/FactoryData/` 的符号链接 | 只有链接，目标在硬件卷上 |
| NVM | `static.nvm`、`dynamic.nvm`、`calib.nvm`、`prov.nvm`、`bbpac.der` | 默认根 `/private/var/wireless/baseband_data` | 空目录，实际内容在基带数据卷上 |
| 内存训练数据 | `mrc.dat` | 基带文件系统目录，具体子目录没有读 | 没有 |

更正：NVM 文件在根目录下的 `bbfs` 里，只有 `static.nvm`、`dynamic.nvm` 和 `mrc.dat`。另外三个名字对应工厂数据的类别，不是磁盘上的文件，见[第十四轮](offline-14.md)。

基带票据是按这台设备的基带序列号和芯片号签发的。项目的[票据脚本](../../source/tools/fetch_tss_ticket.py)跳过了基带固件条目，所以项目手里没有这份票据。它应当还留在设备现有的 Preboot 卷里，这一点没有验证。

## 启动过程的写入

| 写入 | 触发条件 | 依据 |
|---|---|---|
| 新建全 0xFF 的 `static.nvm`、`dynamic.nvm` | 文件不存在时 | 读过 0x1000aa9b0，以写入加创建加截断方式打开 |
| 新建全 0xFF 的 `mrc.dat` | 文件不存在时 | 读过 0x1000ab2c0 |
| 保存新的训练数据 | 基带不接受现有数据时 | 摘要 0x100141850 |
| 删除训练数据、重建目录 | 选项 `EraseEFS` | 摘要 0x1000ac8dc、0x10002621c |
| NVM 同步 | 运行期间周期性发生，关机时一次 | 摘要 `FSModuleICE` |
| 统计和启动日志 | `/private/var/wireless/Library/` 下 | 摘要 0x100065308、0x1000d5b24 |
| 修改属主 | 未读 | 摘要，四个函数调用 `chown` |

由此得出一条约束：不能拿空目录当 NVM 根去启动。加载库会自己造出空白的 NVM 交给基带，基带在没有校准和配置的状态下会做什么没有依据可以判断。

## 加载库的接口

命令共十个：`queryInfo`、`CopyIdentifier`、`performNextStage`、`performCoreDump`、`performBootup`、`performManifestCheck`、`requireSystemPartitionMount`、`requirePartitionMount`、`copyBasebandMigrationData`、`restoreBasebandMigrationData`。分发函数在 0x100032efc。

与路径有关的选项：

| 选项 | 作用 | 默认 |
|---|---|---|
| `firmwareDataFolder` | 固件目录 | 能力查询返回的个性化固件路径 |
| `firmwareData` | 直接给出固件数据，按名称推断 | 无 |
| `RemoteFSRoot` | NVM 根 | `/private/var/wireless/baseband_data` |
| `SystemRoot`、`DataRoot` | 其余路径的前缀，按名称推断 | 未读 |
| `apTicket` | 校验工厂数据用的主处理器票据 | 从文件系统取 |
| `waitForReady`、`waitForReadyDelayMilliseconds` | 启动后是否等待并 ping | 不等待。iPadOS 的管理库不传它，改为自己稍后 ping |
| `EraseEFS` | 清空基带文件系统 | 否 |

内核侧用到三个接口，都由保留下来的两个驱动提供：`AppleBaseband` 管电源和复位，`IOAppleConvergedIPCInterface` 和 `IOAppleConvergedIPCControl` 承载传输，`AppleConvergedIPCPDPManager` 管数据面。这与[第六轮](offline-06.md)的候选内核一致。

## 对移植方案的影响

1. 守护进程直接调用加载库的 C 接口，传与 iPadOS 相同的三个选项，再加上路径选项。启动协议不用重写。
2. 把四类输入的只读副本放进一个私有目录，用路径选项指过去。真实的基带数据卷不挂载、不写入，现有的[放行清单](README.md)不用放宽。工厂数据的路径是写死的符号链接，是否受 `SystemRoot` 影响没有读。
3. 上一轮把 libTelephonyCapabilities 和 libTelephonyUtilDynamic 归为“直接用 macOS 自带的”。加载库靠它们判断基带厂商和代际：13 个函数调用 `capabilities::radio::vendor` 或 `ice`，全库用到 76 种能力查询。两个系统的 libTelephonyCapabilities 里都有 ICE19 字样，但 macOS 版在这块 iPad 上会不会答出 ICE19 没有验证。答错的话加载库会走错分支。
4. 个性化固件路径来自软件更新组件。macOS 上同名接口存在，返回值对这台设备是否有意义未知。用 `firmwareDataFolder` 可以绕开它。

## 未判定

- 设备的 Preboot 卷里是否还有个性化固件目录和 `bbticket.der`。
- 基带票据是否绑定某次恢复时的随机数。若绑定，换系统后旧票据仍然有效，因为基带自身没有重刷，这一点是推断。
- libFDR 在 macOS 用户态、无 SEP 协助的环境下能否完成校验。字符串里有“允许未封存”的选项，是否能在量产设备上生效没有读。
- 第 12 步之后到数据承载之间的 ARI 消息序列。
- 数据面：`pdp_ip` 接口由谁创建、需要哪些调用。

## 复核

需要 IDA 9.4 和提取出的库。摘要生成约一分钟。

```bash
idat -A -Ssource/tools/j418_digest.py source/scratch/o8/ida/libBBUpdaterDynamic.dylib
grep -n "performBootup" source/scratch/o8/ida/libBBUpdaterDynamic.dylib.digest.txt
```

## 下一步

1. 离线：对比两个系统的 `TelephonyRadiosGetRadio` 实现，确定 macOS 版在这台设备上的回答。读工厂数据路径和 `SystemRoot` 的关系。
2. 离线：读第 12 步之后的 ARI 初始化和数据面调用，列出守护进程除启动外还要做的最少步骤。
3. 设备，只读，需用户同意：清点 Preboot 里的基带固件目录、硬件卷的工厂数据、基带数据卷的文件名和大小。不复制票据内容进仓库，不写任何卷。
4. 清点结果齐全后再写守护进程的启动部分，并先在只读副本目录上做不上电的参数自检。
