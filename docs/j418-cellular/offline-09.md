# 第九轮 · ARI 服务端的承载条件与数据请求的字段

2026-12-29，基于 `a798964`。继续只读分析。没有运行任何库，没有接触 iPad。

**结论**　控制消息不是客户端库直接发给基带的，中间有一个 ARI 服务端，iPadOS 上由基带管理库在 CommCenter 进程里启动。自写的守护进程必须自己承载它，为此要满足三个条件，其中最容易漏的是进程名。ARI 的消息格式可以从 libARI 机械地导出，1,378 种消息的编号和字段布局已经全部取到。建立默认数据连接的三条请求里，哪些字段必须填也读出来了。

## ARI 服务端

客户端库 libARI 只做一件事：连到 Mach 服务 `com.apple.commcenter.ari.rt.xpc`。真正打开 PCI 通道的是 libARIServer 里的 `AriHostRt`。

| 条件 | 内容 | 依据 |
|---|---|---|
| 进程名 | `getprogname()` 的前 16 个字符必须等于 `CommCenter`、`CommCenter-asan` 或 `basebandd`，否则不创建监听，也不报错 | `Ari::AriXpcServer::init` 0x10000dab8 |
| Mach 服务 | 以监听方式创建 `com.apple.commcenter.ari.rt.xpc`，就绪后发 `ARI_SERVER_READY_NOTIFICATION` | 同上 |
| 传输 | 设备名必须是 `ABMRT/PCIe/ARI`，其他名字走到“SocketTransport unavailable on this build”并失败 | 0x1000131c8，调用 `TelephonyBasebandPCITransportCreate` |
| 客户端接入 | 宿主未注册额外过滤回调时接受本进程客户端接入 | `handleRegistration` 0x10000f800 |

对守护进程的含义：可执行文件取名 `basebandd`，launchd 配置里声明上面的 Mach 服务，调用 `AriHostRt::Init("ABMRT/PCIe/ARI", …)`，使用默认回调配置。之后同一进程里的 `ice::Client` 经 XPC 连回自己。

libARIServer 不在[第六轮](offline-06.md)的 21 个库里。本轮把它加进了[符号检查](../../source/tools/j418_userland.py)的起点，重跑后要搬的库变成 22 个，强符号和弱符号缺失仍然都是 0，共检查 2,992 个符号。它用项目的提取工具能取出来，但还没有放进 `source/scratch/o7/modem` 做结构校验。

地址取自提取副本，sha256 前缀 `25d019817fb3b80b`。

## 消息格式表

每个消息类有三个函数可以读：构造函数把消息号传给基类，`pack` 对每个字段调用一次 `AriMsg::pack(标签, 指针, 长度)`，`unpack` 反过来。[提取脚本](../../source/tools/j418_ari_schema.py)读这些调用的立即数参数。

| 项目 | 结果 |
|---|---|
| 消息 | 1,378 种，消息号互不相同 |
| 字段 | 4,646 个，其中 377 个长度在运行时决定 |
| 自检 | 每种消息 `pack` 与 `unpack` 的标签序列一致 |

第一版有一个错：IDA 把连续两条装载立即数的指令显示成一条，脚本只解了第一条，695 种消息得到同一个消息号。按指令字逐个解码后消失。表本身不入库，用脚本重新生成，输入是 libARI 的提取副本，sha256 前缀 `b7362fab388a78b1`。

## 三条请求的字段

把[第八轮](offline-08.md)定位的三个函数里对请求对象的赋值，按成员偏移对回标签。函数在 libCommCenterKCommandDrivers，sha256 前缀 `e3fa870a2aa478ef`。

**注册 `IBINetAttachReq_V1`，消息号 0x1c8c0000**

| 标签 | 长度 | 自动注册时 |
|---|---|---|
| 1 | 4 | 实例号，由 SIM 卡槽换算 |
| 3 | 4 | 0。手动选网时为 1 |
| 4 | 12 | 不填。手动选网时为 MCC、MNC |
| 7、8 | 4 | 不填 |

**数据呼叫 `IBICallPsStartDataCallReq`，消息号 0x0c810000，共 39 个字段**

| 标签 | 长度 | 内容 | 把握 |
|---|---|---|---|
| 1 | 4 | 实例号 | 读过 |
| 4 | 变长 | APN | 读过，有日志 |
| 5 | 4 | 地址族 `ip_type` | 读过，有日志 |
| 8 | 4 | 请求类型 `pdp_req_type` | 读过，有日志 |
| 12、20、23 | 4 | 按地址族置 1 的三个开关 | 读过赋值，含义未知 |
| 10、19 | 4 | 同上，只在一个条件成立时填 | 条件未读 |
| 29、30 | 变长 | 用户名、密码，没有时不填 | 读过，有日志 |
| 31 | 4 | 认证方式，没有用户名时为 0 | 读过 |
| 49 | 4 | 由数据制式换算的枚举，未知制式为 0 | 读过分支表 |
| 41 | 4 | SSC 模式，仅 5G | 读过，有日志 |
| 43、47、50 | 10、1、4 | 切片标识、切换用的会话号、抑制拆除 | 读过，有日志 |

其余二十多个字段在这个函数里没有赋值。应答 `IBICallPsStartDataCallRspCb` 有五个字段，地址等信息在随后的 `IBICallPsActivateStatusIndCb` 里，它有 24 字节、20 字节和 72 字节的定长字段，具体含义没有读。

**绑定通路 `IBICallPsDataPathSetupReq`，消息号 0x0c840000**

| 标签 | 长度 | 内容 |
|---|---|---|
| 1 | 4 | 实例号 |
| 3 | 4 | 上下文号 `cid`，有日志 |
| 4 | 4 | 数据通路索引 `data_path_idx`，有日志 |
| 5、6 | 2 | 未读，与发送和接收过滤器数量的日志相邻 |
| 7 | 变长，上限 8,768 | 过滤器 |
| 8 | 4 | 未读 |

应答成功后同一函数调用 PDP 辅助库的 `ipcInterfaceConfig`。

## 工作模式

开启射频的入口是 libBasebandCommandDriversARI 里的 `radio::ARICommandDriver::setOperatingMode`，0x1d739481c，默认超时 60 秒，请求只有一个 4 字节字段。这个副本是用 `ipsw` 取的，调用目标是缓存里的桩地址，没有解析到是哪个消息类。按字段形状和名字，候选是 `CsiModeSetReq`，消息号 0x04860000，对应的指示是 `CsiModeSetIndCb`。这是推断。

## 复核

```bash
idat -A -Ssource/tools/j418_ari_schema.py <libARI 的提取副本>
source/.venv/bin/python -B source/tools/j418_userland.py source/scratch/o2 --set modem
```

第一条在输入文件旁边写出 `.ari.json` 并打印消息数。脚本依赖 IDA，没有单元测试。

## 下一步

1. 设备，本轮之后进行：在 iPad 的 macOS 里运行清点脚本。
2. 离线：解析工作模式请求的消息类；读 `IBICallPsActivateStatusIndCb` 的地址字段和 PDP 辅助库三个调用的参数。
3. 离线：读 SIM 状态的指示，确定守护进程在注册前要等什么。
4. 清点结果齐全后写守护进程的骨架：进程名、Mach 服务、启动 ARI 服务端，先不上电。
