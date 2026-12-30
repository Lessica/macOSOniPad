# 第十二轮 · 守护进程要调用的接口

2026-12-29，基于 `4744081`。只读分析。没有运行任何搬来的库，没有接触 iPad。

**结论**　守护进程需要的三组接口都有只用普通 C 类型的入口，不必复刻 iPadOS 那几个 C++ 包装类的内存布局：固件加载库是 CoreFoundation 风格的 C 接口，ARI 客户端有一组静态函数，消息对象只需要构造、填指针、发送。固件加载库的三个根目录都能用选项改，所以头几次启动可以让它只碰 NVM 的副本，不碰真正的基带数据卷。

用户报告这台设备在 iPadOS 27.0.1 下的调制解调器固件版本是 8.00.00，与项目基线更新包里的 ICE19-8.00.00 同号，[第八轮](offline-08.md)担心的版本差基本不成立。两边镜像是否逐字节相同没有验证，守护进程仍只用设备上成对的固件和票据。

## 固件加载库

| 入口 | 原型 | 依据 |
|---|---|---|
| `BBUpdaterExtremeCreate` | 无参数，返回加载器对象 | 反编译 0x1001797c0，转调带错误参数的版本并传 0 |
| `BBUpdaterSetOptions` | 加载器、选项字典、错误出参 | 基带管理库 `bootModem` 0x10024d83c 的调用 |
| `BBUpdaterExecCommand` | 加载器、命令名、输出字典出参、错误出参 | 反编译 0x100179e54 |
| `TelephonyBasebandCreateController` | 分配器，返回控制器。内部先问基带类型，认不出时报“Device not supported” | 反编译 |
| `TelephonyBasebandPowerOnModem` | 控制器、一个布尔值，iPadOS 传 1 | 同 `bootModem` |

基带管理库只调用一次 `performBootup`，随后要求输出字典里 `done` 为真。

控制器的创建依赖 macOS 自带的基带类型判断，这正是[探针](../../source/shims/j418_modem_probe.c)的 `radio` 模式要在设备上回答的问题。

## 三个根目录

选项在 `BBUpdaterSetOptions` 的处理函数 0x100020ad4 里读出，存进一个全局的表，连它在内共 27 个函数引用这个表。

| 选项 | 缺省值 | 用途 |
|---|---|---|
| `RemoteFSRoot` | `/private/var/wireless/baseband_data` | NVM 所在目录。0x1000e3a34 的日志是“Setting baseband FS partition root to” |
| `SystemRoot` | 空 | 前缀，具体拼到哪些路径上没有读全 |
| `DataRoot` | 空 | 同上 |
| `firmwareDataFolder` | 无，缺省由基带能力库给出 | 固件目录，在 0x100030d4c 读出 |

基带管理库启动时只设 `DisallowFusing`、`BootMode`、`DebugArgs` 三项，路径全用缺省值。守护进程应当四项全部显式给出。`RemoteFSRoot` 指向副本时，[第七轮](offline-07.md)列出的新建和改写 NVM 文件都落在副本里。

工厂数据路径 `/System/Library/Caches/com.apple.factorydata` 由 0x100155364 拼出。[第十三轮](offline-13.md)确认它与 `SystemRoot` 拼在一起。库里另有写死的 `/var/wireless/baseband_data/bbfs/`，属于另一个基带系列的代码，ICE 不走。但 ICE 自己也把 NVM 放在根目录下的 `bbfs` 里，见[第十四轮](offline-14.md)。

## ARI 客户端

| 入口 | 原型 | 依据 |
|---|---|---|
| `AriHostRt::Init` | 设备名、就绪回调块、回调队列、超时倍数。倍数必须大于 0 | [第九轮](offline-09.md)，libARIServer 0x1000168e4 |
| `AriHost::RegisterClient` | 客户端名、客户端号出参、队列、一个无符号数，包装类传 0xFFFFFFFF | `ice::Client::start` 0x100002a70 |
| `AriHost::ContinueTransactions` | 客户端号右移 8 位后的低 7 位。只在已经注册过时调用，见[第十三轮](offline-13.md) | 同上 |
| `AriHost::RegIndication` | 消息号、客户端号、回调块 | libICEClient 的导入 |
| `AriSdk::MsgBase::send` | 消息对象、客户端号、应答回调块 | 反编译 libARI 0x1000794fc |

回调块的参数都是字节指针和长度。应答和指示用对应的 `…RspCb`、`…IndCb` 类从字节构造再 `unpack`，字段按[第九轮](offline-09.md)的布局表读。

消息对象的布局：头部 64 字节，其中偏移 28 是超时，偏移 32 是一个标志字节；每个定长字段是一个指向值的指针，变长字段占 24 字节。数据呼叫请求的对象是 424 字节。

所以 libICEClient 不是必需的，它只是这组静态函数的包装，外加一个记录日志的嗅探接口。

## 复核

本轮没有新增工具。各地址可用 [摘要脚本](../../source/tools/j418_digest.py) 的输出和 IDA 核对，提取副本的 sha256 前缀见[第七轮](offline-07.md)和[第九轮](offline-09.md)。

## 下一步

1. 设备：按[首次会话计划](session-01.md)执行。
2. 离线：确认工厂数据路径是否受 `SystemRoot` 控制，读 libFDR 在没有 SEP 协助时的校验路径。
3. 写守护进程：先做到启动成功并查询工作模式，不改模式、不注册。
