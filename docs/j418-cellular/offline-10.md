# 第十轮 · 工作模式、SIM 状态与数据面在本机型上的路径

2026-12-29，基于 `a804ee1`。继续只读分析。没有运行任何库，没有接触 iPad。

**结论**　[上一轮](offline-09.md)的推断得到确认：开启射频的请求是 `CsiModeSetReq`，在线模式对这一系基带的取值是 1。PDP 辅助库有两套实现，这台机型走旧的一套，原因是内核里存在 `AppleConvergedIPCPDPManager`。旧实现里三个配置调用不进内核，只算出管道编号，网络接口由内核驱动自己向 `AppleIPAppender` 注册。`AppleIPAppender` 这个内核扩展在默认构建和蜂窝候选构建里都还在。

## 工作模式

| 项目 | 内容 | 依据 |
|---|---|---|
| 请求 | `CsiModeSetReq`，消息号 0x04860000，标签 1，4 字节 | `radio::ARICommandDriver::setOperatingMode` 0x1d739481c 调用它的构造函数 |
| 查询 | `CsiModeGetReq`，应答 `CsiModeGetRspCb` 带 24 字节 | 同库 0x1d739540c |
| 超时 | 调用方不给时为 60 秒 | 读过 |
| 取值 | 由 `radio::OpMode::convertMode` 查表 | 表在 `radio::OpMode::init` 0x2cc901430 里写入 |

| 模式 | 取值 |
|---|---|
| Online | 1 |
| LowPower | 2 |
| FactoryTest | 4 |
| Offline、Reset | 0 |
| Shutdown | 6 |
| CampOnly | 7 |
| Stewie | 无，返回 255 |

这张七项的表在一个选择函数返回 2 或 3 时使用，另两个分支分别是八项和两项。选择函数没有解析出名字，按上下文应是基带厂商，ICE 属于这一支。这一点是推断。

上一轮没能解析调用目标，是因为那份副本的调用指向共享缓存里的桩地址。这次用 `ipsw dyld extract --stubs --objc` 重取，桩的名字在符号表里，再把函数里跳出镜像的调用逐个对上名字。

## SIM 状态

命令驱动用 `IBISimAccessGetSimDataReq` 查询，消息号 0x2c810000，只带实例号。状态变化由 `IBISimAccessGetSimDataIndCb` 上报，消息号 0x2d840000，日志里打印 `simState`。状态在哪个标签、各取值的含义没有读。

## 数据面的两套实现

`ApplePDPHelperInterface::create` 0x1000067e8 根据一个开关选实现。开关在 0x100007a90 里确定：依次查五个内核服务，任何一个存在就用旧实现，都不存在才用新实现。

| 被探测的服务 | 这台机型 |
|---|---|
| `AppleBasebandPCIPDPManager` | 内核里没有 |
| `AppleConvergedIPCPDPManager` | 由 `AppleConvergedIPCBBControl` 声明，蜂窝候选内核里有 |
| `AppleBasebandPCIMAVPDPManager` | 未查 |
| `AppleBasebandPCIICEPDPManager` | 内核里没有 |
| `AirshipDaleBasebandDataPlane` | 未查 |

所以这台机型走旧实现，[第八轮](offline-08.md)里读到的 `AppleCellularDataPlane` 和 `IOACIPCNetCfgClass` 属于新实现，用不到。

| 旧实现的调用 | 行为 | 依据 |
|---|---|---|
| `init` | 打开内核服务 `AppleIPAppender` | 0x100006658 |
| `ipcContextConfig` | 直接返回 0 | 0x1000077d0，两条指令 |
| `ipcConfigSet` | 直接返回 1 | 0x1000077d8，两条指令 |
| `ipcInterfaceConfig` | 不进内核。按上下文号算出两条管道，编号为上下文号乘 6 加 1 和加 2 | 0x1000077e0，全文读过 |
| `enable`、`addFlow`、`setDormancyInterval` 等 | 经 `AppleIPAppender` 的用户客户端 | 只看了函数表 |

`AppleIPAppender` 在两份候选内核的文件集里都在，声明的类名也是 `AppleIPAppender`。内核字符串里有“unable to register network interface with AppleIPAppender”，说明接口是内核里的蜂窝网络接口类自己注册过去的。用户态需要对它做的最少调用还没有读。

激活指示 `IBICallPsActivateStatusIndCb` 的处理函数在 0x100018644。它打印激活状态、地址族、IPv4 和 IPv6 地址以及两族的 DNS，所以地址和 DNS 都随这条指示到达。24 字节的标签 5 与日志里一组六个地址数值对应，这一点是按长度推断的。

## 清点脚本

[清点脚本](../../source/tools/j418_inventory.sh)的内核服务一节加了 `AppleIPAppender`。它在默认内核里就该存在，上机时可以顺带确认。

## 复核

```bash
ipsw dyld extract <共享缓存> libBasebandCommandDriversARI.dylib --stubs --objc --cache <可写路径> --output <目录>
nm <取出的库> | awk '$2=="?"'
```

第二条列出桩地址和名字。`--cache` 必须指向可写路径，否则工具会试图把符号缓存写到只读的系统镜像里并失败。符号缓存约 1.7 GB。

## 下一步

1. 设备：在 iPad 的 macOS 里运行清点脚本。
2. 离线：读 `AppleIPAppender` 用户客户端在数据连接建立后被调用的方法，和 SIM 状态的字段。
3. 写守护进程骨架：进程名 `basebandd`、Mach 服务、ARI 服务端，先不上电。
