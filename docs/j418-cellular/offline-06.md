# 第六轮 · 保留基带的候选内核与用户态符号核对

2026-12-29，基于 `c2df8bc`。使用开发机上的原始 24C101 内核、26C91 KDK、缓存的符号映射和四份只读系统镜像。没有接触 iPad，没有封装、发送或引导任何镜像。

**结论**　内核侧的 M1 达成：新增的 `MACOSONIPAD_CELLULAR=1` 构建选项产出了完整打过补丁的候选内核，两个基带驱动除链接表偏移外与原版逐字节一致。默认构建与改动前逐字节相同。用户态侧给出了符号级的移植清单：21 个底层调制解调器库在 macOS 26C91 上没有缺失符号，整体搬运 CommCenter 则缺 122 个。建议不整体移植 CommCenter，改为在这 21 个库之上自写只管数据的守护进程。仍不建议上机，固件加载和基带数据卷的写入时点没有厘清。

## O3　链接阶段与提供者

[链接检查](../../source/tools/j418_linkcheck.py)只运行驱动移植这一步，在内存中比较三种情形。`port_kexts` 新增的 `preserve_bids` 只在追加回收候选时生效，保留项若同时被选为替换目标则直接报错。

| 情形 | 移植数 | 被回收的原生驱动 | 两个基带驱动 |
|---|---:|---|---|
| 默认 | 39 | SEP 凭据、SEP 密钥库、沙盒、IPC 控制、Pearl | IPC 控制被整体替换 |
| 保留，预留区连续 | 38 | SEP 凭据、SEP 密钥库、沙盒、Pearl | 仅 `__TEXT` 头部 14 字节不同 |
| 保留，预留区分散 | 38 | 同上 | 同上 |

14 字节来自五个字段：`__LINKEDIT` 的地址和文件偏移、符号表和字符串表偏移、函数起点偏移。外层链接表后移 4,571,136 字节，五个字段各加同一差值，链接数据本身未变。两种保留情形下 86,016 字节的预留区都没有被写入。

[提供者核对](../../source/tools/j418_providers.py)读取原始内核的注册项。`AppleConvergedIPCICEBBControl` 接受的提供者是 `AppleBasebandI19` 和 `AppleBasebandMacOSIce`，PDP 管理器接受 ICE 控制类。26C91 恢复包里的 14 个 Mac 内核都不含这些类名和相关包标识。Mac 内核提供不了这条链路，只能保留 iPadOS 内核里的原生驱动。

## M1　候选内核

此前的障碍是[内核补丁](../../source/patcher/kernel_patches.py)把十段代码写进 `AppleConvergedIPCBBControl` 的可执行区。现在这些位置统一经 `_cave_donor` 取得。

- 默认构建仍使用 `AppleConvergedIPCBBControl`，行为不变。
- 蜂窝构建改用 `ApplePearlSEPDriver`，段内偏移不变。两个基带驱动作为保留项传给驱动移植，默认驱动包去掉 smbfs。
- Pearl 驱动只有被移出文件集后才是死代码。移植结束时若它仍在注册表中，构建报错。未启用驱动移植时蜂窝构建不使用任何捐赠驱动，只在内核自身的空隙里分配。
- 调试热更新在蜂窝构建下同样只使用 Pearl，本轮未构建该组合。

[候选构建工具](../../source/tools/j418_candidate.py)对原始 J418 内核运行全部补丁，分别生成默认版和蜂窝版，重新解析写出的文件后逐项验收。

| 项目 | 默认 | 蜂窝 |
|---|---:|---:|
| 补丁记录 | 602 | 602 |
| 移植驱动 | 39 | 38 |
| 文件集条目 | 282 | 283 |
| 文件大小（字节） | 71,598,080 | 71,761,920 |
| 校验过的指针 | 555,099 | 553,666 |
| 捐赠驱动内的代码段 | 10 段，78,336 字节 | 10 段，78,336 字节 |
| 基带驱动在文件集中 | 0 | 2 |

蜂窝候选通过了以下各项，任何一项失败工具都以非零状态退出。

1. 两个驱动的 `__TEXT_EXEC`、`__DATA`、`__DATA_CONST` 摘要、位置、注册记录、匹配规则和依赖声明与原版相同。`__TEXT` 只有上述五个链接表字段不同。
2. 602 条补丁记录和全部已分配区间都不与两个驱动的任何区段交叠。
3. 两个驱动内的 14,336 个指针没有一个指向被移走的四个驱动（Pearl、两个 SEP 驱动、原版沙盒）。两个驱动的代码里没有直接跳出自身代码段的分支。
4. 两个驱动的直接依赖都在注册表中，Pearl 已不在文件集和注册表中。

**回归**　用改动前的补丁代码和改动后的代码各构建一次默认版，两个产物的 SHA-256 相同，均为 `fc071d48…5743`。蜂窝候选为 `aaa5d830…d5da`。产物在 `source/scratch/o6/`，不进入 Git。

**边界**　通过的是静态检查。驱动能否在这台设备上完成匹配、上电和 PCIe 枚举只能实机判定。指针检查不解码成对的取地址指令。蜂窝构建不能挂载 SMB 共享。J418 的默认构建会连 `AppleBasebandI19` 一并回收，因此默认镜像里看不到任何基带驱动是预期结果。设备树仍去掉了基带数据卷条目，见[第四轮](offline-04.md)。

## M2　用户态需要带什么

[符号核对工具](../../source/tools/j418_userland.py)直接解析两份系统的共享缓存和卷上的文件。从一组 iPadOS 二进制出发沿依赖展开，macOS 也有的库取 macOS 的版本并逐个核对导入符号（含转出口库），macOS 没有的库记入待搬运集合并继续展开。工具用宿主系统对自身做过校验，结果为零缺失。

| 起点 | 待搬运的库 | 映射大小 | 用到的 macOS 库 | 核对的符号 | 缺失（强） | 缺失（弱） |
|---|---:|---:|---:|---:|---:|---:|
| CommCenter 及 ICE 管理库、K 命令驱动 | 64 | 70.3 MiB | 178 | 21,963 | 122 | 5 |
| 六个底层库（基带控制、固件加载、ARI、ICE 客户端、IPC、PDP） | 21 | 10.7 MiB | 20 | 2,813 | 0 | 0 |

整体方案的 122 个缺口分布在 15 个 macOS 库中，另有 3 个库只缺弱符号。CoreTelephony 占 80 个，其中 75 个是 Objective-C 类。其余较多的是 libATCommandStudioDynamic 13 个、BackBoardServices 5 个、Security 和 MobileKeyBag 各 4 个。64 个库中 54 个自身没有未解析的强符号。ManagedConfiguration 和 NanoRegistry 只在 Mac 的 iOSSupport 目录下有同名库。

底层方案的 21 个库覆盖了与原始驱动对应的全部用户态入口。

| 库 | 作用（按导出名和字符串推断） | 对应的内核服务 |
|---|---|---|
| libTelephonyBasebandDynamic | 上电、复位、读取状态 | AppleBasebandI19 |
| libBBUpdaterDynamic 及 ETL、KTL、HSFiler 等 | 向调制解调器加载固件和校准数据 | PCIe 传输 |
| libPCITransport、libIOACIPC、libIOACIPCBB | 环形缓冲和管道 | AppleConvergedIPC |
| libARI、libICEClient | 控制消息的编解码与收发 | ICE 控制类 |
| ApplePDPHelper | 数据承载与网络接口配置 | PDP 管理器、数据面 |

**路线**　自写一个只负责数据的守护进程，直接使用这 21 个库：确认内核服务、启动调制解调器、读取 SIM 和注册状态、激活一个数据承载、配置 `pdp_ip` 接口。这样不需要补 122 个符号，也不引入 SpringBoard、设置助理、激活等依赖。代价是启动序列和 ARI 消息顺序要自己还原，首次实机会话应先只做读取。

符号齐全只说明加载时能完成绑定。Objective-C 方法、结构布局、XPC 和 Mach 服务及运行时配置都不在核对范围内，只在字符串里出现的库需要手工列为起点。

## 提取

用项目已有的[提取脚本](../../source/tools/uncache_g9g12.sh)把 21 个库逐个取出、重建绑定表并改标为 macOS 27.3。产物在 `source/scratch/o7/modem/`，共 19,080,592 字节，没有放进任何系统卷，也没有加载运行过。

首轮 18 个成功、3 个中止。排查中又发现一个不报错的缺陷。三处都修在[提取工具](../../source/tools/uncache/uncache.py)里。

| 现象 | 原因 | 处理 |
|---|---|---|
| libBasebandSharedServices、libETLSAHDynamic 中止 | 镜像只有代码段和一个认证数据段，没有 `__got` 或 `__data`，重建的指针池无处安放 | 找不到常用节时，改用可写数据段里任一有内容的节，优先指针节 |
| libETLDynamic 中止 | LZ4 解码器把查找表放在代码节里且没有数据标记，其中一个字被当成跳出镜像的分支 | 目标解析不出符号时，若所在函数此前出现了未分配的指令编码，判为表数据并保持原样。否则仍然中止 |
| 12 个库的 C++ `type_info` 虚表指针绑定到 `__cxxabiv1::*type_info` 的析构函数 | 符号辅助程序把“虚表符号加 16”读成了指针槽，取了槽里存的函数名。该函数不导出，弱绑定后得到空指针 | 目标恰好位于某个导出虚表符号之后 16 字节时，绑定到该符号并带加数 16 |

前两处只影响此前会中止的输入。第三处会改变所有含 C++ 类型信息的镜像的输出，包括图形栈，那些镜像本轮没有重新提取或测试。

提取脚本把所有绑定写成弱的全局名字查找，缺失的符号不会让加载失败，只会在调用时得到空指针。因此加了[独立校验](../../source/tools/j418_userland.py)：每个文件须标记为 macOS、带绑定表、导出与依赖列表与缓存中的原件一致，并且 3,438 个绑定名都能在原件导入它的那个库里找到。修复后 21 个全部通过。有 27 个名字与原件的导入名不同，是同一地址的别名，例如 `_memmove` 记为 `__platform_memmove`，它们都由某个直接依赖导出。

## 复核

前两条不需要挂载系统卷，其中一组测试在找不到宿主共享缓存时跳过。第三条要求四个只读挂载点位于 `source/scratch/o2/`，名称同[第三轮](offline-03.md)，`--extracted` 可省略。候选构建约需一分半钟。

```bash
source/.venv/bin/python -B -m unittest discover -s source/tests
source/.venv/bin/python -B source/tools/j418_candidate.py > source/scratch/o6/candidate.json
source/.venv/bin/python -B source/tools/j418_userland.py source/scratch/o2 --extracted source/scratch/o7/modem > source/scratch/o7/userland.json
source/.venv/bin/python -B source/tools/j418_providers.py
```

## 下一步

1. 还原启动序列：固件包里各镜像的加载顺序、校准数据的来源、哪些步骤会写基带数据卷。只读分析 libBBUpdaterDynamic 和 libBasebandManagerICE，不运行。
2. 写守护进程的只读部分：确认四个内核服务存在、读取基带状态和复位线。这一步可以与被动采集共用首次会话。
3. 设备树需要恢复基带数据卷条目，或者明确给出不挂载该卷时的替代路径。两者都要先离线评估。
4. 首次硬件引导仍按[放行清单](README.md)逐项确认，本轮没有改变其中任何一项的状态。
