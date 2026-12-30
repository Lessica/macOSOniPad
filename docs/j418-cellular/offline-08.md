# 第八轮 · 机型判断、固件路径与数据面入口

2026-12-29，基于 `300617a`。继续只读分析，新增九个库的反汇编摘要，其中两个取自 26C91 的 macOS 共享缓存。没有运行任何库，没有接触 iPad。

> 更正：本轮关于基带型号判断的结论已被[首次上机结果](session-01-result.md)推翻。macOS 版的库不读硬件型号，在这台设备上答的是“没有基带”。

**结论**　[上一轮](offline-07.md)留下的最大风险基本排除：macOS 自带的基带型号判断与 iPadOS 版是同一套表和同一段解析代码，只要 macOS 用户态报告的硬件型号仍是 J418AP，它就会答出 ICE19。个性化固件在设备上的位置算出来了，macOS 版的默认位置是系统卷上的固定路径。数据面的入口也找到了：建立数据连接是三条 ARI 请求加一组 PDP 辅助库调用，网络接口由内核驱动创建。设备上的清点只需在本项目引导出的 macOS 里运行一个只列文件名的脚本即可。

## 基带型号判断

`libTelephonyUtilDynamic` 把产品编号映射到基带类型。

| 项目 | iPadOS 24C101 | macOS 26C91 |
|---|---|---|
| 产品到基带类型的表 | 186 项，位于 0x100090118 | 186 项，位于 0x1000786c8，逐项相同 |
| 从型号字符串解析产品的函数 | 0x100045bb0，16,236 字节 | 0x100024e38，16,224 字节，引用的字符串序列相同 |
| 型号来源 | MobileGestalt 的 `HWModelStr` | 写死为通用 Mac，不查 MobileGestalt。本轮原先记为“同”，是错的，见[首次上机结果](session-01-result.md) |

基带类型 8 对应固件子目录 `/ICE19`，取自 `capabilities::radio::firmwarePathSuffix` 的分支表。

没有验证的只剩一件事：本项目的 macOS 用户态里 `HWModelStr` 返回什么。[设备树补丁](../../source/patcher/devicetree_patch.py)保留了原始型号，只加了 `compatible-app-variant`，所以预期仍是 J418AP。清点脚本会顺带打印。

## 固件目录的位置

| 系统 | `personalizedFirmwarePath` 的算法 | 依据 |
|---|---|---|
| iPadOS | 软件更新组件返回的基路径，接机型后缀。基路径为 Preboot 卷下以启动清单哈希命名的目录，哈希取自设备树的 `boot-manifest-hash` | 读过 0x100028aec，MSUDataAccessor 的字符串表 |
| macOS | 固定为 `/usr/local/standalone/firmware/Baseband` 接机型后缀，不查 Preboot | 读过 macOS 副本的同名函数，112 字节 |

MSUDataAccessor 里与基带有关的两个候选子路径是 `/usr/standalone/firmware` 和 `/usr/local/standalone/firmware/Baseband`。ICE 用哪一个由一个类型参数决定，没有读到底，清点脚本两个都找。

设备现在装的是 iPadOS 27.0.1，Preboot 里的固件和票据属于那个版本，不是 24C101 更新包里的 ICE19-8.00.00。票据签的是固件各镜像的哈希，两者必须成对使用，不能拿 24C101 的镜像配设备上的旧票据。27.0.1 的基带固件与 24C101 内核里的驱动是否兼容没有依据，按协议稳定推断可以。

## 数据面

内核驱动创建接口，用户态分两部分：命令驱动通过 ARI 与基带协商，PDP 辅助库把协商结果配置给内核。

| 步骤 | 调用 | 依据 |
|---|---|---|
| 注册 | `IBINetAttachReq_V1`，日志为“Initiating automatic network attach” | 摘要 libCommCenterKCommandDrivers 0x10003a690 |
| 发起数据呼叫 | `IBICallPsStartDataCallReq`，字段含 APN、地址族、用户名、密码、认证方式 | 摘要 0x1000242c4，函数内日志名为 `activateDataContext` |
| 绑定数据通路 | `IBICallPsDataPathSetupReq`，字段含上下文号、数据通路索引、队列组号 | 摘要 0x10001aaa8，日志名为 `associateDataPath` |
| 配置内核 | `ApplePDPHelperInterface` 的 `ipcContextConfig`、`ipcConfigSet`、`ipcInterfaceConfig`，随后出现 `pdp_ip%u` | 摘要 ApplePDPHelper，连接的内核服务名为 `AppleCellularDataPlane` |

ARI 消息类都由 libARI 导出，消息经 libICEClient 的 `ice::Client` 发送。两者都在[第六轮](offline-06.md)取出的 21 个库里，守护进程可以直接链接，不用自己编码消息。iPadOS 的命令驱动一共构造 556 种 ARI 消息，上表三条是建立一条默认数据连接的主干。SIM 状态、工作模式切换和各条请求的字段取值还没有读。

基带管理库在启动成功之后做的是唤醒原因、功率上限、日志和统计，不参与数据连接的建立，守护进程不需要它。

## 设备清点的做法

清点不必在 iPadOS 里做。本项目通过 USB 引导出的 macOS 环境下可直接读取已挂载分卷，[第四轮](offline-04.md)提到过先前的实机快照里基带数据卷挂在 `/Volumes/Baseband Data`。

[清点脚本](../../source/tools/j418_inventory.sh)在这个环境里运行，用默认内核即可，不需要蜂窝候选内核，基带保持断电。它不挂载任何卷，只读挂载表，对已挂载的卷列出文件名和大小，不读文件内容，并把哈希和 UUID 样式的路径段遮掉。它回答四个问题：固件目录和 `bbticket.der` 是否还在，工厂数据里有没有校准、配置、PAC 三类，基带数据卷里有哪些 NVM 文件，这个用户态报告的硬件型号是什么。

脚本只在开发机上试运行过，确认能跑完并对不存在的路径给出“not present”。如果某个卷在 macOS 下没有自动挂载，脚本会如实报告没找到，那时再决定是否只读挂载。

## 提取工具的一处限制

`libBasebandCommandDriversARI` 和 `libBasebandCommandDrivers` 用项目的[提取工具](../../source/tools/uncache/uncache.py)取不出来，断言为“last segment is __EXTRA_OBJC not __LINKEDIT”。这是既有限制，不是[第六轮](offline-06.md)的改动引入的。本轮只需要阅读，改用 `ipsw dyld extract` 取了分析副本。这两个库不在要搬到 macOS 的 21 个库里，暂不修。

## 复核

```bash
idat -A -Ssource/tools/j418_digest.py <提取出的库>
bash source/tools/j418_inventory.sh
```

第二条在任何 Mac 上都能跑，各项会显示为不存在。

## 下一步

1. 设备，需用户操作：用默认内核引导 macOS，以 root 运行清点脚本，把输出带回来。
2. 离线：读三条 ARI 请求的字段取值、SIM 状态和工作模式切换，写出守护进程数据部分的调用序列。
3. 离线：读 libFDR 在没有 SEP 协助时的校验路径，以及工厂数据目录能否用选项改到副本。
4. 清点结果齐全后，写守护进程的启动部分，先在副本目录上做不上电的参数自检。
